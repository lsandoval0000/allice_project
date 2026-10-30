"""SP-7 node 4.1 (a)-(e) - one finished task becomes a linted, dry-run candidate, never a skill.

Everything here is offline and every seam is injected: the ``utility`` model is a ``FunctionModel``
that answers with a JSON string (the conftest forbids real requests), and the sandbox is either a
stub that records what it was asked or - for the two dry-run proofs - the **real** one, which is
the only way to show that a generated script executes while no capability can happen.

The five properties worth naming:

* **Nothing lands in the library.** A proposal is written under ``<data home>/proposals/<id>``; the
  skills root is read for names and never written, and a test asserts the folder does not even
  exist afterwards. A failed generation writes nothing at all, not an empty folder.
* **The loader is the validator.** A draft whose name is not a slug, whose capability is a tool
  name, or which declares ``fs.*`` without a root is dropped by ``skills.loader.scan`` - the same
  code that will load the accepted skill - and the reason is in the log, not in a second rule set.
* **Lint and the dry run are recorded, not enforced.** A proposal that trips a rule is still
  written, with its findings beside it; a script that crashes is written and marked.
  ``proposal.json`` is what makes either survive a restart, so the verdicts are read back from disk.
* **The dry run cannot act.** The child really starts (a syntax error has to surface), and every
  capability request is answered ``{"dry_run": true}`` by the sandbox itself: the dispatcher the
  proposer hands in would raise, and the test proves it is never called - and that no audit row
  exists, because no gate was asked.
* **Triggers are narrow and stated.** Fewer than three steps is not a procedure, and a name that is
  already a skill is a card 4.2 would refuse.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import cast

import pytest
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core import paths
from allice_core.config import Modality
from allice_core.control.files import fs_tools
from allice_core.control.planner import StepRecord, default_registry
from allice_core.control.registry import Observation, control_tool, spec_of
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.skills import proposer as proposer_module
from allice_core.skills.lint import LintFinding
from allice_core.skills.loader import SKILL_FILE_NAME, Skill, scan
from allice_core.skills.proposer import (
    PROPOSAL_FILE_NAME,
    PROPOSAL_MIN_STEPS,
    DryRun,
    DryRunStatus,
    Proposal,
    SkillProposer,
    dry_run_block,
    load_proposal,
)
from allice_core.skills.sandbox import (
    CapReply,
    Dispatcher,
    Sandbox,
    SandboxResult,
    SandboxStatus,
)

#: A transcript that clears the three-step trigger: look, act, verify — the shortest real procedure.
TRANSCRIPT: tuple[StepRecord, ...] = (
    StepRecord(
        index=1,
        tool="uia.list_windows",
        target="(no arguments)",
        status="ok",
        args={},
    ),
    StepRecord(
        index=2,
        tool="uia.set_text",
        target='window=Notepad control=Document text=[redacted] textLength=11',
        status="ok",
        args={"window": "Notepad", "control": "Document", "text": "[redacted]"},
    ),
    StepRecord(
        index=3,
        tool="uia.get_text",
        target="window=Notepad control=Document",
        status="ok",
        args={"window": "Notepad", "control": "Document"},
    ),
)

#: A capability-only script: the shape a good proposal has, and the one the dry run can finish.
GOOD_SCRIPT = """\
import allice_skill

TITLE = "Save"

