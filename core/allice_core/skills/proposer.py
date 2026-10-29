"""Voyager-lite: turn one finished task into a candidate skill on disk (SP-7 node 4.1).

The loop this module is half of: a task succeeds, the model that watched it writes a reusable skill,
and a person decides whether that skill may exist. This half is deliberately the *inert* one.

Four rules shape it, and each one is a place the design could have gone wrong:

* **A proposal is not a skill.** Generation writes everything under
  :func:`allice_core.paths.proposals_dir` — a sibling of the library root, never inside it — and the
  live library is touched exactly once, read-only, to answer "is this name already taken?" (the
  cheap half of the accept-time 409). Nothing on this path sets trust, seeds the ladder, or
  promotes anything: the files wait for a person. Acceptance is a *separate* decision on a
  separate object (:class:`ProposalReviewer`, node 4.2) and it is the only code here that writes the
  library — because a person pressed Accept, never because a task succeeded.
* **The loader decides what a skill is.** The generated front matter is written to a staging folder
  and handed to :func:`allice_core.skills.loader.scan`, so the slug name, the closed nine
  capabilities, the ``fs.*`` ⇒ ``allowed_paths`` rule and the ``entry`` existence rule are enforced
  by the same code that will load the skill after it is accepted. A second validator here would be
  a second definition of a skill, and the two would drift.
* **Lint reports, it does not refuse.** The findings are stored beside the proposal and shown on
  the card; a proposal that trips every rule is still written, because the reviewer is the decision
  and a hidden proposal is a decision made by a regex. The rules themselves live in
  :mod:`allice_core.skills.lint`.
* **The dry run proves it runs, not what it does.** The generated script is executed in the branch-2
  sandbox with ``dry_run=True``: the child really starts, so a syntax error or an immediate crash
  surfaces, and every capability request is answered ``{"dry_run": True}`` — no gate, no tool, no
  audit row and no chance of the proposal acting on the machine before anyone read it. A failed dry
  run does **not** suppress the proposal either: it is recorded as a verdict and the card shows it,
  because "it crashed on a `KeyError`" is exactly the sort of thing a reviewer should know.

One bounded model call, one attempt, no retries (node 4.1). A failure at any stage — no key, a
timeout, prose instead of JSON, a name the loader refuses, a folder that cannot be written — writes
nothing at all and returns ``None`` with the reason in the log. A half-written proposal on a card is
worse than no card: it would be reviewed as if it were complete.

**Triggers** (node 4.1 (e), deliberately narrow): at least :data:`PROPOSAL_MIN_STEPS` recorded
steps, no skill of the generated name in the library, and — enforced one level up, per process — at
most one proposal per ``service.PROPOSAL_COOLDOWN_S``. A two-step task is not a procedure; a task
whose name already exists is a duplicate a person would dismiss; and a proposal after every task
would turn a useful signal into noise.
"""

from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypeAlias, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_ai import Agent

from allice_core import paths as paths_module
from allice_core.agent import ModelProvider
from allice_core.control.capabilities import ALL_CAPABILITIES
from allice_core.control.redact import redact_text
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import SKILL_PROPOSAL, SkillProposal
from allice_core.skills import lint as lint_module
from allice_core.skills.gitrepo import GitCommit, SkillRepo
from allice_core.skills.library import SkillEntry, SkillLibrary, SkillLibraryUnavailable
from allice_core.skills.lint import LintFinding, LintRule
from allice_core.skills.loader import SKILL_FILE_NAME, Skill, scan
from allice_core.skills.sandbox import CapReply, Dispatcher, Sandbox, SandboxResult
from allice_core.skills.trust import InvalidTrustTransition, UnknownSkill

if TYPE_CHECKING:
    from allice_core.control.planner import StepRecord

__all__ = [
    "DRY_RUN_TIMEOUT_S",
    "GENERATION_TIMEOUT_S",
    "MAX_DIFF_CHARS",
    "PROPOSAL_FILE_NAME",
    "PROPOSAL_MIN_STEPS",
    "DryRun",
    "DryRunSandbox",
    "DryRunStatus",
    "Proposal",
    "ProposalConflict",
    "ProposalRejected",
    "ProposalReviewer",
    "ProposalStatus",
    "ProposalStoreUnavailable",
    "ReviewOutcome",
    "SkillProposer",
    "UnknownProposal",
    "lint_messages",
    "load_proposal",
    "proposal_diff",
    "publish_proposal",
]

logger = logging.getLogger(__name__)

#: The file beside ``SKILL.md`` that makes a folder a proposal, and the one node 4.2 reads.
PROPOSAL_FILE_NAME: Final = "proposal.json"

#: Prefix of the staging folder a proposal is built in. It lives **beside** the proposals root (in
#: the data home), never inside it, so a listing of proposals can never see a half-written one.
_STAGING_PREFIX: Final = ".skill-proposal-"

#: How long one proposal may take to write a skill. A generation is a single structured answer, not
#: a conversation; anything slower is the gateway, and the task's own success must not be waiting on
#: it (the hand-off is a background task, so this bound only decides when to give up).
GENERATION_TIMEOUT_S: Final = 20.0

#: How long a generated script may run in the dry run. Short on purpose: this proves the script
#: starts, not that it finishes a job — a proposal that needs more is one a person should run.
DRY_RUN_TIMEOUT_S: Final = 5.0

#: Fewest recorded steps that can add up to a procedure (node 4.1 e). Two steps is a click and a
#: keystroke, which is not worth a skill; three is "look, act, verify".
PROPOSAL_MIN_STEPS: Final = 3

#: How much of the finished task's summary a proposal keeps. It is the model's own sentence about
#: what was done — useful on the card, and bounded because it is model output.
MAX_TASK_SUMMARY_CHARS: Final = 300

#: Longest transcript line put into the prompt, per field.
MAX_STEP_FIELD_CHARS: Final = 200

#: Longest script the model may return. A generated skill is a handful of capability calls; a
#: 200 KB answer is a runaway, and writing it into an approved-looking folder would be worse than
#: dropping it.
MAX_SCRIPT_CHARS: Final = 60_000

#: The one shape a generated entry may take: a ``.py`` file under ``scripts/`` inside the proposal.
#: Enforced here rather than by the loader because the loader resolves ``entry`` (and would accept
#: ``../../elsewhere.py`` as long as the file exists) — the proposal folder has to own everything a
#: reviewer is shown, or "review this folder" is a lie.
_ENTRY_PATTERN: Final = re.compile(r"^scripts/[A-Za-z0-9_.-]+\.py$")

