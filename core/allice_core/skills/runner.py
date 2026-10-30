"""The skill runner: one run, every capability call gated, audited and announced (node 2.2).

A *run* is the whole of one skill's execution, and this module is the only place that knows all
four things a run has to keep in agreement: the trust ladder, the permission gate, the sandbox and
the audit trail. It is deliberately a thin orchestrator — the sandbox already bounds the child's
clock and kills its tree, :mod:`allice_core.skills.trust` already owns the four-cell silent matrix,
and :class:`~allice_core.control.gate.Gate` already writes a decision row and blocks on the confirm
window. Nothing here re-derives any of those rules.

**The order of one call is the contract** (mirrored from ``control.planner._run_tool``, which is
private and imports PydanticAI, so it is mirrored rather than imported)::

    cancel → ceiling → gate → dispatch → audit → event

The ceiling comes before the gate so a script that loops cannot make a person answer forty
confirmation windows; the gate comes before dispatch so a denied call **never runs**; the audit row
is written after dispatch because only then is the outcome known; the event is last because the
panel is a rendering of what already happened. A denied call writes **no outcome row** — the gate's
own decision row is the record — and it is counted instead, because "refused six times" is a fact
about the run.

**The run-level decision is the ladder's, not ``policy_for``'s.** :func:`permission_for` answers
``refuse``/``confirm``/``silent`` for the level in force: ``quarantined`` ends the run immediately,
``draft`` opens exactly **one** confirmation for the whole run (naming the skill, its capabilities
and its ``allowed_paths``), and ``trusted`` proceeds. Inside a permitted run that confirmation is
still not the last word: each call asks the gate, so an irreversible tool confirms through the
*same* window whatever the level says (SP-6 R-009 — there is no second confirm path here).

**The registry is copied per run.** The process's registry is shared by every task, and a skill
must never see a tool it did not declare: the copy keeps only the specs whose capability set is
covered by the skill's declaration, binds :func:`~allice_core.control.files.fs_tools` to the skill's
own ``allowed_paths``, and hands the resulting names to the sandbox as its allowlist. The sandbox
refuses anything outside that list as a protocol violation, so an undeclared-but-registered tool is
unreachable twice over.

**Events are the existing four.** A run announces itself with ``task.started``, one ``task.step``
per capability call, and exactly one terminal ``task.done``/``task.error`` — the same names, payload
shapes and ``taskId`` discipline the control task panel already renders, so a skill run needs no
new renderer and no new event name. ``taskId`` is ``skill-<name>-<hex8>``: it is a value the chat
panel can key on and a person can grep for in ``audit.jsonl``.

**Bounded, honestly.** The child is already wall-clock bounded (``skill.timeout_s``, or the
sandbox's :data:`~allice_core.skills.sandbox.DEFAULT_TIMEOUT_S`, which outlives the gate's
confirmation window so a person's thinking time is not charged to the skill), so the run adds the
bound the clock cannot give: :data:`MAX_SKILL_CALLS`, because a script that loops inside a couple of
minutes can still click a great deal. Reaching it stops the run with a detail that names the
ceiling. A second concurrent run of the same skill is refused at the door with a plain sentence — a
person double-clicking Run Now is normal, not an error.

**Swallowed refusals are surfaced (f).** A script may catch ``SandboxViolation`` (or a denied
capability reply) and carry on, which leaves a run that ended ``ok`` with nothing on the host side
to say an attempt was refused. The child therefore reports its refusal count in its terminal frame,
the runner records it (one tagged audit row plus the optional ``refusals`` key on ``task.done``), so
"ran clean" and "tried to escape and was refused" are distinguishable — a counter, not a new event.

**What is recorded and what is returned are two different jobs.** A tool's *arguments* are recorded,
so :func:`~allice_core.control.redact.redact_args` masks ``text`` there: typed input can be a
password and must never reach ``audit.jsonl``. A tool's *output* is returned, and the same key means
the opposite thing — ``fs.read``'s ``data["text"]`` is the file, ``uia.get_text``'s is the control's
value. Masking it on the way back handed the child ``"[redacted]"`` where its answer should have
been (measured 2026-10-28), so :func:`_data` bounds the payload, keeps every key and value it can
carry, and **does not** run the argument-masking rule over it. If a tool's output genuinely carries
a secret, that is the tool's business; the runner's business is the size of the frame.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol, cast

from allice_core.config import Settings, SettingsProvider
from allice_core.control.audit import PROVENANCE_VIA_SKILL, AuditLog, AuditRecord
from allice_core.control.files import fs_tools
from allice_core.control.gate import Gate, policy_for
from allice_core.control.redact import redact_text, task_summary
from allice_core.control.registry import Observation, Registry, ToolSpec
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    TASK_DONE,
    TASK_ERROR,
    TASK_STARTED,
    TASK_STEP,
    TaskDone,
    TaskError,
    TaskStarted,
    TaskStep,
    TaskStepStatus,
)
from allice_core.skills.library import SkillLibrary, SkillLibraryUnavailable
from allice_core.skills.loader import Skill, scan
from allice_core.skills.sandbox import CapReply, Dispatcher, Sandbox, SandboxResult
from allice_core.skills.trust import TrustStore, UnknownSkill

__all__ = [
    "MAX_SKILL_CALLS",
    "RUN_TOOL_NAME",
    "RunHandle",
    "SandboxRunner",
    "SkillRunner",
]

logger = logging.getLogger(__name__)

#: How many capability calls one run may serve. The wall clock alone is not a bound on *actions*:
#: inside the sandbox's default clock (120 s, of which up to 90 s may be a confirmation waiting for
#: a person) a tight loop can click forty times a second. The value is chosen to be well above any
#: real skill (the control planner's own task bound is 12 actions, and a skill that needs more than
#: 40 calls is a design smell, not a task), so a legitimate script never meets it.
MAX_SKILL_CALLS: Final = 40

#: The tool name of the synthetic spec the *run-level* confirmation is asked about. It is never
#: registered and never dispatched: the gate reads its name, capabilities and flags, and writes the
#: decision row under this name so the run's approval is visible in ``audit.jsonl``.
RUN_TOOL_NAME: Final = "skill.run"

#: ``task.step.detail`` / ``task.error.detail`` bound. The planner's own value (200) is duplicated
#: rather than imported: importing ``control.planner`` pulls PydanticAI and the control package's
#: DPI setup into every module that only wants to announce a step.
MAX_DETAIL_CHARS: Final = 200

#: Longest single string one capability reply may carry back to the child. Equal to
#: ``control.files.MAX_READ_BYTES`` on purpose: a maximum-size ``fs.read`` arrives whole instead of
#: being clipped twice, and the value is still 1/16 of the sandbox's 1 MiB protocol line.
MAX_DATA_CHARS: Final = 64 * 1024

#: How many characters one reply's ``data`` may carry in total, counted as the payload is copied.
#: A bound on the *frame*, not on any one value: a tool that answers with a thousand-entry list
#: cannot flood the RPC even though every entry is small. Deliberately far below the sandbox's
#: ``MAX_PROTOCOL_LINE_BYTES`` — a line over that limit is a protocol violation, so the ceiling has
#: to hold after JSON has escaped a non-ASCII character into six bytes (128 KiB x 6 < 1 MiB).
MAX_DATA_TOTAL_CHARS: Final = 128 * 1024

#: What a run at ``quarantined`` says when it ends. It names the way back, because a refusal with no
#: route out is a dead end the person cannot act on.
_QUARANTINED_DETAIL: Final = (
    "{name} is quarantined, so it refuses to run. Nothing runs until you re-arm it in Settings > "
    "Skills, and a re-armed skill starts again as a draft."
)


class _StopRun(BaseException):
    """End the run from inside the dispatcher (the call ceiling, or shutdown).

    Deliberately a ``BaseException``: the sandbox answers a dispatcher's *exception* with a failed
    ``cap.result``, which is exactly the reply a script can catch and keep looping on. A stop must
    not be catchable by the script, so it inherits from ``BaseException`` and sails past both the
    sandbox's ``except Exception`` in ``_dispatch`` and its ``except`` clauses in ``run``. The
    sandbox's ``finally`` still runs first, which is what reaps the child's process tree before this
    exception reaches :meth:`SkillRunner._run`.
    """


class SandboxRunner(Protocol):
    """The part of :class:`~allice_core.skills.sandbox.Sandbox` this module uses.

    Structural, so the production sandbox is the only implementation but a test can hand in one that
    never starts a process: the runner's own behaviour (gate order, audit, events, counters) is what
    the tests in ``tests/skills/test_runner.py`` are about.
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
    ) -> SandboxResult: ...