reply = allice_skill.call("uia.list_windows")
allice_skill.call("uia.click", window=reply[0], control=TITLE)
"""


# -------------------------------------------------------------------------- the model and the seams


def _routed(model: Model) -> RoutedModel:
    """Wrap a local model the way ``build_model`` would (inert client, no I/O)."""
    return RoutedModel(
        info=ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )


class CountingProvider:
    """A provider that answers with one fixed reply and counts how often it was asked.

    The call count is the assertion for the two "nothing was generated" triggers: a task with two
    steps, and an unresolvable model, must not even reach the ``utility`` slot. ``instructions``
    records what each request was given, which is how a test reads the prompt's tool catalogue back
    out of the model call the proposer really made.
    """

    def __init__(self, answer: str | Exception | None = None) -> None:
        self.answer = answer if answer is not None else _draft()
        self.calls: list[str] = []
        self.instructions: list[str] = []

    def __call__(self, modality: Modality) -> RoutedModel:
        self.calls.append(modality)
        answer = self.answer

        def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.calls.append("request")
            self.instructions.append(info.instructions or "")
            if isinstance(answer, Exception):
                raise answer
            return ModelResponse(parts=[TextPart(answer)])

        return _routed(FunctionModel(model_fn))


class SlowProvider:
    """A provider whose answer never arrives inside a short test timeout.

    The failure D1 was measured with is a gateway that answers in 154.5 s; this reproduces the shape
    (a request that outlives the budget) without waiting four minutes.
    """

    def __init__(self, delay: float = 5.0) -> None:
        self.delay = delay
        self.calls: list[str] = []

    def __call__(self, modality: Modality) -> RoutedModel:
        self.calls.append(modality)

        async def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            await asyncio.sleep(self.delay)
            return ModelResponse(parts=[TextPart(_draft())])

        return _routed(FunctionModel(model_fn))


class FakeSandbox:
    """The dry-run seam without a process: records what it was asked, answers a fixed verdict.

    ``dispatch`` is kept so a test can prove the proposer handed in the sentinel that raises — the
    guarantee itself lives in the real sandbox, and both halves are tested.
    """

    def __init__(
        self,
        *,
        status: SandboxStatus = "ok",
        reason: str = "",
        stderr_tail: str = "",
        dry_run: bool = True,
    ) -> None:
        self.status = status
        self.reason = reason
        self.stderr_tail = stderr_tail
        self.dry_run = dry_run
        self.calls: list[dict[str, object]] = []

    async def run(
        self,
        skill: Skill,
        *,
        allowed_tools: Collection[str],
        dispatch: Dispatcher,
        timeout_s: float | None = None,
        workspace: Path | None = None,
        allowed_paths: Collection[Path] = (),
        dry_run: bool = False,
        tool_catalog: Mapping[str, Collection[str]] | None = None,
    ) -> SandboxResult:
        self.calls.append(
            {
                "skill": skill,
                "allowed_tools": tuple(allowed_tools),
                "dispatch": dispatch,
                "timeout_s": timeout_s,
                "dry_run": dry_run,
                # Kept, not swallowed: a fake that dropped the catalogue would hide the one argument
                # that makes the dry run refuse a capability name.
                "tool_catalog": dict(tool_catalog or {}),
            }
        )
        return SandboxResult(
            status=self.status,
            reason=self.reason,
            exit_code=0,
            pid=1234,
            executable="python.exe",
            interpreter_pid=1234,
            timed_out=self.status == "timeout",
            quarantine_recommended=self.status == "violation",
            tree_kill=True,
            duration_ms=12.5,
            calls=(),
            stderr_tail=self.stderr_tail,
            dry_run=self.dry_run and dry_run,
        )


def _draft(**overrides: object) -> str:
    """One well-formed answer, as the model would return it (a JSON string, not a dict)."""
    document: dict[str, object] = {
        "name": "save-notepad-note",
        "description": "Save the text in a Notepad window to a file on disk.",
        "capabilities": ["uia.read", "uia.act"],
        "entry": "scripts/main.py",
        "script": GOOD_SCRIPT,
    }
    document.update(overrides)
    return json.dumps(document)


def _transcript(count: int = PROPOSAL_MIN_STEPS) -> list[StepRecord]:
    """The first ``count`` steps of :data:`TRANSCRIPT` (padded when a test needs more)."""
    steps = list(TRANSCRIPT)
    for index in range(len(steps) + 1, count + 1):
        steps.append(
            StepRecord(
                index=index,
                tool="shell.run",
                target="cmdlet=Get-Date",
                status="ok",
                args={},
            )
        )
    return steps[:count]


def _skills_root_listing() -> tuple[str, ...]:
    root = paths.skills_dir()
    if not root.exists():
        return ()
    return tuple(sorted(path.name for path in root.iterdir()))


def _staging_leftovers() -> tuple[str, ...]:
    home = paths.data_dir()
    if not home.exists():
        return ()
    return tuple(sorted(path.name for path in home.iterdir() if path.name.startswith(".")))


# --------------------------------------------------------------------------- the proposal on disk


async def test_a_generated_proposal_is_written_outside_the_library() -> None:
    """4.1 (a): ``<data home>/proposals/<id>/SKILL.md`` + the script, and nothing in the library."""
    sandbox = FakeSandbox()
    proposer = SkillProposer(CountingProvider(), sandbox)
    before = _skills_root_listing()

    proposal = await proposer.propose(_transcript(), "saved the note in Notepad")

    assert proposal is not None
    assert proposal.id == proposal.directory.name
    assert all(character in "0123456789abcdef" for character in proposal.directory.name)
    assert proposal.directory == paths.proposals_dir() / proposal.id
    assert proposal.directory.is_dir()
    assert (proposal.directory / SKILL_FILE_NAME).is_file()
    assert (proposal.directory / "scripts" / "main.py").is_file()
    assert (proposal.directory / PROPOSAL_FILE_NAME).is_file()
    # The one thing this node must never do: a folder in the live library would be listed, and (with
    # trust) runnable, before anyone looked at it.
    assert _skills_root_listing() == before
    assert not paths.skills_dir().exists()
    assert _staging_leftovers() == ()


async def test_the_written_skill_md_is_what_the_loader_reads() -> None:
    sandbox = FakeSandbox()
    proposer = SkillProposer(CountingProvider(), sandbox)

    proposal = await proposer.propose(_transcript(), "saved the note")
    assert proposal is not None

    text = (proposal.directory / SKILL_FILE_NAME).read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "name: save-notepad-note" in text
    assert "trust: draft" in text
    assert "entry: scripts/main.py" in text
    assert "capabilities:\n- uia.read\n- uia.act" in text
    # The folder name is a proposal id, not the skill's name: the loader refuses it as a skill
    # exactly as it should — turning the folder into a skill is 4.2's move, not this module's.
    staged, errors = scan(paths.proposals_dir())
    assert not staged
    assert errors and "does not match its folder" in errors[0].detail


async def test_the_verdicts_survive_a_restart(tmp_path: Path) -> None:
    """4.1 (b): lint and the dry run are on disk, so a fresh read sees exactly what was recorded."""
    sandbox = FakeSandbox(status="failed", reason="KeyError: 'windows'", stderr_tail="Traceback…")
    proposer = SkillProposer(CountingProvider(), sandbox)

    proposal = await proposer.propose(_transcript(), "saved the note")
    assert proposal is not None

    reloaded = load_proposal(proposal.directory)

    assert reloaded is not None
    assert reloaded.id == proposal.id
    assert reloaded.name == proposal.name
    assert reloaded.capabilities == proposal.capabilities
    assert reloaded.lint == proposal.lint
    assert reloaded.dry_run == proposal.dry_run
    assert reloaded.dry_run.status == "failed"
    assert reloaded.script == proposal.script
    assert reloaded.task_summary == "saved the note"


async def test_the_proposal_records_the_generation_it_came_from() -> None:
    proposer = SkillProposer(CountingProvider(), FakeSandbox())

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert proposal.entry == "scripts/main.py"
    assert proposal.description == "Save the text in a Notepad window to a file on disk."
    assert proposal.capabilities == ("uia.act", "uia.read")


# --------------------------------------------------------------------------- nothing written


async def test_a_model_answer_that_is_not_json_writes_nothing() -> None:
    proposer = SkillProposer(CountingProvider("I think you should save the file."), FakeSandbox())

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is None
    assert not paths.proposals_dir().exists()
    assert _staging_leftovers() == ()


async def test_a_model_that_cannot_be_reached_writes_nothing() -> None:
    """No key, no catalog entry: a reported reason and no card, never an exception."""
    proposer = SkillProposer(
        CountingProvider(RuntimeError("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is not set")),
        FakeSandbox(),
    )

    assert await proposer.propose(_transcript(), "saved the note") is None
    assert not paths.proposals_dir().exists()
    record = json.loads(proposer.failures_path.read_text(encoding="utf-8").splitlines()[0])
    assert record["stage"] == "model"
    assert "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY" in record["reason"]


@pytest.mark.parametrize(
    "draft",
    [
        pytest.param(_draft(name="Save Note"), id="not-a-slug"),
        pytest.param(_draft(capabilities=["uia.click"]), id="tool-name-as-capability"),
        pytest.param(_draft(capabilities=["fs.write"]), id="fs-without-a-root"),
        pytest.param(
            _draft(entry="scripts/main.py", script=None), id="entry-without-a-script"
        ),
        pytest.param(_draft(script="   \n"), id="empty-script"),
        pytest.param(_draft(entry="../escape.py"), id="entry-outside-the-folder"),
        pytest.param(
            _draft(name="save-notepad-note", capabilities=["uia.read"], script="x" * 70_000),
            id="script-too-long",
        ),
    ],
)
async def test_a_draft_the_loader_refuses_writes_nothing(draft: str) -> None:
    """The loader is the validator: its answer decides, and a refusal costs the disk nothing."""
    proposer = SkillProposer(CountingProvider(draft), FakeSandbox())

    assert await proposer.propose(_transcript(), "saved the note") is None
    assert not paths.proposals_dir().exists()
    assert _staging_leftovers() == ()


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("scripts/main.py", "scripts/main.py"),
        ("main.py", "scripts/main.py"),
        ("scripts\\main.py", "scripts/main.py"),
        ("../escape.py", None),
        ("C:/Windows/evil.py", None),
        ("assets/notes.py", None),
        ("scripts/main.txt", None),
        ("", None),
    ],
)
def test_an_entry_must_live_inside_the_proposal(entry: str, expected: str | None) -> None:
    """A draft that would write outside its own folder is refused, not repaired."""
    draft = proposer_module.DraftSkill.model_validate(
        {"name": "x-y", "description": "d", "entry": entry}
    )

    assert proposer_module._relative_entry(draft) == expected


# --------------------------------------------------------------------------- the triggers


async def test_a_two_step_task_is_not_a_procedure() -> None:
    """4.1 (e): below ``PROPOSAL_MIN_STEPS`` the utility slot is not even asked."""
    provider = CountingProvider()
    proposer = SkillProposer(provider, FakeSandbox())

    assert await proposer.propose(_transcript(2), "opened Notepad") is None
    assert provider.calls == []
    assert not paths.proposals_dir().exists()


async def test_a_name_already_in_the_library_is_not_proposed() -> None:
    """The cheap half of 4.2's "a second accept is a 409": no card for a certain duplicate."""
    folder = paths.skills_dir() / "save-notepad-note"
    folder.mkdir(parents=True)
    (folder / SKILL_FILE_NAME).write_text(
        "---\nname: save-notepad-note\ndescription: existing\n---\n\nDo the thing.\n",
        encoding="utf-8",
    )
    before = _skills_root_listing()
    proposer = SkillProposer(CountingProvider(), FakeSandbox())

    assert await proposer.propose(_transcript(), "saved the note") is None
    assert not paths.proposals_dir().exists()
    assert _skills_root_listing() == before


