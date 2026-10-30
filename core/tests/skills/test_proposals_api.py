"""SP-7 node 4.2 (b)-(e) — the review queue, the one decision, and the event the card is built on.

The app is built the way the sidecar builds it (memory injected on the test's own database, so the
library comes from ``paths.skills_dir()`` inside the isolated data home and the proposals from
``paths.proposals_dir()``), and every assertion is something a client sees: a body, a folder, a
commit, or a bus frame.

What the suite pins, in the order the acceptance line names it:

* **accept writes the skill, promotes it to ``reviewed`` through the ladder, and commits once** —
  the folder is the loader's own idea of a skill, the trust row is the database's, and `git log` in
  the temp library has exactly one commit whose subject names the skill;
* **a second accept is a 409**, with the body quoted, and again after a fresh app has been built —
  the marker is on disk, in ``proposal.json``, not in a dictionary that a restart forgets;
* **dismiss writes nothing** — no folder, no repository, no pending skill, and the proposal can
  never be accepted afterwards;
* **the loader still decides** — a proposal whose front matter it refuses is a 422 naming its reason
  and leaves no folder, no row and no commit;
* **a git failure keeps the skill** and says so as data, because the person accepted a skill, not a
  commit;
* **``skill.proposal`` is the sub-plan's only new name**, in ``EVENT_NAMES`` and carrying exactly
  the six fields the wire contract declares, and the proposer is wired into the control service
  when — and only when — this process can reach a model.

Every repository is created under the test's temporary data home: nothing here can touch
``%APPDATA%`` or the repository the source tree lives in.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from allice_core import app as app_module
from allice_core import paths
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.control.service import ControlService
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import EVENT_NAMES, SKILL_PROPOSAL, Event
from allice_core.memory import HashingEmbedder, MemoryService, MemoryStore
from allice_core.skills.gitrepo import SkillRepo
from allice_core.skills.library import SkillLibrary
from allice_core.skills.proposer import (
    MAX_DIFF_CHARS,
    PROPOSAL_FILE_NAME,
    Proposal,
    ProposalReviewer,
    SkillProposer,
    UnknownProposal,
    lint_messages,
    load_proposal,
    proposal_diff,
    publish_proposal,
)
from allice_core.skills.trust import TrustStore

requires_git = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is not on PATH in this environment"
)

#: The keys one proposal must carry on the wire — the card draws exactly these.
PROPOSAL_KEYS = {
    "proposalId",
    "name",
    "description",
    "capabilities",
    "diff",
    "lint",
    "dryRun",
    "status",
}

#: The keys the ``skill.proposal`` frame must carry — the contract in ``ipc/events.py``.
EVENT_KEYS = {"proposalId", "name", "description", "capabilities", "diff", "lint"}


# ------------------------------------------------------------------ fixtures and helpers


@pytest.fixture()
def store() -> Iterator[MemoryStore]:
    """The memory database in the test's own data home (``ALLICE_DATA_DIR``)."""
    opened = MemoryStore.open()
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture()
def service(store: MemoryStore) -> MemoryService:
    return MemoryService(store, HashingEmbedder())


@pytest.fixture()
def library(store: MemoryStore) -> SkillLibrary:
    return SkillLibrary(paths.skills_dir(), TrustStore(store))


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


def _app(memory: MemoryService | None, **kwargs: Any) -> FastAPI:
    return create_app(
        settings_provider=lambda: Settings(),
        memory=memory,
        enable_voice=False,
        **kwargs,
    )