#: The folder name a proposal has — and therefore the only id ``GET /skills/proposals/{id}`` will
#: resolve. Checked before the path is built, so an id from a URL can never name anything but a
#: direct child of the proposals root (``..`` is not a hex id).
PROPOSAL_ID_PATTERN: Final = re.compile(r"^[0-9a-f]{32}$")

#: Longest diff a card or an event carries. A generated skill is a page of text and a script; the
#: cap exists because the diff is model output repeated four times (list, event, response, DOM) and
#: an unbounded one would be a memory question rather than a review. A capped diff says so in its
#: own last line, so nobody reads a truncated file as a short one.
MAX_DIFF_CHARS: Final = 20_000

DryRunStatus: TypeAlias = Literal["ok", "failed", "timeout", "violation", "skipped"]

#: Where a proposal stands. ``pending`` until a person decides; both decisions are terminal, and
#: the answer is written into ``proposal.json`` so it survives the sidecar being restarted — a
#: second accept after a restart is still a 409 (node 4.2 b).
ProposalStatus: TypeAlias = Literal["pending", "accepted", "dismissed"]


class DryRunSandbox(Protocol):
    """The one thing the proposer needs from the sandbox: a dry run of a candidate script.

    Structural, so the branch-2 :class:`~allice_core.skills.sandbox.Sandbox` is the only production
    implementation while a test can hand in one that never starts a process. ``dry_run`` is part of
    the signature on purpose: a fake that drops it would make the guarantee this module claims
    untestable.
    """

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
    ) -> SandboxResult: ...


class DraftSkill(BaseModel):
    """The JSON object one utility-model call returns, before the loader gets a say.

    Only the *shape* is checked here (a string where a string was asked for). Everything that makes
    a file a skill — the slug, the closed capabilities, the ``fs.*`` root rule — is the loader's
    judgement, applied to the rendered ``SKILL.md`` a few lines later. ``extra="ignore"`` is
    deliberate: a model that adds a helpful ``"notes"`` key has not done anything wrong.
    """

    model_config = ConfigDict(extra="ignore")

    name: str
    description: str
    capabilities: list[str] = Field(default_factory=list)
    allowed_paths: list[str] | None = None
    entry: str | None = None
    script: str | None = None


@dataclass(frozen=True, slots=True)
class DryRun:
    """The verdict of executing a proposal's script with every capability answered by a stub.

    ``status`` is the sandbox's own four-valued answer plus ``skipped`` for an instructions-only
    skill (nothing to run, and pretending otherwise would read as a pass). ``stderr_tail`` is kept
    because a Python traceback is the single most useful thing a reviewer can be shown about a
    generated script, and it is bounded by the sandbox (16 KiB).
    """

    status: DryRunStatus
    detail: str = ""
    stderr_tail: str = ""
    duration_ms: float = 0.0

    @property
    def ok(self) -> bool:
        """Whether there is nothing to report against — a clean run or nothing to run."""
        return self.status in ("ok", "skipped")

    def as_dict(self) -> dict[str, object]:
        """The JSON-ready form written into the proposal's metadata."""
        return {
            "status": self.status,
            "detail": self.detail,
            "stderrTail": self.stderr_tail,
            "durationMs": self.duration_ms,
        }


@dataclass(frozen=True, slots=True)
class Proposal:
    """One candidate skill, as it sits on disk and as node 4.2's card will read it.

    ``directory`` is the whole story: ``SKILL.md``, the optional ``scripts/<entry>`` and the
    metadata file that carries everything below. ``lint`` and ``dry_run`` are copies of what was
    written, so a caller that listed proposals from disk and a caller that just generated one see
    the same object.
    """

    id: str
    name: str
    description: str
    capabilities: tuple[str, ...]
    directory: Path
    skill_file: Path
    script: Path | None
    lint: tuple[LintFinding, ...]
    dry_run: DryRun
    created_at: float
    task_summary: str = ""
    #: ``pending`` until a person decides. Read back from ``proposal.json``, so a list built after a
    #: restart shows the same answer as the process that recorded it.
    status: ProposalStatus = "pending"
    #: When the decision was recorded (epoch seconds), for the card's "already decided" line.
    decided_at: float | None = None
    #: The library skill an accept created; ``None`` for a dismissal and for a pending proposal.
    skill: str | None = None

    @property
    def entry(self) -> str | None:
        """The ``entry`` as the front matter declares it (a path relative to ``directory``)."""
        if self.script is None:
            return None
        return self.script.relative_to(self.directory).as_posix()

    @property
    def clean(self) -> bool:
        """Whether the proposal has no lint findings *and* a clean dry run."""
        return not self.lint and self.dry_run.ok