# --------------------------------------------------------------------------- the dry run


async def test_the_dry_run_executes_the_script_without_a_tool_or_an_audit_row() -> None:
    """4.1 (c) through the real sandbox: the child runs, every capability is answered by a stub."""
    script = (
        "import allice_skill\n"
        "\n"
        "reply = allice_skill.call('fs.read', path='notes.txt')\n"
        "assert reply == {'dry_run': True}, reply\n"
    )
    proposer = SkillProposer(
        CountingProvider(
            _draft(capabilities=["fs.read"], allowed_paths=[str(paths.data_dir())], script=script)
        ),
        Sandbox(),
    )

    proposal = await proposer.propose(_transcript(), "read a note")

    assert proposal is not None
    assert proposal.dry_run.status == "ok", proposal.dry_run
    assert proposal.dry_run.ok is True
    # No gate ran: the gate is the only writer of a decision row, and there is no trail at all.
    assert not (paths.data_dir() / "audit.jsonl").exists()


async def test_the_sandbox_answers_a_dry_run_itself_and_never_calls_the_dispatcher(
    tmp_path: Path,
) -> None:
    """The substitution lives in the sandbox, so a real dispatcher cannot be reached by mistake."""
    called: list[str] = []

    async def exploding(tool: str, args: Mapping[str, object]) -> CapReply:
        called.append(tool)
        raise AssertionError("a real capability was dispatched during a dry run")

    folder = tmp_path / "probe"
    (folder / "scripts").mkdir(parents=True)
    (folder / "scripts" / "main.py").write_text(
        "import allice_skill\n"
        "\n"
        "reply = allice_skill.call('uia.list_windows')\n"
        "assert reply == {'dry_run': True}, reply\n",
        encoding="utf-8",
    )
    (folder / SKILL_FILE_NAME).write_text(
        "---\nname: probe\ndescription: a probe\ncapabilities: [uia.read]\n"
        "entry: scripts/main.py\n---\n\nProbe.\n",
        encoding="utf-8",
    )
    skills, errors = scan(tmp_path)
    assert not errors and skills

    result = await Sandbox().run(
        skills[0],
        allowed_tools=(),
        dispatch=exploding,
        timeout_s=10.0,
        dry_run=True,
    )

    assert result.status == "ok", result
    assert result.dry_run is True
    assert result.calls[0].tool == "uia.list_windows"
    assert called == []