def _git(root: Path, *args: str) -> list[str]:
    """One read-only git command in the temp library; its non-empty output lines."""
    completed = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def _proposal_id(name: str) -> str:
    """A stable 32-hex id per name (``uuid4().hex``'s shape), so a test can address it."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]


def _write_proposal(
    name: str = "note-writer",
    *,
    trust: str = "draft",
    capabilities: tuple[str, ...] = (),
    allowed_paths: tuple[str, ...] = (),
    entry: str | None = None,
    script: str | None = None,
    lint: tuple[dict[str, object], ...] = (),
    dry_run: tuple[str, str] = (
        "ok",
        "the script started and finished with every capability stubbed",
    ),
    stderr_tail: str = "",
    status: str = "pending",
    skill: str | None = None,
    created_at: float = 1_700_000_000.0,
    body: str = "Open Notepad and write the note.",
) -> str:
    """Write one proposal folder exactly as node 4.1 leaves it, and return its id.

    Hand-built on purpose: this node's tests are about the *decision*, so they must not depend on a
    model call. The folder is the contract ``proposal.json`` documents (``load_proposal`` is the
    reader), which is also what makes "the verdicts survive a restart" a file property.
    """
    proposal_id = _proposal_id(name)
    folder = paths.proposals_dir() / proposal_id
    folder.mkdir(parents=True, exist_ok=True)
    capabilities_lines = (
        "\ncapabilities: [" + ", ".join(capabilities) + "]" if capabilities else ""
    )
    allowed_lines = (
        "\nallowed_paths: [" + ", ".join(f'"{path}"' for path in allowed_paths) + "]"
        if allowed_paths
        else ""
    )
    entry_lines = f"\nentry: {entry}" if entry is not None else ""
    (folder / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {name} writes a note.\n"
        "version: 1.0.0\n"
        f"trust: {trust}\n"
        f"{capabilities_lines}{allowed_lines}{entry_lines}"
        "\n---\n\n"
        f"# {name}\n\n{body}\n",
        encoding="utf-8",
    )
    if entry is not None and script is not None:
        script_path = folder / entry
        script_path.parent.mkdir(parents=True, exist_ok=True)
        script_path.write_text(script, encoding="utf-8", newline="\n")
    (folder / PROPOSAL_FILE_NAME).write_text(
        json.dumps(
            {
                "id": proposal_id,
                "name": name,
                "description": f"{name} writes a note.",
                "capabilities": list(capabilities),
                "entry": entry,
                "createdAt": created_at,
                "taskSummary": "Write the note in Notepad.",
                "lint": list(lint),
                "dryRun": {
                    "status": dry_run[0],
                    "detail": dry_run[1],
                    "stderrTail": stderr_tail,
                    "durationMs": 12.0,
                },
                "status": status,
                **({"skill": skill} if skill is not None else {}),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return proposal_id


# ------------------------------------------------------------------ the review queue


async def test_get_proposals_returns_the_documented_queue_newest_first(
    service: MemoryService,
) -> None:
    older = _write_proposal("note-writer", created_at=1_700_000_000.0)
    newer = _write_proposal("clip-saver", created_at=1_700_000_500.0)
    app = _app(service)

    async with _client(app) as client:
        response = await client.get("/skills/proposals")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"available", "detail", "proposals"}
    assert body["available"] is True
    assert body["detail"] is None
    assert [item["proposalId"] for item in body["proposals"]] == [newer, older]

    entry = body["proposals"][1]
    assert set(entry) == PROPOSAL_KEYS
    assert entry["proposalId"] == older
    assert entry["name"] == "note-writer"
    assert entry["description"] == "note-writer writes a note."
    assert entry["status"] == "pending"
    assert entry["capabilities"] == []
    assert entry["lint"] == []
    assert entry["dryRun"] == {
        "status": "ok",
        "detail": "the script started and finished with every capability stubbed",
    }
    # The diff is a real unified diff of new files, naming the folder the accept would create.
    assert entry["diff"].startswith("--- /dev/null")
    assert "+++ b/note-writer/SKILL.md" in entry["diff"]
    assert "+name: note-writer" in entry["diff"]


async def test_an_empty_or_missing_queue_is_available_and_empty(service: MemoryService) -> None:
    """No proposals folder is "nothing to review", never an error: a fresh install has one too."""
    assert not paths.proposals_dir().exists()
    app = _app(service)

    async with _client(app) as client:
        response = await client.get("/skills/proposals")

    assert response.status_code == 200
    assert response.json() == {"available": True, "detail": None, "proposals": []}
    # Reading the queue creates nothing.
    assert not paths.proposals_dir().exists()


async def test_a_proposals_lint_and_dry_run_are_read_back_from_disk(
    service: MemoryService,
) -> None:
    """The two verdicts the card shows are the ones node 4.1 wrote, not a recomputation."""
    _write_proposal(
        "note-writer",
        lint=(
            {
                "rule": "secret",
                "message": "a credential-looking literal",
                "line": 3,
                "path": "scripts/main.py",
            },
        ),
        dry_run=("failed", "the script exited with code 1"),
    )
    app = _app(service)

    async with _client(app) as client:
        body = (await client.get("/skills/proposals")).json()

    entry = body["proposals"][0]
    assert entry["lint"] == ["secret: a credential-looking literal (scripts/main.py:3)"]
    assert entry["dryRun"] == {"status": "failed", "detail": "the script exited with code 1"}


async def test_the_diff_is_capped_and_says_so(service: MemoryService) -> None:
    """A diff is model output that ends up in a response, an event and the DOM: it is bounded."""
    _write_proposal("note-writer", body="x" * (MAX_DIFF_CHARS + 5_000))
    app = _app(service)

    async with _client(app) as client:
        entry = (await client.get("/skills/proposals")).json()["proposals"][0]

    assert len(entry["diff"]) <= MAX_DIFF_CHARS
    assert f"the diff was truncated at {MAX_DIFF_CHARS} characters" in entry["diff"]


# ------------------------------------------------------------------ accept


@requires_git
async def test_accept_writes_the_skill_promotes_it_to_reviewed_and_commits_once(
    service: MemoryService,
) -> None:
    proposal_id = _write_proposal(
        "note-writer",
        capabilities=("uia.act",),
        entry="scripts/main.py",
        script='import allice_skill\n\nallice_skill.call("uia.list_windows")\n',
    )
    app = _app(service)
    root = paths.skills_dir()

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )
        listed = await client.get("/skills")
        proposals = await client.get("/skills/proposals")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"available", "detail", "proposal", "skill", "git"}
    assert body["available"] is True
    assert body["detail"] is None
    assert body["proposal"]["proposalId"] == proposal_id
    assert body["proposal"]["status"] == "accepted"
    assert body["skill"]["name"] == "note-writer"
    assert body["skill"]["trust"] == "reviewed"
    assert body["skill"]["capabilities"] == ["uia.act"]

    # The skill is a real folder in the library — copied, not moved, and without its review record.
    skill_folder = root / "note-writer"
    assert (skill_folder / "SKILL.md").is_file()
    assert (skill_folder / "scripts" / "main.py").is_file()
    assert not (skill_folder / PROPOSAL_FILE_NAME).exists()
    assert (paths.proposals_dir() / proposal_id / "SKILL.md").is_file()

    # The ladder is what moved it: the row exists and sits on `reviewed`, and the tab agrees.
    assert listed.json()["skills"][0]["trust"] == "reviewed"
    assert proposals.json()["proposals"][0]["status"] == "accepted"

    # Exactly one commit, and its subject names the skill.
    assert _git(root, "rev-list", "--count", "HEAD") == ["1"]
    assert _git(root, "log", "--pretty=%s") == ["skills: add note-writer"]
    message = "\n".join(_git(root, "log", "--pretty=%B"))
    assert f"Accepted from the proposal {proposal_id}." in message
    assert "Capabilities: uia.act" in message
    assert "Dry run: ok" in message
    # The commit's own line is what the card is given, so the person can find it.
    assert body["git"]["ok"] is True
    assert body["git"]["detail"] == _git(root, "log", "-1", "--pretty=%h %s")[0]


@requires_git
async def test_a_second_accept_is_a_409_and_changes_nothing(service: MemoryService) -> None:
    proposal_id = _write_proposal("note-writer")
    app = _app(service)

    async with _client(app) as client:
        first = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )
        second = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )

    assert first.status_code == 200
    assert second.status_code == 409
    # The body, verbatim: what the card shows on a second click.
    assert (
        second.json()["detail"]
        == f"the proposal {proposal_id} was already accepted; a proposal is decided once"
    )
    assert _git(paths.skills_dir(), "rev-list", "--count", "HEAD") == ["1"]
    assert [path.name for path in paths.skills_dir().iterdir() if path.name != ".git"] == [
        ".gitignore",
        "note-writer",
    ]


@requires_git
async def test_the_accepted_marker_survives_a_new_app(service: MemoryService) -> None:
    """The 409 comes from ``proposal.json``, so a restart does not re-open the decision."""
    proposal_id = _write_proposal("note-writer")

    async with _client(_app(service)) as client:
        assert (
            await client.post(f"/skills/proposals/{proposal_id}", json={"decision": "accept"})
        ).status_code == 200

    restarted = _app(service)
    async with _client(restarted) as client:
        again = await client.post(f"/skills/proposals/{proposal_id}", json={"decision": "accept"})
        queue = await client.get("/skills/proposals")

    assert again.status_code == 409
    assert "already accepted" in again.json()["detail"]
    assert queue.json()["proposals"][0]["status"] == "accepted"


async def test_accepting_a_name_that_is_already_a_skill_is_a_409_and_writes_nothing(
    service: MemoryService,
) -> None:
    """A skill can appear between the generation and the click; the copy must not overwrite it."""
    existing = paths.skills_dir() / "note-writer"
    existing.mkdir(parents=True)
    (existing / "SKILL.md").write_text(
        "---\nname: note-writer\ndescription: hand written.\ntrust: reviewed\n---\nMine.\n",
        encoding="utf-8",
    )
    proposal_id = _write_proposal("note-writer")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )

    assert response.status_code == 409
    assert "already in the library" in response.json()["detail"]
    # The hand-written skill is untouched and the proposal is still pending.
    assert "hand written." in (existing / "SKILL.md").read_text(encoding="utf-8")
    assert load_proposal(paths.proposals_dir() / proposal_id).status == "pending"  # type: ignore[union-attr]
    assert not (paths.skills_dir() / ".git").exists()


async def test_accept_keeps_a_proposal_that_already_declares_reviewed_at_reviewed(
    service: MemoryService,
) -> None:
    """The ladder has no self-edge: a front matter that says ``reviewed`` is already there."""
    proposal_id = _write_proposal("note-writer", trust="reviewed")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )

    assert response.status_code == 200, response.text
    assert response.json()["skill"]["trust"] == "reviewed"


async def test_a_proposal_the_loader_refuses_is_a_422_and_leaves_no_folder(
    service: MemoryService,
) -> None:
    """The loader — not this route — decides what a skill is, and its sentence is the body."""
    proposal_id = _write_proposal("note-writer", capabilities=("fs.write",))
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )
        queue = await client.get("/skills/proposals")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "the loader refused the accepted skill 'note-writer'" in detail
    assert "declares fs.write but no 'allowed_paths'" in detail
    # Nothing half-loaded stays in the library, and nothing was committed.
    assert not (paths.skills_dir() / "note-writer").exists()
    assert not (paths.skills_dir() / ".git").exists()
    assert queue.json()["proposals"][0]["status"] == "pending"


# ------------------------------------------------------- GR-035 / node 8.2: a blocked dry run
# The measured artefact: a proposal with a clean lint and a dry run that raised ``AttributeError``
# was accepted at ``reviewed``, survived a restart, was promoted to ``trusted`` and ran silently
# into the same error. These tests pin the three gates that now read the same rule, and prove a
# refused accept writes nothing at all.


def _write_skill(name: str, *, trust: str = "reviewed") -> Path:
    """One skill folder in the library, at the level the front matter declares."""
    folder = paths.skills_dir() / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {name} writes a note.\n"
        "version: 1.0.0\n"
        f"trust: {trust}\n"
        "---\n\n"
        f"# {name}\n\nOpen Notepad and write the note.\n",
        encoding="utf-8",
    )
    return folder


#: What the measured proposal's dry run actually said (GR-035, worklog 3.3 issue 4).
BLOCKED_DETAIL = "AttributeError: 'NoneType' object has no attribute 'call'"


@pytest.mark.parametrize("verdict", ["failed", "timeout", "violation"])
async def test_a_blocking_dry_run_cannot_be_accepted_and_writes_nothing(
    verdict: str, service: MemoryService, store: MemoryStore
) -> None:
    """8.2 (a) — before: accept stored ``reviewed`` with the dry run's AttributeError on record;
    after: 422 with the dry-run sentence, and no folder, no row, and a pending proposal.
    """
    proposal_id = _write_proposal(
        "note-writer",
        capabilities=("uia.act",),
        entry="scripts/main.py",
        script="import allice_skill\n\nallice_skill.call('uia.list_windows')\n",
        dry_run=(verdict, BLOCKED_DETAIL),
        stderr_tail=f"Traceback (most recent call last):\n  ...\n{BLOCKED_DETAIL}",
    )
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )
        queue = await client.get("/skills/proposals")

    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert "the dry run" in detail
    assert BLOCKED_DETAIL in detail
    # Nothing was written: no library folder, no trust row, and the proposal is still decidable.
    assert not (paths.skills_dir() / "note-writer").exists()
    assert TrustStore(store).list() == ()
    assert queue.json()["proposals"][0]["status"] == "pending"


@pytest.mark.parametrize("verdict", ["ok", "skipped"])
async def test_a_clean_or_skipped_dry_run_still_accepts(
    verdict: str, service: MemoryService
) -> None:
    """The rule is narrow: "nothing to run" and "ran clean" are not failures."""
    proposal_id = _write_proposal("note-writer", dry_run=(verdict, "clean"))
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )

    assert response.status_code == 200, response.text
    assert response.json()["skill"]["trust"] == "reviewed"
    assert response.json()["skill"]["dryRunBlocked"] is False


async def test_promotion_to_trusted_is_a_409_when_the_proposal_blocked(
    service: MemoryService,
) -> None:
    """8.2 (b) — before: the ladder's edge was taken and the skill ran silently; after: 409 and
    the row stays ``reviewed``. The ladder's own edge is unchanged (a clean skill still promotes).
    """
    _write_skill("note-writer", trust="reviewed")
    _write_proposal(
        "note-writer",
        dry_run=("failed", BLOCKED_DETAIL),
        status="accepted",
        skill="note-writer",
    )
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/note-writer/trust", json={"trust": "trusted"})
        listed = await client.get("/skills")

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert "cannot become 'trusted'" in detail
    assert "the dry run failed" in detail
    entry = listed.json()["skills"][0]
    assert entry["trust"] == "reviewed"
    assert entry["dryRunBlocked"] is True
    assert BLOCKED_DETAIL in entry["blockedReason"]


async def test_a_trusted_skill_whose_dry_run_failed_is_quarantined_at_the_next_scan(
    service: MemoryService, store: MemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    """8.2 (c) — before: ``trusted`` survived every scan; after: the scan quarantines it, the row
    says why, and the log records the decision. This is ``notepad-write-verify-text`` on the
    reference machine.
    """
    caplog.set_level(logging.WARNING, logger="allice_core.skills.library")
    _write_skill("notepad-write-verify-text", trust="trusted")
    _write_proposal(
        "notepad-write-verify-text",
        dry_run=("failed", BLOCKED_DETAIL),
        status="accepted",
        skill="notepad-write-verify-text",
    )
    app = _app(service)

    async with _client(app) as client:
        listed = await client.get("/skills")

    entry = listed.json()["skills"][0]
    assert entry["name"] == "notepad-write-verify-text"
    assert entry["trust"] == "quarantined", "a trusted skill must not survive a failed dry run"
    assert entry["dryRunBlocked"] is True
    assert BLOCKED_DETAIL in entry["blockedReason"]
    assert any(
        "notepad-write-verify-text" in record.message and "quarantined" in record.message
        for record in caplog.records
    ), [record.message for record in caplog.records]
    # The row itself moved, so a restart reads the same level rather than re-deriving it from disk.
    assert TrustStore(store).get("notepad-write-verify-text") is not None
    assert TrustStore(store).get("notepad-write-verify-text").trust == "quarantined"  # type: ignore[union-attr]


async def test_a_clean_skill_still_promotes_and_keeps_its_no_block_flag(
    service: MemoryService,
) -> None:
    """The rule adds no refusal where the ladder already had an edge: a clean skill promotes."""
    _write_skill("note-writer", trust="reviewed")
    _write_proposal(
        "note-writer", dry_run=("ok", "clean"), status="accepted", skill="note-writer"
    )
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/note-writer/trust", json={"trust": "trusted"})

    assert response.status_code == 200, response.text
    assert response.json()["skill"]["trust"] == "trusted"
    assert response.json()["skill"]["dryRunBlocked"] is False


@requires_git
async def test_a_git_failure_keeps_the_skill_and_reports_the_commit_as_data(
    service: MemoryService, library: SkillLibrary
) -> None:
    """The person accepted a skill, not a commit: the skill stays and the card is told."""
    reviewer = ProposalReviewer(
        library, repo=SkillRepo(library.root, git="allice-no-such-git-binary")
    )
    proposal_id = _write_proposal("note-writer")
    app = _app(service, skills=library, proposals=reviewer)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )

    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["skill"]["trust"] == "reviewed"
    assert (paths.skills_dir() / "note-writer" / "SKILL.md").is_file()
    assert body["git"]["ok"] is False
    assert "could not run" in body["git"]["detail"]
    assert not (paths.skills_dir() / ".git").exists()
    # And the decision is still recorded: a retry of the click is a 409, not a second copy.
    assert body["proposal"]["status"] == "accepted"


# ------------------------------------------------------------------ dismiss


async def test_dismiss_writes_nothing_at_all(service: MemoryService) -> None:
    proposal_id = _write_proposal("note-writer")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "dismiss"}
        )
        queue = await client.get("/skills/proposals")

    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["proposal"]["status"] == "dismissed"
    assert body["skill"] is None
    assert body["git"] is None
    # No library, no repository, no copy: dismissing is a note on the proposal and nothing else.
    assert not paths.skills_dir().exists()
    assert (paths.proposals_dir() / proposal_id / "SKILL.md").is_file()
    assert queue.json()["proposals"][0]["status"] == "dismissed"


async def test_a_dismissed_proposal_can_never_be_accepted(service: MemoryService) -> None:
    proposal_id = _write_proposal("note-writer")
    app = _app(service)

    async with _client(app) as client:
        await client.post(f"/skills/proposals/{proposal_id}", json={"decision": "dismiss"})
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )

    assert response.status_code == 409
    assert (
        response.json()["detail"]
        == f"the proposal {proposal_id} was already dismissed; a proposal is decided once"
    )
    assert not paths.skills_dir().exists()


# ------------------------------------------------------------------ the two refusals


async def test_an_unknown_proposal_is_a_409(service: MemoryService) -> None:
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(f"/skills/proposals/{'0' * 32}", json={"decision": "accept"})

    assert response.status_code == 409
    assert response.json()["detail"] == f"the proposal {'0' * 32!r} does not exist"


def test_a_route_id_that_is_not_a_hex_folder_never_builds_a_path(store: MemoryStore) -> None:
    """``../`` never reaches a path: the id is validated before the folder is named, not after."""
    reviewer = ProposalReviewer(SkillLibrary(paths.skills_dir(), TrustStore(store)))

    with pytest.raises(UnknownProposal):
        reviewer.get("../../../escape")


async def test_a_word_that_is_not_a_decision_is_refused_before_the_review_path(
    service: MemoryService,
) -> None:
    proposal_id = _write_proposal("note-writer")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "maybe"}
        )
        queue = await client.get("/skills/proposals")

    assert response.status_code == 422
    # Nothing was applied: the proposal is still waiting.
    assert queue.json()["proposals"][0]["status"] == "pending"
    assert not paths.skills_dir().exists()


async def test_without_a_library_both_routes_degrade_as_data() -> None:
    """No memory database means nowhere to keep trust: a truthful empty answer, never a 500."""
    app = create_app(
        settings_provider=lambda: Settings.model_validate({"memory": {"enabled": False}}),
        enable_voice=False,
    )

    async with _client(app) as client:
        listed = await client.get("/skills/proposals")
        decided = await client.post(
            f"/skills/proposals/{'a' * 32}", json={"decision": "accept"}
        )

    assert listed.status_code == 200
    assert listed.json()["available"] is False
    assert "memory database is not open" in listed.json()["detail"]
    assert listed.json()["proposals"] == []
    assert decided.status_code == 200
    assert decided.json()["available"] is False
    assert decided.json()["skill"] is None
    assert decided.json()["git"] is None


# ------------------------------------------------------------------ the event (node 4.2 d)


def test_skill_proposal_is_the_only_new_event_name() -> None:
    assert SKILL_PROPOSAL == "skill.proposal"
    assert SKILL_PROPOSAL in EVENT_NAMES
    assert len(EVENT_NAMES) == 21
    assert len(EVENT_NAMES) == len(set(EVENT_NAMES))
    # Exactly one name in the sub-plan's namespace: a second would be a second contract.
    assert [name for name in EVENT_NAMES if name.startswith("skill.")] == ["skill.proposal"]


async def test_the_proposal_event_carries_exactly_the_cards_six_fields() -> None:
    _write_proposal("note-writer", capabilities=("uia.act",))
    proposal = load_proposal(paths.proposals_dir() / _proposal_id("note-writer"))
    assert isinstance(proposal, Proposal)
    bus = EventBus()

    with bus.subscribe() as queue:
        await publish_proposal(bus, proposal)
        event: Event = await queue.get()

    assert event.name == SKILL_PROPOSAL
    assert set(event.payload) == EVENT_KEYS
    assert event.payload["proposalId"] == proposal.id
    assert event.payload["name"] == "note-writer"
    assert event.payload["description"] == "note-writer writes a note."
    assert event.payload["capabilities"] == ["uia.act"]
    assert event.payload["lint"] == []
    diff = event.payload["diff"]
    assert isinstance(diff, str)
    assert "+++ b/note-writer/SKILL.md" in diff
    # The frame encodes like every other one: one `event:` line and one single-line JSON body.
    from allice_core.ipc.events import encode_sse

    frame = encode_sse(event)
    assert frame.startswith("event: skill.proposal\ndata: ")
    # One `data:` line: the diff's newlines are JSON-escaped, so the frame cannot be split by them.
    assert frame.count("\ndata: ") == 1
    assert frame.endswith("\n\n")


def test_the_diff_and_the_lint_lines_are_the_same_in_the_listing_and_the_event() -> None:
    """The two views of one proposal may not disagree: both are projections of the same files."""
    _write_proposal("note-writer")
    proposal = load_proposal(paths.proposals_dir() / _proposal_id("note-writer"))
    assert isinstance(proposal, Proposal)

    assert proposal_diff(proposal) == proposal_diff(proposal, max_chars=MAX_DIFF_CHARS)
    assert "+name: note-writer" in proposal_diff(proposal)
    assert lint_messages(proposal) == ()


# ------------------------------------------------------------------ the proposer wiring (g)


def test_the_proposer_is_off_when_this_process_has_no_key(
    service: MemoryService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No key: the sidecar still boots, tasks still run, and only self-improvement is absent."""
    # The developer's machine may have a key in its environment; the test states the condition.
    monkeypatch.setattr(app_module, "has_subscription_key", lambda: False)

    app = _app(service)

    assert app.state.skill_proposer is None
    assert isinstance(app.state.control, ControlService)


def test_the_proposer_is_wired_into_the_control_service_when_a_key_exists(
    service: MemoryService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app_module, "has_subscription_key", lambda: True)
    recorded: dict[str, object] = {}

    class RecordingService(ControlService):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            recorded.update(kwargs)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(app_module, "ControlService", RecordingService)

    app = _app(service)

    assert isinstance(app.state.skill_proposer, SkillProposer)
    # The object the app exposes is the one the service would call after a successful task.
    assert recorded["proposer"] is app.state.skill_proposer
    # And the route surface still answers: a boot with a proposer is not a different app.
    assert app.state.proposals is not None