@dataclass(frozen=True, slots=True)
class RunHandle:
    """What ``POST /skills/{name}/run`` answers: whether a run started, and which one.

    ``available`` is about *this request*, not the feature: a sidecar that is shutting down or a
    skill that is already running answers ``False`` with a sentence, and ``task_id`` is then
    ``None``. ``True`` always means a run is in flight under ``task_id``.
    """

    available: bool
    detail: str | None
    task_id: str | None


@dataclass(slots=True)
class _Run:
    """One run in flight: the skill, its id, its registry copy and its counters.

    ``steps`` counts the ``task.step`` rows published (and is what ``task.done.steps`` reports);
    ``calls`` counts the capability requests served (the ceiling); ``denied`` counts the calls the
    gate refused, which is half of the swallowed-refusal evidence.
    """

    skill: Skill
    task_id: str
    registry: Registry
    steps: int = 0
    calls: int = 0
    denied: int = 0
    cancelled: bool = False


class SkillRunner:
    """Runs one installed skill at a time, gated and audited call by call.

    Args:
        library: The skills library — used for its root (rescanned per start, so a skill dropped in
            a second ago can be run without a restart).
        trust_store: The ladder. It answers the run-level permission, receives the counters and
            performs an automatic quarantine. The same store the library writes to.
        gate: The permission gate. Every capability call goes through :meth:`Gate.allow`, and the
            run-level approval through :meth:`Gate.request` — the one confirm window (SP-6 R-009).
        registry: The process's tools. A **copy** is made per run (see the module docstring); this
            object is never mutated.
        audit: Where the outcome rows go. The gate writes its own decision rows to the same file.
        bus: Where the ``task.*`` events are published. The chat task panel subscribes to them.
        settings_provider: Zero-argument provider read per run and per call, so a switch the person
            flips applies to the next call rather than to the next launch.
        sandbox: The sandbox to execute with; defaults to a real
            :class:`~allice_core.skills.sandbox.Sandbox`. A test injects one that answers without
            starting a process.
    """

    def __init__(
        self,
        library: SkillLibrary,
        trust_store: TrustStore,
        gate: Gate,
        registry: Registry,
        audit: AuditLog,
        bus: EventBus,
        settings_provider: SettingsProvider,
        *,
        sandbox: SandboxRunner | None = None,
    ) -> None:
        self._library = library
        self._trust = trust_store
        self._gate = gate
        self._registry = registry
        self._audit = audit
        self._bus = bus
        self._settings = settings_provider
        self._sandbox: SandboxRunner = sandbox if sandbox is not None else Sandbox()
        # skill name → the run in flight. Also the double-click guard.
        self._runs: dict[str, _Run] = {}
        # The same runs as tasks, so shutdown and tests can await them.
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False

    # ------------------------------------------------------------------ state

    @property
    def available(self) -> bool:
        """Whether a run can be started right now (false once the sidecar is shutting down)."""
        return not self._closed

    @property
    def running(self) -> tuple[str, ...]:
        """The names of the skills with a run in flight, sorted (the tests read this)."""
        return tuple(sorted(self._runs))

    @property
    def task_ids(self) -> tuple[str, ...]:
        """The ids of the runs in flight, in start order (what shutdown waits for)."""
        return tuple(run.task_id for run in self._runs.values())

    # ------------------------------------------------------------------ starting

    async def start(self, name: str) -> RunHandle:
        """Start one run of ``name`` and answer immediately with its id.

        The run itself is a background task: its first step may be a confirmation that waits up to
        90 s for a person, and ``POST /skills/{name}/run`` must not hold an HTTP request open for
        that. Everything the route reports is therefore "a run started", not "the run finished" —
        progress and the outcome travel as ``task.*`` events.

        Raises:
            UnknownSkill: no folder with that name exists under the library root.
            SkillLibraryUnavailable: the trust table could not be read, so no level is in force.
        """
        if self._closed:
            return RunHandle(
                available=False, detail="the sidecar is shutting down", task_id=None
            )
        skill = await asyncio.to_thread(self._find, name)
        current = self._runs.get(name)
        if current is not None:
            return RunHandle(
                available=False,
                detail=(
                    f"{name} is already running ({current.task_id}); wait for that run to finish "
                    "rather than starting a second one."
                ),
                task_id=None,
            )
        run = _Run(skill=skill, task_id=_task_id(name), registry=self._bind(skill))
        self._runs[name] = run
        task = asyncio.create_task(self._run(run), name=run.task_id)
        self._tasks.add(task)
        task.add_done_callback(self._finished)
        return RunHandle(available=True, detail=None, task_id=run.task_id)

    async def aclose(self) -> None:
        """Stop accepting runs and cancel the ones in flight (the lifespan's shutdown path).

        A cancelled run still records its failure: shutdown must not leave a run that looks like it
        succeeded, and the sandbox's own ``finally`` reaps the child's tree when the task unwinds.
        """
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def wait(self) -> None:
        """Await every run currently in flight (tests use this; the app does not need to)."""
        tasks = tuple(self._tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ the run

    async def _run(self, run: _Run) -> None:
        """One run, from the trust ladder to the single terminal event."""
        ok = False
        try:
            ok = await self._perform(run)
        except asyncio.CancelledError:
            run.cancelled = True
            raise
        except Exception:  # a runner bug must end this run, not the sidecar
            logger.exception("the skill run %s crashed", run.task_id)
            await self._end_with_error(
                run, f"the run of {run.skill.name} failed unexpectedly; see the sidecar log"
            )
        finally:
            self._runs.pop(run.skill.name, None)
            try:
                self._trust.record_run(run.skill.name, ok=ok)
            except (UnknownSkill, sqlite3.Error) as exc:
                logger.warning("the run of %s could not be counted: %s", run.skill.name, exc)

    async def _perform(self, run: _Run) -> bool:
        """The body of one run; returns whether it succeeded.

        ``task.started`` is published **before** the run-level confirmation on purpose: the confirm
        window is raised by a ``permission.request`` for a ``taskId``, and the panel only draws a
        waiting row for a task it has already seen start.
        """
        skill = run.skill
        settings = self._settings()
        permission = await asyncio.to_thread(self._trust.run_permission, skill.name, settings)
        await self._bus.publish(
            TASK_STARTED, TaskStarted(taskId=run.task_id, text=_started_text(skill))
        )

        if permission == "refuse":
            await self._end_with_error(run, _QUARANTINED_DETAIL.format(name=skill.name))
            return False
        if permission == "confirm":
            # One request for the whole run, through the gate's own confirm window. The summary is
            # what the person reads, so it names the skill, what it may do and which folders it may
            # touch — the three facts a trust decision actually needs.
            approved = await self._gate.request(
                _run_spec(skill),
                task_id=run.task_id,
                summary=_run_summary(skill),
                step=0,
            )
            if not approved:
                await self._end_with_error(
                    run,
                    f"the run of {skill.name} was not approved in the confirmation window, so "
                    "nothing was started",
                )
                return False

        async def dispatch(tool: str, args: Mapping[str, object]) -> CapReply:
            return await self._serve(run, tool, args)

        try:
            result = await self._sandbox.run(
                skill,
                allowed_tools=tuple(run.registry.names()),
                dispatch=dispatch,
                allowed_paths=skill.allowed_paths,
            )
        except _StopRun as stop:
            await self._end_with_error(run, str(stop))
            return False

        if result.refusals:
            self._record_refusals(run, result)
        if result.quarantine_recommended:
            # Before the terminal event, so "the skill was quarantined" cannot arrive after the run
            # looks finished — and so a person reading the panel sees why it will not run again.
            self._quarantine(skill)
            await self._end_with_error(
                run,
                f"{skill.name} was quarantined: {result.reason or 'a policy violation'}. It will "
                "refuse to run until you re-arm it in Settings > Skills.",
            )
            return False
        if result.status == "ok":
            await self._end_with_done(run, result)
            return True
        await self._end_with_error(
            run, result.reason or f"the run of {skill.name} failed without a reason"
        )
        return False

    # ------------------------------------------------------------------ one capability call

    async def _serve(self, run: _Run, tool: str, args: Mapping[str, object]) -> CapReply:
        """Cancel → ceiling → gate → dispatch → audit → event, for one request from the child.

        Returns the reply the sandbox hands back to the script. A gate refusal is
        ``{"denied": true, "reason": …}`` — the child raises ``SkillCallDenied`` — and writes **no**
        outcome row: the gate's decision row is the record of a call that never happened.
        """
        if self._closed:
            raise _StopRun("the sidecar is shutting down")
        if run.cancelled:
            return CapReply(ok=False, denied=True, reason="the run was cancelled")
        if run.calls >= MAX_SKILL_CALLS:
            raise _StopRun(
                f"{run.skill.name} made more than {MAX_SKILL_CALLS} capability calls "
                f"(MAX_SKILL_CALLS = {MAX_SKILL_CALLS}), so the run was stopped"
            )

        spec = run.registry.get(tool)
        if spec is None:
            # Unreachable through the sandbox (it refuses an undeclared name first); keeping the
            # answer here means the registry binding and the sandbox allowlist are checked twice.
            return CapReply(ok=False, denied=True, reason=f"{tool} is not bound for this run")
        run.calls += 1
        run.steps += 1
        step = run.steps

        settings = self._settings()
        summary = task_summary(spec.name, args)
        allowed = await self._gate.allow(
            spec, task_id=run.task_id, summary=summary, args=args, step=step
        )
        if not allowed:
            run.denied += 1
            reason = _refusal(spec, settings)
            await self._announce(
                run, spec, step=step, status="denied", detail=reason, args=args
            )
            return CapReply(ok=False, denied=True, reason=reason)

        started = time.perf_counter()
        observation = await run.registry.dispatch(spec, dict(args))
        duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
        self._audit.append(
            AuditRecord(
                task_id=run.task_id,
                tool=spec.name,
                # A tool may refuse the call after the gate allowed it (the shell allowlist does);
                # recording that as "allow" would claim an approval that never happened.
                decision="denied" if observation.status == "denied" else "allow",
                step=step,
                capabilities=tuple(sorted(spec.capabilities)),
                args=args,
                outcome=observation.status,
                detail=observation.detail or observation.summary,
                duration_ms=duration_ms,
                # D3: the two fields no other writer sets, which is what makes a skill's rows
                # findable without guessing from the task id.
                via=PROVENANCE_VIA_SKILL,
                skill=run.skill.name,
            )
        )
        await self._announce(
            run,
            spec,
            step=step,
            status=observation.status,
            detail=observation.detail,
            args=args,
        )
        status = observation.status
        return CapReply(
            ok=status == "ok",
            data=_data(observation),
            reason="" if status == "ok" else (observation.detail or observation.summary),
        )

    # ------------------------------------------------------------------ events

    async def _announce(
        self,
        run: _Run,
        spec: ToolSpec,
        *,
        step: int,
        status: TaskStepStatus,
        detail: str = "",
        args: Mapping[str, object] | None = None,
    ) -> None:
        """Publish one panel row: ``index · tool · target · status`` (never the raw arguments)."""
        payload = TaskStep(
            taskId=run.task_id,
            index=step,
            tool=spec.name,
            target=_target(spec, args or {}),
            status=status,
        )
        if detail:
            payload["detail"] = redact_text(detail)[:MAX_DETAIL_CHARS]
        await self._bus.publish(TASK_STEP, payload)

    async def _end_with_done(self, run: _Run, result: SandboxResult) -> None:
        """The one successful terminal event, carrying the refusal counter when it is not zero."""
        payload = TaskDone(taskId=run.task_id, ok=True, steps=run.steps)
        refusals = run.denied + result.refusals
        if refusals:
            payload["refusals"] = refusals
        await self._bus.publish(TASK_DONE, payload)

    async def _end_with_error(self, run: _Run, detail: str) -> None:
        """The one failing terminal event; ``detail`` is panel-safe and bounded."""
        await self._bus.publish(
            TASK_ERROR,
            TaskError(taskId=run.task_id, detail=redact_text(detail)[:MAX_DETAIL_CHARS]),
        )

    # ------------------------------------------------------------------ evidence

    def _record_refusals(self, run: _Run, result: SandboxResult) -> None:
        """Write the one row that makes a swallowed refusal visible in ``audit.jsonl``.

        A refusal the child raised (and the script caught) has no other trace: the call never
        reached the gate, so there is no decision row, and the script finished cleanly. The row
        names both halves — the sandbox's own refusals and the calls the gate refused — because
        "the run carried on past three refusals" is the fact, and the split is the explanation.
        """
        self._audit.append(
            AuditRecord(
                task_id=run.task_id,
                tool=RUN_TOOL_NAME,
                decision="denied",
                step=run.steps,
                capabilities=tuple(sorted(run.skill.capabilities)),
                args={},
                outcome="denied",
                detail=(
                    f"{run.skill.name} carried on after {result.refusals} attempt(s) the sandbox "
                    f"refused, plus {run.denied} capability call(s) the permission gate refused"
                ),
                via=PROVENANCE_VIA_SKILL,
                skill=run.skill.name,
            )
        )

    def _quarantine(self, skill: Skill) -> None:
        """Force the terminal level; a failure is logged, never allowed to hide the run's end."""
        try:
            self._trust.quarantine(skill.name, path=skill.path)
        except (UnknownSkill, sqlite3.Error) as exc:
            logger.warning("the skill %s could not be quarantined: %s", skill.name, exc)

    # ------------------------------------------------------------------ internals

    def _find(self, name: str) -> Skill:
        """The scanned skill called ``name``, after re-seeding the ladder.

        The scan happens per start (not per process) for the same reason the Skills tab rescans: a
        folder the user just dropped in has to be runnable, and one they just deleted must not be.
        Seeding first is what gives a brand-new skill its ``procedural_skills`` row, so the ladder
        answers for it instead of treating it as unknown.

        Raises:
            UnknownSkill: no folder with that name.
            SkillLibraryUnavailable: the trust table could not be read or written.
        """
        skills, errors = scan(self._library.root)
        for error in errors:
            logger.warning("the skill folder %s could not be loaded: %s", error.path, error.detail)
        try:
            self._trust.seed(skills)
        except sqlite3.Error as exc:
            raise SkillLibraryUnavailable(
                f"the skills trust table in the memory database could not be read: {exc}"
            ) from exc
        for skill in skills:
            if skill.name == name:
                return skill
        raise UnknownSkill(name)

    def _bind(self, skill: Skill) -> Registry:
        """A copy of the tool set containing only what this skill declared.

        Two rules, both load-bearing:

        * a spec whose capability set is **not** covered by the skill's declaration is dropped, so
          the allowlist the sandbox receives cannot contain a tool the skill never asked for;
        * ``fs.*`` is bound to the skill's own ``allowed_paths`` (the process's registry has no such
          tools, because they need a root), which is what makes ``fs.write`` mean "inside the
          folders this skill declared" rather than "anywhere".

        Raises:
            ValueError: the binding would register a duplicate name (a caller-supplied registry that
                already carries an ``fs.*`` tool) — a programming error, raised here rather than
                silently shadowing one of the two.
        """
        registry = Registry()
        for spec in self._registry.specs():
            if spec.capabilities <= skill.capabilities and spec.name not in registry:
                registry.register(spec)
        if skill.allowed_paths:
            for spec in fs_tools(*skill.allowed_paths):
                if spec.capabilities <= skill.capabilities and spec.name not in registry:
                    registry.register(spec)
        return registry

    def _finished(self, task: asyncio.Task[None]) -> None:
        """Forget a finished run's task and report a crash that escaped :meth:`_run`."""
        self._tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:  # pragma: no cover - _run turns its own failures into task.error
            logger.error("the skill run task failed: %s", error)


# ---------------------------------------------------------------------- helpers


def _task_id(name: str) -> str:
    """``skill-<name>-<hex8>``: the id the panel keys on and a reader greps for."""
    return f"skill-{name}-{uuid.uuid4().hex[:8]}"


def _run_spec(skill: Skill) -> ToolSpec:
    """The synthetic spec the run-level confirmation is asked about.

    It is never registered and never dispatched — the gate reads its name (the audit row), its
    capabilities (what the person is approving) and its flags (a run is neither irreversible nor
    destructive; the per-call gate decides that). An instructions-only skill declares no
    capabilities, and an empty set is exactly true here, so it is passed through rather than
    invented.
    """

    def never_called() -> None:  # pragma: no cover - the gate never invokes a callable
        return None

    return ToolSpec(
        name=RUN_TOOL_NAME,
        description=f"Run the installed skill {skill.name}.",
        capabilities=skill.capabilities,
        callable=never_called,
    )


def _started_text(skill: Skill) -> str:
    """The panel's first row: the skill's name and what it is for."""
    return f"{skill.name} — {skill.description}"[:MAX_DETAIL_CHARS]


def _run_summary(skill: Skill) -> str:
    """What the run-level confirmation asks: the skill, what it may do, which folders it may touch.

    Absolute folders are included on purpose (unlike a step's summary, which strips them): the trust
    decision this request is asking for is *about* where the skill may write, and a path-free
    summary would ask the person to approve a folder they cannot see.
    """
    capabilities = ", ".join(sorted(skill.capabilities)) or "none declared"
    folders = ", ".join(str(path) for path in skill.allowed_paths) or "none"
    return (
        f"Run the skill {skill.name} — {skill.description} "
        f"(capabilities: {capabilities}; allowed folders: {folders})"
    )


def _refusal(spec: ToolSpec, settings: Settings) -> str:
    """Why the gate said no, in terms the script (and its author) can act on.

    Mirrors the planner's sentence: a switched-off capability is a standing decision, while a
    refused confirmation is an answer about *this* call. The precise decision
    (``denied``/``timeout``/``cancelled``) is in the gate's audit row either way.
    """
    if policy_for(spec, settings) == "deny":
        return "this capability is switched off in Settings"
    return "the user did not approve this action"


def _target(spec: ToolSpec, args: Mapping[str, object]) -> str:
    """The panel-safe target of a call: ``task_summary`` without the leading tool name."""
    summary = task_summary(spec.name, args)
    prefix = f"{spec.name} "
    target = summary[len(prefix) :] if summary.startswith(prefix) else summary
    return target or "(no arguments)"


def _data(observation: Observation) -> Mapping[str, object]:
    """The observation's data, bounded for the wire and **not** credential-masked.

    Output, not arguments: an ``fs.read`` returns a file's text under ``text`` and a
    ``uia.get_text`` returns a control's value under the same key, so the argument-masking rule
    belongs nowhere near this mapping (see the module docstring). What the runner still owes the
    frame is a size — the sandbox rejects a line over 1 MiB as a violation — so the copy is bounded
    by :data:`MAX_DATA_CHARS` per string and :data:`MAX_DATA_TOTAL_CHARS` overall.

    A payload larger than the total budget keeps its first entries in declaration order and drops
    the rest: a partial answer that names its keys is more useful to a script than a fake value in
    place of a missing one.
    """
    bounded = _bounded(dict(observation.data), _Budget(MAX_DATA_TOTAL_CHARS))
    return cast(Mapping[str, object], bounded) if isinstance(bounded, dict) else {}


class _Budget:
    """The characters one reply still has room for, spent while the payload is copied."""

    __slots__ = ("remaining",)

    def __init__(self, remaining: int) -> None:
        self.remaining = remaining

    @property
    def spent(self) -> bool:
        """Whether no further entry fits (the caller stops adding them)."""
        return self.remaining <= 0

    def take(self, length: int) -> int:
        """Reserve up to ``length`` characters and answer how many were granted."""
        granted = max(min(length, self.remaining), 0)
        self.remaining -= granted
        return granted

    def text(self, value: str) -> str:
        """``value`` as the reply may carry it: capped by both the string and the total budget."""
        return value[: self.take(min(len(value), MAX_DATA_CHARS))]


def _bounded(value: object, budget: _Budget) -> object:
    """A JSON-safe copy of ``value`` with every string and container bounded, and nothing masked.

    Containers are walked rather than stringified so a nested ``{"resolved": {...}}`` keeps its
    shape for the script. Anything that is not a scalar, mapping or sequence becomes its ``str()``,
    bounded, which is what keeps a tool that returns an arbitrary object serialisable.
    """
    if isinstance(value, str):
        return budget.text(value)
    if isinstance(value, bytes | bytearray):
        return f"<{len(value)} bytes>"
    if isinstance(value, Mapping):
        bounded: dict[str, object] = {}
        for key, item in value.items():
            name = str(key)
            if budget.spent:
                break
            budget.take(min(len(name), MAX_DATA_CHARS))
            bounded[name] = _bounded(item, budget)
        return bounded
    if isinstance(value, Sequence):
        items: list[object] = []
        for item in value:
            if budget.spent:
                break
            items.append(_bounded(item, budget))
        return items
    if value is None or isinstance(value, bool | int | float):
        budget.take(len(str(value)))
        return value
    return budget.text(str(value))