async def test_the_proposer_asks_for_a_dry_run_with_an_unreachable_dispatcher() -> None:
    """The seam from the other side: the proposer's own dispatcher raises if it is ever asked."""
    sandbox = FakeSandbox()
    proposer = SkillProposer(CountingProvider(), sandbox)

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert len(sandbox.calls) == 1
    call = sandbox.calls[0]
    assert call["dry_run"] is True
    assert call["timeout_s"] == proposer_module.DRY_RUN_TIMEOUT_S
    dispatcher = cast(Dispatcher, call["dispatch"])
    with pytest.raises(AssertionError):
        await dispatcher("uia.click", {})
    # The catalogue is the live registry, keyed by tool: a capability is never a key, because the
    # RPC takes tool names and that is the mistake the dry run now refuses.
    catalog = cast(Mapping[str, Collection[str]], call["tool_catalog"])
    assert "proc.run" not in catalog
    assert catalog["app.launch"] == frozenset({"proc.run"})
    assert catalog["uia.click"] == frozenset({"uia.act"})
    assert {"fs.read", "fs.write", "fs.delete"} <= set(catalog)


async def test_a_script_that_cannot_run_is_still_written_and_marked() -> None:
    """4.1 (c): a broken proposal is a card a person can dismiss, not a silent drop."""
    proposer = SkillProposer(
        CountingProvider(_draft(script="def broken(:\n    pass\n")),
        Sandbox(),
    )

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert proposal.directory.is_dir()
    assert proposal.dry_run.status == "failed"
    assert "SyntaxError" in proposal.dry_run.stderr_tail
    assert (proposal.directory / "scripts" / "main.py").is_file()