class SkillProposer:
    """Writes one candidate skill per successful task, and never touches the live library.

    Args:
        model_provider: The slot router the rest of the sidecar uses, called as
            ``provider("utility")`` (R-002 — never the chat slot). Production wiring is
            :func:`allice_core.agent.routing_model_provider`, which resolves ``models.utility`` and
            builds the routed model from the current document; tests inject a ``FunctionModel``, and
            no test reaches the network. A resolution failure (no key, a bad id) is a logged reason
            and no proposal, exactly like a generation failure.
        sandbox: The branch-2 sandbox, used **only** with ``dry_run=True``. Defaults to a real
            :class:`~allice_core.skills.sandbox.Sandbox`; a test injects one that never starts a
            process.
        proposals_root: Where proposals are written; :func:`allice_core.paths.proposals_dir` by
            default. Injected so a test can pin an unrelated folder and prove nothing lands in the
            library.
        skills_root: The live library root, read **for names only** — never for a body, never for a
            trust row, never written. :func:`allice_core.paths.skills_dir` by default.
        dry_run_timeout_s: The dry run's wall clock (:data:`DRY_RUN_TIMEOUT_S`); a test lowers it to
            exercise the ``timeout`` verdict without a five-second test.
        clock: Epoch seconds, so the metadata's ``createdAt`` is assertable.
        bus: Where a finished proposal is announced as ``skill.proposal`` (node 4.2 d). Optional:
            a test that only cares about the files passes none, and the generation still works —
            the proposal then simply has no card. Publication can never fail the write.
    """

    def __init__(
        self,
        model_provider: ModelProvider,
        sandbox: DryRunSandbox | None = None,
        *,
        proposals_root: Path | None = None,
        skills_root: Path | None = None,
        dry_run_timeout_s: float = DRY_RUN_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
        bus: EventBus | None = None,
    ) -> None:
        self._model_provider = model_provider
        self._sandbox = sandbox if sandbox is not None else Sandbox()
        self._root = (
            Path(proposals_root) if proposals_root is not None else paths_module.proposals_dir()
        )
        self._skills_root = (
            Path(skills_root) if skills_root is not None else paths_module.skills_dir()
        )
        self._dry_run_timeout_s = dry_run_timeout_s
        self._clock = clock
        self._bus = bus

    @property
    def root(self) -> Path:
        """Where this proposer writes (never the library root — that is the point of the split)."""
        return self._root

    # ------------------------------------------------------------------ the one entry point

    async def propose(self, transcript: Sequence[StepRecord], task_summary: str) -> Proposal | None:
        """Generate, validate, lint and dry-run one candidate skill; ``None`` when there is none.

        Args:
            transcript: The finished task's steps, in order — a **copy** the caller owns, so a task
                that starts while this runs cannot change what is being summarised.
            task_summary: The model's one-sentence account of what the task did, used in the prompt
                and stored on the proposal (bounded).

        Returns:
            The :class:`Proposal` that was written, or ``None``. ``None`` always means **nothing was
            written**: fewer than :data:`PROPOSAL_MIN_STEPS` steps, a generation that failed or
            timed out, a draft the loader refused, a name already in the library, or a folder that
            could not be created. Every one of those is a logged reason, never an exception — the
            caller is a background task whose whole contract is "the task already ended".
        """
        if len(transcript) < PROPOSAL_MIN_STEPS:
            logger.debug(
                "no skill proposal: the task recorded %d step(s), below the %d a procedure needs",
                len(transcript),
                PROPOSAL_MIN_STEPS,
            )
            return None

        draft = await self._generate(transcript, task_summary)
        if draft is None:
            return None

        if draft.entry and draft.script is None:
            logger.info(
                "no skill proposal: the draft declares the entry %r without a script to write",
                draft.entry,
            )
            return None
        if draft.script is not None and not draft.script.strip():
            logger.info("no skill proposal: the draft's script is empty")
            return None

        entry = _relative_entry(draft) if draft.script is not None else None
        if draft.script is not None and entry is None:
            logger.info(
                "no skill proposal: the draft's entry %r is not a script inside the proposal",
                draft.entry,
            )
            return None

        if draft.name.strip() in self._existing_names():
            logger.info(
                "no skill proposal: a skill named %r is already in the library", draft.name.strip()
            )
            return None

        proposal = await self._write(draft, entry, task_summary)
        if proposal is None:
            return None
        # The write is already durable, so the announcement is a best-effort *after* it: a bus that
        # is gone costs the card, never the proposal.
        if self._bus is not None:
            await publish_proposal(self._bus, proposal)
        return proposal

    # ------------------------------------------------------------------ generation

    async def _generate(
        self, transcript: Sequence[StepRecord], task_summary: str
    ) -> DraftSkill | None:
        """One bounded ``utility``-slot request; the draft, or ``None`` with a logged reason."""
        try:
            routed = self._model_provider("utility")
        except Exception as exc:
            logger.info("no skill proposal: the utility model could not be resolved: %s", exc)
            return None

        agent: Agent[None, str] = Agent(
            routed.model,
            output_type=str,
            instructions=GENERATION_INSTRUCTIONS,
            retries=0,
        )
        prompt = _prompt(transcript, task_summary)
        try:
            async with asyncio.timeout(GENERATION_TIMEOUT_S):
                result = await agent.run(prompt)
        except TimeoutError:
            logger.info(
                "no skill proposal: the utility model did not answer within %g s",
                GENERATION_TIMEOUT_S,
            )
            return None
        except Exception as exc:
            logger.info("no skill proposal: the utility model failed: %s", _reason(exc))
            return None
        return _draft_from(result.output)

    # ------------------------------------------------------------------ writing

    async def _write(
        self, draft: DraftSkill, entry: str | None, task_summary: str
    ) -> Proposal | None:
        """Stage, load-check, dry-run, then rename into ``<proposals root>/<id>``.

        The order is the safety property: the loader scan and the dry run happen **in the staging
        folder**, where the :class:`~allice_core.skills.loader.Skill` it produced is coherent (its
        ``entry`` and ``allowed_paths`` resolve inside it), and the rename moves exactly those
        bytes. A draft the loader refuses never reaches the proposals root — except the script that
        *fails* its dry run, which is written and marked, because a reviewer has to see it to
        dismiss it.
        """
        name = draft.name.strip()
        staging: Path | None = None
        try:
            staging = Path(
                tempfile.mkdtemp(dir=_parent_dir(self._root), prefix=_STAGING_PREFIX)
            )
            folder = staging / name
            folder.mkdir()
            script_path: Path | None = None
            if entry is not None and draft.script is not None:
                script_path = _write_script(folder, entry, draft.script)
            (folder / SKILL_FILE_NAME).write_text(
                _render_skill(draft, entry), encoding="utf-8", newline="\n"
            )

            skill = _load_staged(staging, name)
            if skill is None:
                return None

            dry_run = await self._dry_run(skill)
            findings = lint_module.lint_tree(folder)

            proposal_id = uuid.uuid4().hex
            self._root.mkdir(parents=True, exist_ok=True)
            target = self._root / proposal_id
            proposal = Proposal(
                id=proposal_id,
                name=name,
                description=" ".join(draft.description.split()),
                capabilities=tuple(sorted(str(capability) for capability in skill.capabilities)),
                directory=target,
                skill_file=target / SKILL_FILE_NAME,
                script=target / entry if entry is not None and script_path is not None else None,
                lint=findings,
                dry_run=dry_run,
                created_at=self._clock(),
                task_summary=_clip(task_summary, MAX_TASK_SUMMARY_CHARS),
            )
            self._write_metadata(proposal, folder, entry)
            # Same volume (both under the data home), so this is a rename and not a copy: a
            # proposal either appears whole or does not appear.
            os.replace(str(folder), str(target))
        except Exception as exc:
            # The contract is "``None`` means nothing was written", so even a bug here (a rejection
            # from a future validator, a JSON edge) must not escape into the task that handed the
            # transcript over. Cancellation is not caught: it is a shutdown, not a failure.
            logger.warning("no skill proposal: the proposal could not be written: %s", _reason(exc))
            return None
        finally:
            if staging is not None:
                shutil.rmtree(staging, ignore_errors=True)
        logger.info(
            "skill proposal %s (%s) written with %d lint finding(s) and a %s dry run",
            proposal.id,
            proposal.name,
            len(proposal.lint),
            proposal.dry_run.status,
        )
        return proposal

    def _write_metadata(self, proposal: Proposal, folder: Path, entry: str | None) -> None:
        """Write the proposal's metadata beside ``SKILL.md``, atomically.

        One file, and it is the one that survives a restart: ``lint`` and ``dryRun`` live here
        rather than in memory precisely so a card drawn after the sidecar was restarted shows the
        same verdicts as the process that produced them. Written to a temp name and renamed, so a
        reader never sees half a JSON document.
        """
        document = {
            "id": proposal.id,
            "name": proposal.name,
            "description": proposal.description,
            "capabilities": list(proposal.capabilities),
            "entry": entry,
            "createdAt": proposal.created_at,
            "taskSummary": proposal.task_summary,
            "lint": [finding.as_dict() for finding in proposal.lint],
            "dryRun": proposal.dry_run.as_dict(),
            "status": proposal.status,
        }
        if proposal.decided_at is not None:
            document["decidedAt"] = proposal.decided_at
        if proposal.skill is not None:
            document["skill"] = proposal.skill
        temporary = folder / f".{PROPOSAL_FILE_NAME}.tmp"
        temporary.write_text(
            json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        os.replace(str(temporary), str(folder / PROPOSAL_FILE_NAME))

    # ------------------------------------------------------------------ the dry run

    async def _dry_run(self, skill: Skill) -> DryRun:
        """Execute the proposal's script with every capability stubbed; record the verdict.

        A skill with no script is ``skipped`` — not ``ok``: the two are different claims, and the
        card has to be able to say "nothing to run" without implying "it ran clean".

        The dispatcher handed to the sandbox raises if it is ever called, which is *not* how the
        guarantee is enforced (the sandbox substitutes its own stub in ``dry_run`` mode); it is how
        a future refactor that breaks the substitution fails loudly instead of quietly reaching a
        tool.
        """
        if skill.entry is None:
            return DryRun(status="skipped", detail="the proposal is instructions-only")
        try:
            result = await self._sandbox.run(
                skill,
                allowed_tools=(),
                dispatch=_unreachable_dispatch,
                timeout_s=self._dry_run_timeout_s,
                dry_run=True,
            )
        except Exception as exc:  # a sandbox bug must not cost the reviewer the proposal
            logger.warning("the dry run of %s could not run: %s", skill.name, _reason(exc))
            return DryRun(
                status="failed",
                detail=f"the dry run could not start: {_reason(exc)}",
            )
        return _verdict(result)

    # ------------------------------------------------------------------ the live library

    def _existing_names(self) -> frozenset[str]:
        """The names already in the live library — the one read outside the proposals root.

        A names-only scan: the proposer never reads a skill's body, never seeds the trust ladder and
        never writes here. Node 4.2 refuses a second accept of the same name; generating a proposal
        that is certain to be refused is a card nobody can act on, so it is cheaper to drop it now.
        """
        skills, _errors = scan(self._skills_root)
        return frozenset(skill.name for skill in skills)


# --------------------------------------------------------------------------- the prompt


GENERATION_INSTRUCTIONS: Final = f"""\
You turn ONE finished Allice computer-control task into a reusable skill.

A skill is a folder with a SKILL.md (instructions) and, optionally, one small Python script that
acts ONLY through the capability channel. Return one JSON object and nothing else — no prose, no
markdown fence:

{{"name": "<lowercase-hyphenated slug, <= 64 chars>",
  "description": "<one or two sentences: what it does and when to use it>",
  "capabilities": ["<capability>", ...],
  "allowed_paths": ["<folder>", ...],
  "entry": "scripts/<file>.py",
  "script": "<the whole Python file, or null for instructions-only>"}}

Rules:
- `name` must be a slug: lowercase letters, digits and single hyphens. It becomes the folder name.
- `capabilities` must be drawn ONLY from this closed list: {", ".join(sorted(ALL_CAPABILITIES))}.
  Declare the fewest that make the task possible. A tool name (such as "uia.click") is not a
  capability and is refused.
- Any `fs.*` capability requires at least one `allowed_paths` entry. Use a folder the task actually
  wrote to. Prefer no `fs.*` capability when the task only read.
- `entry` must be `scripts/<file>.py`, and `script` must be that file's complete contents. Omit both
  for a skill that only needs instructions.
- A script imports `allice_skill` and calls `allice_skill.call("<tool>", **arguments)`. Nothing
  else: no subprocess, no os.system, no sockets, no ctypes, no file writes outside the capability
  channel, no eval/exec, no credentials or tokens of any kind.
- The dry run answers every capability call with {{"dry_run": true}}, so read results defensively
  and do not assume real data.
- Write the SKILL.md body as instructions a future run can follow, in the language of the task.
"""


def _prompt(transcript: Sequence[StepRecord], task_summary: str) -> str:
    """The one user prompt: what the task was, and the steps it took.

    Bounded field by field, because every field is either model output or redacted tool text and the
    prompt must not grow with the task. The transcript a task can produce is already capped at 40
    steps; this is the second bound, on what one step may cost.
    """
    lines = [
        "A task just finished successfully in Allice (a Windows desktop assistant).",
        "",
        "What the task was:",
        _clip(task_summary, MAX_TASK_SUMMARY_CHARS) or "(the task summary was empty)",
        "",
        "The steps it took, in order (tool · target · status):",
    ]
    for record in transcript:
        tool = _clip(record.tool, MAX_STEP_FIELD_CHARS)
        target = _clip(record.target, MAX_STEP_FIELD_CHARS)
        line = f"{record.index}. {tool} · {target} · {record.status}"
        if record.detail:
            line += f" — {_clip(record.detail, MAX_STEP_FIELD_CHARS)}"
        lines.append(redact_text(line))
    lines.extend(["", "Return the JSON object for the skill that would repeat this task."])
    return "\n".join(lines)


# --------------------------------------------------------------------------- rendering


def _render_skill(draft: DraftSkill, entry: str | None) -> str:
    """The ``SKILL.md`` a draft becomes: YAML front matter from ``safe_dump``, then a short body.

    ``safe_dump`` rather than string formatting: a description containing ``:``, a quote or a
    newline is exactly what a hand-built front matter gets wrong, and the loader parses what this
    writes. ``trust: draft`` is stated rather than implied — the file says what it is, and the
    ladder seeds from it once a person accepts.

    The body is deliberately short and carries no part of the task: it names the skill, repeats the
    description (which is what a run reads first) and states that the file is a proposal. Anything
    more would be model-written prose about a task nobody may accept.
    """
    description = " ".join(draft.description.split())
    front_matter: dict[str, object] = {
        "name": draft.name.strip(),
        "description": description,
        "version": "1.0.0",
        "trust": "draft",
        "capabilities": [str(capability).strip() for capability in draft.capabilities],
    }
    if draft.allowed_paths:
        front_matter["allowed_paths"] = [str(path) for path in draft.allowed_paths]
    if entry is not None:
        front_matter["entry"] = entry
    header = yaml.safe_dump(
        front_matter, sort_keys=False, allow_unicode=True, default_flow_style=False
    )
    body = (
        f"# {draft.name.strip()}\n\n"
        f"{description}\n\n"
        "Allice generated this proposal from a finished task. Nothing here runs until a person\n"
        "reviews it and accepts it, and an accepted skill starts at `draft` trust.\n"
    )
    return f"---\n{header}---\n\n{body}"


def _write_script(folder: Path, entry: str, script: str) -> Path:
    """Write the script at ``entry`` (already validated) and return its path."""
    path = folder / entry
    path.parent.mkdir(parents=True, exist_ok=True)
    text = script if script.endswith("\n") else f"{script}\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _relative_entry(draft: DraftSkill) -> str | None:
    """The entry as a safe relative path inside the proposal, or ``None`` if it is not one.

    A bare file name is placed under ``scripts/`` (a model that says ``main.py`` meant the same
    thing); anything absolute, with ``..``, with a drive or outside ``scripts/`` is refused rather
    than repaired — a proposal that would write outside its own folder is not a proposal.
    """
    raw = (draft.entry or "").strip()
    if not raw:
        return None
    token = raw.replace("\\", "/")
    while token.startswith("./"):
        token = token[2:]
    if not token or token.startswith("/") or ":" in token or ".." in Path(token).parts:
        return None
    if "/" not in token:
        token = f"scripts/{token}"
    return token if _ENTRY_PATTERN.fullmatch(token) else None


def _load_staged(staging: Path, name: str) -> Skill | None:
    """Scan the staging folder with the loader; ``None`` (and a log line) when it refuses the draft.

    This is where "validated through the loader's own rules" happens: a slug mismatch, a tool name
    declared as a capability, an ``fs.*`` capability with no root, a declared entry that is not on
    disk, or a body-less file all come back as a :class:`~allice_core.skills.loader.SkillError`.
    """
    skills, errors = scan(staging)
    for error in errors:
        logger.info("no skill proposal: the loader refused the draft: %s", error.detail)
    if errors or not skills:
        if not errors:  # pragma: no cover - ``scan`` found no folder at all, which is a bug here
            logger.warning("no skill proposal: the staged folder %s was not scanned", name)
        return None
    return skills[0]


# --------------------------------------------------------------------------- parsing


def _draft_from(output: str) -> DraftSkill | None:
    """Parse the model's answer into a draft; ``None`` when it is not the JSON object asked for.

    Tolerant about the wrapping (a fenced block, a stray sentence around the object) and strict
    about the content, because the two failures are different: prose around a correct object is a
    formatting slip, while a missing ``name`` is a generation that has to be dropped.
    """
    body = output.strip()
    if not body:
        logger.info("no skill proposal: the utility model answered with nothing")
        return None
    if body.startswith("```"):
        body = re.sub(r"^```[A-Za-z]*\s*", "", body)
        body = re.sub(r"\s*```$", "", body)
    document = _json_object(body)
    if document is None:
        logger.info("no skill proposal: the utility model did not answer with a JSON object")
        return None
    try:
        draft = DraftSkill.model_validate(document)
    except ValidationError as exc:
        logger.info("no skill proposal: the draft is not the shape asked for: %s", exc)
        return None
    if len(draft.script or "") > MAX_SCRIPT_CHARS:
        logger.info(
            "no skill proposal: the generated script is %d characters, above the %d allowed",
            len(draft.script or ""),
            MAX_SCRIPT_CHARS,
        )
        return None
    return draft


def _json_object(body: str) -> dict[str, object] | None:
    """The first JSON object in ``body``, or ``None`` (never raises)."""
    try:
        value = json.loads(body)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", body, re.DOTALL)
        if match is None:
            return None
        try:
            value = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
    return cast(dict[str, object], value) if isinstance(value, dict) else None


# --------------------------------------------------------------------------- reading back


def load_proposal(directory: Path) -> Proposal | None:
    """Read a proposal back from disk; ``None`` when the folder is not one.

    Exists so "the verdicts survive a restart" is provable: this reads only files, so a test can
    build a :class:`Proposal`, drop it, and read the same verdicts with no shared state. Node 4.2
    lists proposals through this.
    """
    folder = Path(directory)
    try:
        document = json.loads((folder / PROPOSAL_FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.debug("the proposal %s could not be read: %s", folder, exc)
        return None
    if not isinstance(document, dict):
        return None
    try:
        findings = tuple(
            LintFinding(
                rule=cast(LintRule, item["rule"]),
                message=str(item["message"]),
                line=int(item["line"]),
                path=str(item.get("path", "")),
            )
            for item in document.get("lint", [])
        )
        verdict = document.get("dryRun", {})
        dry_run = DryRun(
            status=cast(DryRunStatus, verdict.get("status", "skipped")),
            detail=str(verdict.get("detail", "")),
            stderr_tail=str(verdict.get("stderrTail", "")),
            duration_ms=float(verdict.get("durationMs", 0.0)),
        )
        entry = document.get("entry")
        status = document.get("status", "pending")
        decided_at = document.get("decidedAt")
        skill = document.get("skill")
        return Proposal(
            id=str(document["id"]),
            name=str(document["name"]),
            description=str(document["description"]),
            capabilities=tuple(str(item) for item in document.get("capabilities", [])),
            directory=folder,
            skill_file=folder / SKILL_FILE_NAME,
            script=None if not entry else folder / str(entry),
            lint=findings,
            dry_run=dry_run,
            created_at=float(document.get("createdAt", 0.0)),
            task_summary=str(document.get("taskSummary", "")),
            status=cast(
                ProposalStatus,
                status if status in ("pending", "accepted", "dismissed") else "pending",
            ),
            decided_at=float(decided_at) if isinstance(decided_at, int | float) else None,
            skill=str(skill) if isinstance(skill, str) and skill else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        logger.debug("the proposal metadata in %s is not usable: %s", folder, exc)
        return None


# --------------------------------------------------------------------------- what a card shows


def lint_messages(proposal: Proposal) -> tuple[str, ...]:
    """The findings as the card and the event carry them: one line each, rule first.

    ``lint`` is a list of strings on the wire rather than the stored objects because the only thing
    a reviewer does with a finding is read it. The rule name stays in front so three warnings of the
    same family are still distinguishable, and the location (``path:line``) follows the message so a
    long sentence is not broken up by a path.
    """
    messages: list[str] = []
    for finding in proposal.lint:
        where = ""
        if finding.path:
            where = f"{finding.path}:{finding.line}" if finding.line else finding.path
        line = f"{finding.rule}: {finding.message}"
        messages.append(f"{line} ({where})" if where else line)
    return tuple(messages)


def proposal_diff(proposal: Proposal, *, max_chars: int = MAX_DIFF_CHARS) -> str:
    """A unified diff of the proposal's files against nothing, capped and self-describing.

    Every file is new, so the diff is ``/dev/null`` → ``b/<skill name>/<relative path>``: git's own
    spelling, which is what a reviewer already reads in a pull request, and it names the folder the
    change would create. Files are ordered ``SKILL.md`` first, then the script, then anything else
    alphabetically, because the front matter is read first.

    Bounded on purpose (:data:`MAX_DIFF_CHARS`): the string is stored in a response, published on
    the bus and inserted into the DOM, and a truncated diff says so in its own last line rather than
    ending mid-hunk with no explanation.
    """
    chunks: list[str] = []
    for path, relative in _proposal_files(proposal):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:  # a file that vanished between listing and reading
            logger.debug("the proposal file %s could not be read for its diff: %s", path, exc)
            continue
        chunks.extend(
            difflib.unified_diff(
                [],
                text.splitlines(keepends=True),
                # git's own spelling of "this file did not exist": a Windows ``nul`` here would
                # read as a file that happens to be named nul, not as the empty side of the diff.
                fromfile="/dev/null",
                tofile=f"b/{proposal.name}/{relative}",
            )
        )
    diff = "".join(chunks)
    if len(diff) <= max_chars:
        return diff
    note = f"\n… the diff was truncated at {max_chars} characters.\n"
    return diff[: max(0, max_chars - len(note))].rstrip() + note


async def publish_proposal(bus: EventBus, proposal: Proposal) -> None:
    """Announce a written proposal as ``skill.proposal`` — the one new event of this sub-plan.

    Published **after** the folder exists and is readable, so a card that reacts by reading the
    proposal can never arrive first. The payload is exactly the six fields
    :class:`~allice_core.ipc.events.SkillProposal` declares: the verdicts (lint, diff) travel with
    it because the card has to be readable without a second request, while the dry-run *result* is
    read from ``GET /skills/proposals`` (it is a longer sentence than an event should carry).

    Nothing here may raise into the proposer: the proposal is already on disk, and a bus failure is
    a missing card, not a missing skill. ``CancelledError`` is a shutdown and is re-raised.
    """
    try:
        payload = SkillProposal(
            proposalId=proposal.id,
            name=proposal.name,
            description=proposal.description,
            capabilities=list(proposal.capabilities),
            diff=proposal_diff(proposal),
            lint=list(lint_messages(proposal)),
        )
    except Exception as exc:  # a diff over an unreadable tree must not cost the proposal
        logger.warning(
            "the skill proposal %s could not be described: %s", proposal.id, _reason(exc)
        )
        return
    await bus.publish(SKILL_PROPOSAL, payload)


# --------------------------------------------------------------------------- the review (4.2)


class UnknownProposal(KeyError):
    """No proposal folder with that id (a stale card, a folder deleted by hand).

    Answered as a 409 rather than a 404: the id came from a card this sidecar published, so "that
    proposal is not there any more" is a conflict with the card's own state, not a wrong URL.
    """


class ProposalConflict(RuntimeError):
    """The proposal cannot be decided in the state it is in (already accepted, name taken, …).

    A 409. The message is the body: it names what happened, because the person's next action
    depends on which conflict it is.
    """


class ProposalRejected(ValueError):
    """The proposal could not become a skill (the loader refused it, the copy failed).

    A 422 with the loader's own reason, so "why is there no skill?" is answered by the same code
    that would have loaded it.
    """


class ProposalStoreUnavailable(RuntimeError):
    """The decision could not be recorded (an unwritable proposals folder).

    Not a status code: it is the ``available: false`` branch of the other ``/skills`` routes —
    sometimes the skill *was* written and only the marker failed, so a person needs the sentence,
    not a generic error.
    """


@dataclass(frozen=True, slots=True)
class ReviewOutcome:
    """What one decision produced: the proposal as it now stands, the skill, and the commit.

    ``skill`` is ``None`` for a dismissal (nothing was written) and ``git`` is ``None`` for it and
    for an accept whose repository was already up to date. ``git`` with ``ok=False`` is the honest
    answer when the skill was written but the commit was not — the card says exactly that.
    """

    proposal: Proposal
    skill: SkillEntry | None = None
    git: GitCommit | None = None


class ProposalReviewer:
    """The accept/dismiss path over the proposals root and the live library (node 4.2 b-d).

    Separate from :class:`SkillProposer` on purpose: generation runs by itself after a task and only
    ever writes the proposals root, while this object runs on a person's click and is the **only**
    code in the skills tree that copies a folder into the library, moves a trust row, and commits.
    Keeping them apart is what makes "nothing here sets trust" true of the proposer.

    Args:
        library: The live library. Its root is where an accepted skill is written and its trust
            ladder is the one that decides the level — this class adds no edge of its own.
        proposals_root: Where proposals wait (``paths.proposals_dir()`` by default); injected so a
            test can pin an unrelated folder.
        repo: The library's git repository. Defaults to
            :class:`~allice_core.skills.gitrepo.SkillRepo` over ``library.root``; a test injects one
            whose ``git`` does not exist to prove a failed commit keeps the skill.
        clock: Epoch seconds for ``decidedAt``.
    """

    def __init__(
        self,
        library: SkillLibrary,
        *,
        proposals_root: Path | None = None,
        repo: SkillRepo | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._library = library
        self._root = (
            Path(proposals_root) if proposals_root is not None else paths_module.proposals_dir()
        )
        self._repo = repo if repo is not None else SkillRepo(library.root)
        self._clock = clock

    @property
    def root(self) -> Path:
        """The folder proposals wait in (never the library root)."""
        return self._root

    # ------------------------------------------------------------------ reads

    def list(self) -> tuple[Proposal, ...]:
        """Every readable proposal, newest first.

        Newest first because a card list is read top-down and the interesting proposal is the one
        the last task produced. A folder that is not a proposal (a staging leftover, a hand-made
        directory) is skipped by :func:`load_proposal` rather than reported: the list is a review
        queue, not a filesystem audit.
        """
        try:
            children = sorted(self._root.iterdir())
        except OSError:
            return ()
        proposals = [
            proposal
            for child in children
            if child.is_dir() and PROPOSAL_ID_PATTERN.fullmatch(child.name)
            for proposal in (load_proposal(child),)
            if proposal is not None
        ]
        return tuple(sorted(proposals, key=lambda item: (-item.created_at, item.id)))

    def get(self, proposal_id: str) -> Proposal:
        """One proposal by id.

        Raises:
            UnknownProposal: the id is not a proposal folder, or its metadata is unreadable.
        """
        proposal = (
            load_proposal(self._root / proposal_id)
            if PROPOSAL_ID_PATTERN.fullmatch(proposal_id)
            else None
        )
        if proposal is None:
            raise UnknownProposal(f"the proposal {proposal_id!r} does not exist")
        return proposal

    # ------------------------------------------------------------------ the decision

    def decide(self, proposal_id: str, decision: str) -> ReviewOutcome:
        """Apply one decision; ``accept`` writes the skill, ``dismiss`` writes nothing.

        Raises:
            UnknownProposal: no such proposal (409).
            ProposalConflict: it was already decided, or its name is taken (409).
            ProposalRejected: the loader refused the copied skill (422); the copy is removed.
            ProposalStoreUnavailable: the decision could not be recorded.
        """
        proposal = self.get(proposal_id)
        if proposal.status != "pending":
            raise ProposalConflict(
                f"the proposal {proposal_id} was already {proposal.status};"
                " a proposal is decided once"
            )
        if decision == "dismiss":
            return ReviewOutcome(self._record(proposal_id, "dismissed", None))
        if decision != "accept":
            raise ProposalRejected(f"{decision!r} is not a decision; use 'accept' or 'dismiss'")
        return self._accept(proposal)

    # ------------------------------------------------------------------ accepting

    def _accept(self, proposal: Proposal) -> ReviewOutcome:
        """Copy the proposal into the library, load it, promote it, commit it, then mark it.

        The order is the safety property and each step can be read off the code:

        1. **Copy, never move.** The card keeps showing the diff it was opened with — a diff of a
           folder that no longer exists would be a story — so the accepted bytes are a copy, with
           the proposal's metadata file left behind (``proposal.json`` is the review record, not
           part of a skill).
        2. **The loader decides.** The folder is named after the skill, not after the proposal id,
           so it is scanned *after* the copy; a draft the loader refuses is removed and reported
           as a 422 naming the loader's own reason. Nothing half-loaded stays in the library.
        3. **The ladder promotes it.** A fresh row seeds from the front matter as ``draft`` and is
           moved ``draft → reviewed`` through :meth:`SkillLibrary.set_trust`, which is the ladder's
           only writer. The edge is not bypassed: an accept is a person's review, and `reviewed` is
           the rung that says so.
        4. **Then the commit**, so the diff it records is exactly the skill that was loaded. A git
           failure is reported, not raised: the skill stays, and the card says the history is
           missing.
        5. **Then the marker**, so a second accept — of this process or the next — is a 409.
        """
        target = self._library.root / proposal.name
        if target.exists():
            raise ProposalConflict(
                f"a skill named {proposal.name!r} is already in the library;"
                " accept was refused and nothing was written"
            )
        try:
            _copy_proposal(proposal, target)
        except OSError as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise ProposalRejected(
                f"the proposal {proposal.id} could not be copied into the library: {_reason(exc)}"
            ) from exc

        try:
            self._require_loaded(proposal, target)
            entry = self._promote(proposal.name)
        except ProposalRejected:
            shutil.rmtree(target, ignore_errors=True)
            raise
        except InvalidTrustTransition as exc:
            # A stale row (a skill deleted from disk while its level stayed) can refuse the one
            # edge this class takes. Nothing is kept: a skill at the wrong level is worse than none.
            shutil.rmtree(target, ignore_errors=True)
            raise ProposalConflict(
                f"the skill {proposal.name!r} is already known to the ladder at a level that"
                f" cannot become 'reviewed': {exc}"
            ) from exc
        except (UnknownSkill, SkillLibraryUnavailable) as exc:
            shutil.rmtree(target, ignore_errors=True)
            raise ProposalStoreUnavailable(
                f"the trust row for the accepted skill {proposal.name!r} could not be written:"
                f" {exc}"
            ) from exc

        commit = self._repo.commit(_commit_message(proposal))
        if not commit.ok:
            logger.warning(
                "the skill %s was accepted, but the library could not be committed: %s",
                proposal.name,
                commit.detail,
            )
        return ReviewOutcome(self._record(proposal.id, "accepted", proposal.name), entry, commit)

    def _promote(self, name: str) -> SkillEntry:
        """Put the freshly copied skill on ``reviewed`` through the ladder — or leave it there.

        An accept *is* the review, so the rung is ``reviewed``: nothing here jumps to ``trusted``
        and nothing writes the column directly. A proposal whose front matter declares ``reviewed``
        already seeds the row there (the ladder has no self-edge, by design), and an accept then has
        nothing to move — the row is where the review would put it.
        """
        current = next((entry for entry in self._library.list() if entry.name == name), None)
        if current is None:
            raise ProposalRejected(
                f"the accepted skill {name!r} is not in the library after the copy; nothing was"
                " added"
            )
        if current.trust == "reviewed":
            return current
        return self._library.set_trust(name, "reviewed")

    def _require_loaded(self, proposal: Proposal, target: Path) -> None:
        """Scan the library root and require the copied folder to load cleanly as ``proposal.name``.

        Only *this* folder's errors matter: a different skill with a broken ``SKILL.md`` must not
        block an accept, and the loader's own sentence is what the 422 carries.
        """
        skills, errors = scan(self._library.root)
        failure = next((error for error in errors if error.name == proposal.name), None)
        if failure is not None:
            raise ProposalRejected(
                f"the loader refused the accepted skill {proposal.name!r}: {failure.detail}"
            )
        if not any(skill.name == proposal.name for skill in skills):
            raise ProposalRejected(
                f"the accepted skill {proposal.name!r} did not load from {target}; nothing was"
                " added to the library"
            )

    # ------------------------------------------------------------------ recording

    def _record(
        self, proposal_id: str, status: ProposalStatus, skill: str | None
    ) -> Proposal:
        """Write the decision into ``proposal.json`` atomically and read the proposal back.

        One file, rewritten in place: the answer that makes a second accept a 409 has to survive the
        process, and the same document the card lists from is the one that has to say so. A rewrite
        failure is :class:`ProposalStoreUnavailable` — the caller has already changed the library in
        the accept case, so it is reported as a sentence rather than rolled back.
        """
        folder = self._root / proposal_id
        document_path = folder / PROPOSAL_FILE_NAME
        try:
            document = json.loads(document_path.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise ValueError("the proposal metadata is not an object")
            document["status"] = status
            document["decidedAt"] = self._clock()
            if skill is not None:
                document["skill"] = skill
            temporary = folder / f".{PROPOSAL_FILE_NAME}.tmp"
            temporary.write_text(
                json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            os.replace(str(temporary), str(document_path))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise ProposalStoreUnavailable(
                f"the decision on the proposal {proposal_id} could not be recorded: {_reason(exc)}"
            ) from exc
        decided = load_proposal(folder)
        if decided is None:  # pragma: no cover - the document was just written and read
            raise ProposalStoreUnavailable(
                f"the decision on the proposal {proposal_id} was written but could not be read back"
            )
        return decided


# --------------------------------------------------------------------------- helpers


def _copy_proposal(proposal: Proposal, target: Path) -> None:
    """Copy the proposal's folder to ``target``, leaving the proposal's metadata behind.

    ``proposal.json`` is the review record, not part of the skill: copying it would put a file the
    loader ignores and the matcher never sees into the person's library, and the card's own status
    would then exist twice. Bytecode is skipped for the same reason it is ignored by the repository.
    """
    shutil.copytree(
        proposal.directory,
        target,
        ignore=shutil.ignore_patterns(PROPOSAL_FILE_NAME, "__pycache__", "*.pyc"),
    )


def _proposal_files(proposal: Proposal) -> tuple[tuple[Path, str], ...]:
    """The files a diff should show, as ``(absolute, relative-to-the-skill-folder)`` pairs."""
    pairs: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for candidate in (proposal.skill_file, proposal.script):
        if candidate is not None and candidate.is_file() and candidate not in seen:
            seen.add(candidate)
            pairs.append((candidate, candidate.relative_to(proposal.directory).as_posix()))
    try:
        extras = sorted(path for path in proposal.directory.rglob("*") if path.is_file())
    except OSError:  # pragma: no cover - the folder was readable a moment ago
        extras = []
    for path in extras:
        if path in seen or path.name == PROPOSAL_FILE_NAME or path.name.startswith("."):
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        seen.add(path)
        pairs.append((path, path.relative_to(proposal.directory).as_posix()))
    return tuple(pairs)


def _commit_message(proposal: Proposal) -> str:
    """The commit message, generated from the change and naming the skill it adds.

    A subject git can list (``skills: add <name>``) and a short body with the facts a person would
    want when looking at the history six months later: which proposal it came from, what it may do,
    and what the review saw. Deliberately no task text and no paths — the message is repository
    history, not a log.
    """
    findings = (
        "clean"
        if not proposal.lint
        else f"{len(proposal.lint)} finding(s): "
        + ", ".join(sorted({finding.rule for finding in proposal.lint}))
    )
    return "\n".join(
        (
            f"skills: add {proposal.name}",
            "",
            f"Accepted from the proposal {proposal.id}.",
            f"Capabilities: {', '.join(proposal.capabilities) or 'none'}",
            f"Lint: {findings}",
            f"Dry run: {proposal.dry_run.status}",
        )
    )


def _verdict(result: SandboxResult) -> DryRun:
    """Turn one sandbox result into the four-valued verdict the proposal stores."""
    detail = result.reason
    if not detail and result.status == "ok":
        detail = "the script started and finished with every capability stubbed"
    return DryRun(
        status=result.status,
        detail=_clip(detail, MAX_STEP_FIELD_CHARS),
        stderr_tail=result.stderr_tail,
        duration_ms=result.duration_ms,
    )


async def _unreachable_dispatch(tool: str, args: Mapping[str, object]) -> CapReply:
    """A dispatcher that must never run: the sandbox answers a dry run itself.

    Kept as a failure rather than a silent stub so a regression in
    :meth:`~allice_core.skills.sandbox.Sandbox.run` ("dry_run ignored") shows up as a failed dry run
    instead of a proposal whose script quietly called a real tool.
    """
    raise AssertionError(f"the dry run reached a real dispatcher for {tool!r}")


def _parent_dir(root: Path) -> Path:
    """The folder staging happens in: the proposals root's parent (same volume, never listed)."""
    parent = root.parent
    parent.mkdir(parents=True, exist_ok=True)
    return parent


def _clip(text: str, limit: int) -> str:
    """Bound a string for storage or a prompt, without inventing an ellipsis mid-word."""
    cleaned = " ".join(str(text).split())
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1].rstrip() + "…"


def _reason(exc: BaseException) -> str:
    """A short, redacted description of a failure (never a stack trace, never a credential)."""
    detail = str(exc).strip() or type(exc).__name__
    return redact_text(f"{type(exc).__name__}: {detail}")[:MAX_STEP_FIELD_CHARS]