async def test_a_script_that_never_finishes_is_recorded_as_a_timeout() -> None:
    proposer = SkillProposer(
        CountingProvider(_draft(script="while True:\n    pass\n")),
        Sandbox(),
        dry_run_timeout_s=0.3,
    )

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert proposal.dry_run.status == "timeout"
    assert proposal.dry_run.ok is False
    assert "0.3 s" in proposal.dry_run.detail


async def test_an_instructions_only_proposal_skips_the_dry_run() -> None:
    """``skipped`` is not ``ok``: nothing to run and "it ran clean" are different claims."""
    sandbox = FakeSandbox()
    proposer = SkillProposer(CountingProvider(_draft(entry=None, script=None)), sandbox)

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert proposal.script is None
    assert proposal.dry_run.status == "skipped"
    assert sandbox.calls == []
    assert "entry:" not in (proposal.directory / SKILL_FILE_NAME).read_text(encoding="utf-8")


# --------------------------------------------------------------------------- lint on the proposal


async def test_the_lint_findings_are_stored_beside_the_proposal() -> None:
    """4.1 (b): a flagged proposal is written *with* its findings, never held back or hidden."""
    script = 'import allice_skill\n\nAPI_KEY = "abcdefabcdefabcdef"\n'
    sandbox = FakeSandbox()
    proposer = SkillProposer(
        CountingProvider(_draft(capabilities=["uia.read"], script=script)),
        sandbox,
    )

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert [finding.rule for finding in proposal.lint] == ["secret"]
    assert proposal.lint[0].path == "scripts/main.py"
    assert proposal.lint[0].line == 3
    assert proposal.clean is False
    reloaded = load_proposal(proposal.directory)
    assert reloaded is not None
    assert reloaded.lint == (
        LintFinding(
            rule="secret",
            message=reloaded.lint[0].message,
            line=3,
            path="scripts/main.py",
        ),
    )


async def test_a_clean_proposal_reports_itself_clean() -> None:
    proposer = SkillProposer(CountingProvider(), FakeSandbox())

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert proposal.lint == ()
    assert proposal.clean is True
    assert proposal.dry_run == DryRun(
        status="ok",
        detail="the script started and finished with every capability stubbed",
        stderr_tail="",
        duration_ms=12.5,
    )


# --------------------------------------------------------------------------- reading a folder back


def test_a_folder_that_is_not_a_proposal_reads_as_none(tmp_path: Path) -> None:
    assert load_proposal(tmp_path) is None
    (tmp_path / PROPOSAL_FILE_NAME).write_text("not json", encoding="utf-8")
    assert load_proposal(tmp_path) is None
    (tmp_path / PROPOSAL_FILE_NAME).write_text("[]", encoding="utf-8")
    assert load_proposal(tmp_path) is None
    (tmp_path / PROPOSAL_FILE_NAME).write_text('{"name": "x"}', encoding="utf-8")
    assert load_proposal(tmp_path) is None


def test_the_proposal_dataclass_is_frozen() -> None:
    """A proposal is a record of what was written; a card must not be able to edit it in place."""
    proposal = Proposal(
        id="abc",
        name="x-y",
        description="d",
        capabilities=(),
        directory=Path("x"),
        skill_file=Path("x") / SKILL_FILE_NAME,
        script=None,
        lint=(),
        dry_run=DryRun(status="skipped"),
        created_at=0.0,
    )

    with pytest.raises(AttributeError):
        proposal.name = "other"  # type: ignore[misc]


def _verdict(status: DryRunStatus, *, detail: str = "", stderr_tail: str = "") -> Proposal:
    """One proposal carrying exactly the dry-run verdict a gate reads (GR-035 / node 8.2)."""
    return Proposal(
        id="abc",
        name="notepad-write-verify-text",
        description="d",
        capabilities=(),
        directory=Path("x"),
        skill_file=Path("x") / SKILL_FILE_NAME,
        script=None,
        lint=(),
        dry_run=DryRun(status=status, detail=detail, stderr_tail=stderr_tail),
        created_at=0.0,
    )


@pytest.mark.parametrize("status", ["ok", "skipped"])
def test_a_clean_or_skipped_dry_run_blocks_nothing(status: DryRunStatus) -> None:
    """``DryRun.ok``'s two allowed verdicts are exactly the ones that do not block."""
    proposal = _verdict(status, detail="clean")

    assert proposal.clean is True
    assert dry_run_block(proposal) is None


@pytest.mark.parametrize(
    ("status", "phrase"),
    [
        ("failed", "the dry run failed"),
        ("timeout", "the dry run timed out"),
        ("violation", "the dry run was refused as a violation"),
    ],
)
def test_a_blocking_dry_run_is_a_sentence_with_its_reason_and_tail(
    status: DryRunStatus, phrase: str
) -> None:
    """One rule, as the sentence accept/promotion/scan all raise (8.2 a)."""
    proposal = _verdict(
        status,
        detail="AttributeError: 'NoneType' object has no attribute 'call'",
        stderr_tail="Traceback (most recent call last):\n  ...\nAttributeError: boom",
    )

    block = dry_run_block(proposal)

    assert block is not None
    assert block.startswith(phrase)
    assert "'NoneType' object has no attribute 'call'" in block
    assert "AttributeError: boom" in block  # the tail of a traceback is what a reviewer needs


def test_a_blocking_dry_run_with_no_detail_still_says_something() -> None:
    """An empty verdict is still refused — silence is not a clean run."""
    block = dry_run_block(_verdict("failed"))

    assert block == "the dry run failed: the sandbox reported no detail"


async def test_a_provider_is_asked_for_the_utility_slot_only() -> None:
    """R-002: a proposal never spends the chat or vision model."""
    provider = CountingProvider()
    proposer = SkillProposer(provider, FakeSandbox())

    assert await proposer.propose(_transcript(), "saved the note") is not None
    assert provider.calls[:2] == ["utility", "request"]


# --------------------------------------------------------------------------- the tool catalogue


def _catalogue_specs() -> tuple[object, ...]:
    """The shipped tools plus the three ``fs.*`` ones, exactly as the proposer builds them."""
    return (*default_registry().specs(), *fs_tools(paths.data_dir()))


def test_the_instructions_carry_every_live_tool_name_and_parameters() -> None:
    """Node 4.1 (defect fix): the prompt lists tools, read off the declarations, not prose.

    The two names the measured defect got wrong are asserted by name: ``app.launch`` (the tool for
    ``proc.run``) and ``shell.run(cmdlet)`` (whose parameter the old prompt called ``command``).
    """
    specs = _catalogue_specs()
    text = proposer_module._instructions(specs)  # type: ignore[arg-type]

    for spec in specs:
        assert f"- {spec.name}(" in text  # type: ignore[attr-defined]
        capabilities = ", ".join(sorted(spec.capabilities))  # type: ignore[attr-defined]
        assert f"[{capabilities}]" in text

    assert "- app.launch(name) [proc.run]" in text
    assert "- shell.run(cmdlet) [shell.run]" in text
    assert "- fs.read(path) [fs.read]" in text
    assert "- fs.write(path, text) [fs.write]" in text
    assert "- uia.set_text(window, control, text) [uia.act]" in text
    # The parameter list is the declaration's own, so no hand-written spelling survives:
    assert "command=" not in text
    assert "Call tools, never capabilities" in text


def test_the_instructions_say_the_script_runs_from_top_to_bottom() -> None:
    """A function-only script is "ok" and does nothing: the child runs the file, not a ``main``.

    Measured live (node 6.2 fix pass): the first proposal after the catalogue fix called the right
    tools but defined ``def run()`` and never called it, so its run finished
    ``task.done {steps: 0}`` — a clean no-op. The rule is in the instructions so the generated file
    actually executes.
    """
    text = proposer_module._instructions(_catalogue_specs())  # type: ignore[arg-type]

    assert "from top to bottom" in text
    assert "nothing calls your functions" in text
    assert "__main__" in text


def test_a_renamed_parameter_reaches_the_instruction() -> None:
    """A declaration is the only source of the line: renaming its parameter renames the prompt."""
    present: list[str] = []

    @control_tool(
        name="probe.act",
        description="Click one probe.",
        capabilities=["uia.act"],
    )
    def probe(target: str) -> Observation:
        present.append(target)
        return Observation(status="ok", summary="probed")

    spec = spec_of(probe)
    assert spec is not None

    text = proposer_module._instructions((spec,))

    assert "- probe.act(target) [uia.act] — Click one probe." in text


async def test_the_model_receives_the_catalogue_as_its_instructions() -> None:
    """The catalogue is not a helper nobody calls: it is what the utility model is given."""
    provider = CountingProvider()

    assert await SkillProposer(provider, FakeSandbox()).propose(_transcript(), "saved the note")

    sent = provider.instructions[0]
    for spec in default_registry().specs():
        assert f"- {spec.name}(" in sent
    assert "TOOLS — the only names" in sent


# ------------------------------------------------------------------- the dry run's vocabulary


async def test_a_script_that_calls_a_capability_fails_its_dry_run() -> None:
    """The measured defect: ``call("proc.run")`` must fail here, not quarantine the skill later.

    ``proc.run`` is a capability; the tool is ``app.launch``. The dry run now refuses the name and
    says both things, instead of answering the stub and letting the accepted skill die on its first
    run with "not in the tools it declared".
    """
    script = "import allice_skill\n\nallice_skill.call('proc.run', command='notepad.exe')\n"
    proposer = SkillProposer(
        CountingProvider(_draft(capabilities=["proc.run"], script=script)),
        Sandbox(),
    )

    proposal = await proposer.propose(_transcript(), "opened Notepad")

    assert proposal is not None
    assert proposal.dry_run.status == "violation"
    assert proposal.dry_run.ok is False
    detail = proposal.dry_run.detail
    assert "'proc.run'" in detail
    assert "that is a capability, not a tool" in detail
    assert "declared capabilities (proc.run)" in detail
    assert "app.launch" in detail
    # Nothing was dispatched and nothing was gated: a dry run is not an action.
    assert not (paths.data_dir() / "audit.jsonl").exists()


async def test_a_script_that_calls_an_unknown_tool_fails_its_dry_run() -> None:
    script = "import allice_skill\n\nallice_skill.call('proc.launch', name='notepad')\n"
    proposer = SkillProposer(
        CountingProvider(_draft(capabilities=["proc.run"], script=script)),
        Sandbox(),
    )

    proposal = await proposer.propose(_transcript(), "opened Notepad")

    assert proposal is not None
    assert proposal.dry_run.status == "violation"
    assert "'proc.launch'" in proposal.dry_run.detail
    assert "no tool has that name" in proposal.dry_run.detail
    assert "app.launch" in proposal.dry_run.detail


async def test_a_script_calling_a_tool_whose_capability_is_undeclared_fails_the_dry_run() -> None:
    """The same quarantine, one step earlier: ``uia.click`` needs ``uia.act``."""
    script = (
        "import allice_skill\n"
        "\n"
        "allice_skill.call('uia.click', window='Notepad', control='Save')\n"
    )
    proposer = SkillProposer(
        CountingProvider(_draft(capabilities=["uia.read"], script=script)),
        Sandbox(),
    )

    proposal = await proposer.propose(_transcript(), "saved the note")

    assert proposal is not None
    assert proposal.dry_run.status == "violation"
    detail = proposal.dry_run.detail
    assert "'uia.click'" in detail
    assert "it needs uia.act" in detail
    assert "declares uia.read" in detail
    assert "Add uia.act to 'capabilities'" in detail


async def test_a_script_that_calls_real_tools_with_real_parameters_runs_clean() -> None:
    """The positive half: the names and parameters in the catalogue are what the dry run accepts."""
    script = (
        "import allice_skill\n"
        "\n"
        "allice_skill.call('app.launch', name='notepad')\n"
        "allice_skill.call('fs.write', path='notes/today.txt', text='hola')\n"
        "reply = allice_skill.call('fs.read', path='notes/today.txt')\n"
        "assert reply == {'dry_run': True}, reply\n"
    )
    proposer = SkillProposer(
        CountingProvider(
            _draft(
                capabilities=["proc.run", "fs.write", "fs.read"],
                allowed_paths=[str(paths.data_dir())],
                script=script,
            )
        ),
        Sandbox(),
    )

    proposal = await proposer.propose(_transcript(), "wrote a note")

    assert proposal is not None
    assert proposal.dry_run.status == "ok", proposal.dry_run
    assert proposal.dry_run.ok is True
    assert set(proposal.capabilities) == {"proc.run", "fs.write", "fs.read"}


# --------------------------------------------------------------------------- a visible failure


def test_the_generation_budget_fits_the_measured_gateway_latency() -> None:
    """D1: a 154.5 s answer (6.2, real gateway) must not be cut off; 240 s is the measured bound."""
    assert proposer_module.GENERATION_TIMEOUT_S >= 240.0


async def test_a_timed_out_generation_is_warned_and_recorded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Node 4.1 (defect fix): a failure is visible — a WARNING and a line in the data home.

    The measured silence was a 20 s timeout against a 154.5 s gateway: ``propose()`` returned
    ``None``, nothing was announced, and the person saw no card and no reason. Both surfaces are
    asserted here; the warning is what a developer running the sidecar in a terminal sees, the file
    is what a person or a developer can read afterwards.
    """
    proposer = SkillProposer(SlowProvider(), FakeSandbox(), generation_timeout_s=0.05)

    with caplog.at_level(logging.WARNING, logger="allice_core.skills.proposer"):
        assert await proposer.propose(_transcript(), "saved the note") is None

    assert not paths.proposals_dir().exists()
    assert "the utility model did not answer within 0.05 s" in caplog.text
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert caplog.records[0].name == "allice_core.skills.proposer"
    assert str(proposer.failures_path) in caplog.records[0].getMessage()

    assert proposer.failures_path == paths.data_dir() / proposer_module.FAILURE_FILE_NAME
    lines = proposer.failures_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    stored = json.loads(lines[0])
    assert stored["stage"] == "timeout"
    assert "0.05 s" in stored["reason"]
    assert stored["steps"] == PROPOSAL_MIN_STEPS
    assert stored["generationTimeoutS"] == 0.05
    assert stored["durationMs"] > 0
    assert stored["at"].endswith("Z")


async def test_an_unusable_answer_is_recorded_with_its_stage() -> None:
    """A prose answer is a generation failure too, so it lands in the same file with its stage."""
    proposer = SkillProposer(CountingProvider("I would save the file."), FakeSandbox())

    assert await proposer.propose(_transcript(), "saved the note") is None

    stored = json.loads(proposer.failures_path.read_text(encoding="utf-8").splitlines()[0])
    assert stored["stage"] == "parse"
    assert "JSON object" in stored["reason"]


async def test_each_failed_generation_appends_one_line(tmp_path: Path) -> None:
    proposer = SkillProposer(
        SlowProvider(),
        FakeSandbox(),
        generation_timeout_s=0.01,
        failures_path=tmp_path / "home" / "proposal-failures.jsonl",
    )

    assert await proposer.propose(_transcript(), "one") is None
    assert await proposer.propose(_transcript(), "two") is None

    lines = proposer.failures_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert [json.loads(line)["stage"] for line in lines] == ["timeout", "timeout"]


async def test_an_unwritable_failure_file_never_breaks_the_task(tmp_path: Path) -> None:
    """The record is a surface, not a contract: a read-only data home costs the line only."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    proposer = SkillProposer(
        SlowProvider(),
        FakeSandbox(),
        generation_timeout_s=0.01,
        failures_path=blocker / "proposal-failures.jsonl",
    )

    assert await proposer.propose(_transcript(), "saved the note") is None

