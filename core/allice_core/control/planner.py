"""The observed planner-executor: one agent, the registry's tools, a step budget and a cancel.

Two things this module is **not**. It is not the chat agent: :mod:`allice_core.agent` streams a
text-only reply through a tools-less ``Agent`` on the ``chat`` slot, and that wire contract is
pinned by tests, so a task gets its own agent here (node 3.6 h). And it is not a second permission
system: every tool call asks :meth:`allice_core.control.gate.Gate.allow` before it runs, and a
refusal comes back to the model as ``{"denied": true, "reason": …}`` — data it can re-plan around,
never an exception that ends the task.

The loop is PydanticAI's own: one ``Agent[ControlDeps, TaskOutcome]`` with one dynamically
registered tool per :class:`~allice_core.control.registry.ToolSpec`, an ``output_type`` the model
must fill to finish, and ``retries=2`` so a malformed answer is corrected before the task fails.

**Dynamic registration is not a detail.** ``functools.wraps`` alone is *not enough* on 2.61:
``get_type_hints`` then reads the wrapped function's annotations, cannot find the injected
``RunContext`` parameter, and registration fails with "First parameter of tools that take context
must be annotated with RunContext[...]" (measured on this tree). :func:`_instrument` therefore sets
``__signature__`` (the original's parameters, ``ctx`` first) and ``__annotations__`` (the original's
types plus ``ctx`` and ``str``) explicitly. The result is the schema 3.6(a) asks for —
``{"properties": {"window", "control"}, "required": ["window", "control"]}`` — with ``ctx``
excluded, and the model never sees a ``*args, **kwargs`` blob.

**Order is the contract, once per call** (3.6 b): cancel check → step budget → gate → dispatch →
charge → audit → ``task.step`` → the model. The cancel check comes first because a cancelled task
must not touch the machine; the budget second because a runaway loop must stop before it does
anything else; the gate third because that is the only thing allowed to refuse a call. The
*decision* row is written by the gate before the action runs — that is what makes a decision
accountable — and the *outcome* row is written here after dispatch, with the status and the
duration. The charge sits between dispatch and the row because only a call that actually ran spends
an action (GR-023).

**The budget bounds *actions that ran*, not calls (GR-020, refined for the shell by GR-021, for
refusals by GR-023, and for failures by GR-031).** A read-only discovery call — ``uia.read`` (a
window list, a tree) and ``screen.capture`` — costs nothing, because looking is what makes an
action correct: the measured Notepad save needed thirteen calls, four of them reads, and the
twelfth-call ceiling fired before ``enter``. The same is true of an *allowlisted* ``shell.run``:
``Get-Item``, ``Test-Path`` and their family only look, so GR-021 makes them free exactly like a
tree read. What the budget counts is
:data:`BUDGETED_CAPABILITIES` (``uia.act``, ``input.send``, ``shell.run``, ``proc.run``, ``fs.*``)
minus an allowlisted read-only ``shell.run`` — and, since GR-023, **minus every refused call**: a
refusal never executed, so charging it made the plan pay twice for one decision (measured, the final
Explorer run: four of twelve charges were refusals that sent no input and changed no file). Both
kinds of refusal are covered, because both are "nothing ran": the **gate's** (a denied policy or an
unanswered confirmation, decided before dispatch) and the **tool's own** (``shell.run`` answers
``status="denied"`` for a command outside the read-only allowlist, before anything is spawned).
GR-020's "every denial costs a step" clause is therefore reversed. ``uia.act``, ``input.send``,
``proc.run`` and ``fs.*`` stay charged whenever they actually execute, and so does
``shell.run_irreversible`` when it runs (an irreversible spec is never free of the capability rule
— but a refusal or a failure still frees it afterwards, because nothing ran).

**A *failed* call is free too, and bounded by its own ceiling (GR-031).** The fourth live pass
measured what was left: 2 of 12 charges in scenario (b) and 1 of 12 in (g) were ``uia.click`` calls
that answered ``status="error"`` — locator misses against invented ``ListItem`` names, and the
zero-area ``Desktop`` item — so nothing was clicked and nothing should have been charged. A
``status="error"`` observation therefore spends no action, exactly like ``denied``: it is still
audited (``decision="allow"``, ``outcome="error"``) and still announced as a ``task.step`` row, it
simply does not cost the plan an action it never took. The loop bound that the old charge provided
is preserved the way GR-023 preserved the refusal's: :data:`MAX_TASK_ERRORS`, counted per task, ends
the task on the sixth failure with its own ``budget`` row and a ``task.error`` naming the tool. Only
``error`` is free — ``timeout``, ``aborted`` and ``unavailable`` stay charged, because a call that
timed out may well have acted (see :func:`_spent`).

**A refusal is free, but not unbounded (GR-023).** The loop bound the denial charge used to provide
moves to :data:`MAX_TASK_REFUSALS`, counted per task: after that many refusals the task ends with
:class:`RefusalBudgetExceeded` and its own ``budget`` row, so a model cannot spin on refusals, and
it cannot spend actions it does not have. Every individual refusal still audits
``decision="denied"``. So a task may look as often as it needs, may act only
:data:`MAX_TASK_STEPS` times, may be refused at most :data:`MAX_TASK_REFUSALS` times, and may fail
at most :data:`MAX_TASK_ERRORS` times. :func:`_charged` decides *whether a call would spend an
action if it ran*; :func:`_spent` is the post-call half and reads the observation's status, so
neither a refusal nor a failure can spend one.

**Four hard stops, plus the two the observation policy decides.** :class:`StepBudgetExceeded` (the
action after :data:`MAX_TASK_STEPS`), :class:`RefusalBudgetExceeded` (the refusal after
:data:`MAX_TASK_REFUSALS`), :class:`ErrorBudgetExceeded` (the failure after
:data:`MAX_TASK_ERRORS`), cancellation, and — from node 4.2 — the two endings that mean
"the machine cannot be observed any more": :class:`GroundingBudgetExceeded` (the 7th grounding call
of one task) and :class:`UiaUnusableError` (an unusable accessibility tree with no grounded targets
to fall back on). Both are raised from
:meth:`~allice_core.control.service.ControlService.observe`, caught here and published as
``task.error``, because a task that cannot see has to stop rather than guess a coordinate.
Everything else — a refusal (free, but counted), a UIA timeout, a tool that raises, a window that
does not exist — is an ``Observation`` or a denial the model reads.

**``input.click_target`` is not a declared tool.** It exists only for a task started with
``permissions.grounding`` on, because it clicks *that task's* grounded targets:
:func:`click_target_spec` binds the id→box map into the callable and the service registers the spec
on a per-task copy of the registry, so "the model cannot call a tool that does not exist" is true by
construction (4.2 a). It is a normal ``input.send`` tool once it exists: it asks the gate like every
other call.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from allice_core.config import SettingsProvider
from allice_core.control import apps, shell, uia
from allice_core.control import input as input_layer
from allice_core.control.audit import AuditLog, AuditRecord
from allice_core.control.capabilities import Capability
from allice_core.control.gate import Gate, policy_for
from allice_core.control.redact import redact_args, redact_text, task_summary
from allice_core.control.registry import (
    DEFAULT_OBSERVATION_CHARS,
    Observation,
    Registry,
    ToolSpec,
    control_tool,
    spec_of,
)
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    TASK_DONE,
    TASK_ERROR,
    TASK_STEP,
    TaskDone,
    TaskError,
    TaskStep,
    TaskStepStatus,
)
from allice_core.llm.opencode import RoutedModel

__all__ = [
    "BUDGETED_CAPABILITIES",
    "CLICK_TARGET_TOOL_NAME",
    "GROUNDED_TARGETS_NOTE",
    "MAX_OBSERVATION_CHARS",
    "MAX_TASK_ERRORS",
    "MAX_TASK_REFUSALS",
    "MAX_TASK_STEPS",
    "MAX_TRANSCRIPT_STEPS",
    "PLANNER_PROMPT",
    "WINDOW_LIST_CHARS",
    "ControlDeps",
    "ErrorBudgetExceeded",
    "GroundingBudgetExceeded",
    "ObservationPolicy",
    "RefusalBudgetExceeded",
    "StepBudgetExceeded",
    "StepCounter",
    "StepRecord",
    "TaskCancelled",
    "TaskOutcome",
    "UiaUnusableError",
    "append_step",
    "build_agent",
    "click_target_spec",
    "default_registry",
    "describe_failure",
    "run_task",
]

logger = logging.getLogger(__name__)

#: How many **actions** one task may take (node 3.6 c, Implementation Notes; GR-020). A constant
#: rather than a settings field: naming a planner model and a budget would mean a whole ``control``
#: section, a migration and a tab for two knobs (R-012, ESC-4 — closed). The action after this
#: raises; a read never does (GR-020), and neither does a refusal (GR-023) or a failure (GR-031,
#: see the module doc).
#:
#: **Unchanged at 12 under GR-023, and unchanged again under GR-031** — the ceiling rule belongs to
#: the measurement, not to this change. The arithmetic on the record: with refusals *and* failed
#: calls free, scenario (b) charges 10 and its rename's ``enter`` is the 11th of 12 (fits); scenario
#: (g) charges 11, which leaves ``app.launch("calculadora")`` as the 13th action and therefore does
#: **not** fit at 12 (GR-024 measured both). Raising it is the tester's call, only if the fifth
#: live pass still exceeds the ceiling, to the smallest fit with one action of headroom, capped at
#: 20 (GR-023's rule, unspent by GR-024).
MAX_TASK_STEPS: Final = 12

#: How many **refusals** one task may collect before it is stopped (GR-023). Refusals are free of
#: :data:`MAX_TASK_STEPS` now, so the loop bound they used to provide has to live somewhere, and
#: this is it: a model that keeps asking for something the gate or a tool will not do is ended
#: rather than allowed to spin. Six is deliberately generous next to the two or three a legitimate
#: plan spends (the measured runs: four in the Explorer plan, three in the three-app one) and small
#: enough that a spin cannot become a request storm. Counted per task and never reset — the *task*
#: is the unit that has a budget, not the call.
MAX_TASK_REFUSALS: Final = 6

#: How many **failed** calls one task may collect before it is stopped (GR-031). A call whose tool
#: answered ``status="error"`` is free of :data:`MAX_TASK_STEPS` — nothing ran, so nothing may be
#: charged (the fourth live pass measured 2 of 12 charges in (b) and 1 of 12 in (g) spent that
#: way) — and this is the loop bound that freedom has to live inside, exactly as
#: :data:`MAX_TASK_REFUSALS` is for refusals. Six, not three: a *legitimate* plan fails more often
#: than it is refused — the model has to try a locator, miss, and read the tree again — and the
#: measured runs spend two or three of these on invented control names alone. Small enough that a
#: spin on failures cannot become a request storm either. Counted per task and never reset, for the
#: same reason as its sibling: the *task* is the unit that has a budget.
MAX_TASK_ERRORS: Final = 6

#: How many steps of one task the transcript keeps (SP-7 node 4.1). The transcript is what a skill
#: proposal is generated from, so it is a **ring**: the oldest step is dropped when the list is
#: full. Forty is chosen against the task's own bound (12 charged actions plus free reads and
#: refusals, which the measured Notepad plan put at 25 steps end to end): a real task fits whole,
#: and a pathological one keeps its *tail* — which is the part that shows how the task ended.
MAX_TRANSCRIPT_STEPS: Final = 40

#: The capabilities a call must spend a step on (GR-020). Everything that *changes* the machine is
#: here — a click, a keystroke, a shell command, a process launch, a file operation — and the
#: read-only capabilities (``uia.read``, ``screen.capture``) are deliberately absent, because an
#: observation is what a correct action is made of. ``fs.read`` is listed because GR-020 says
#: ``fs.*``; no shipped tool uses it, and a future one would be an action by that ruling.
#:
#: ``shell.run`` stays in this set even though GR-021 makes an allowlisted read-only command free:
#: the set is the *capability* rule, and :func:`_charged` subtracts the free shell calls. Keeping
#: the capability here is what keeps every other shell-shaped call charged by default — including
#: one the allowlist refuses, which stays "charged" for the pre-gate check and then costs nothing
#: once the refusal is a fact (GR-023).
BUDGETED_CAPABILITIES: Final[frozenset[Capability]] = frozenset(
    {"fs.delete", "fs.read", "fs.write", "input.send", "proc.run", "shell.run", "uia.act"}
)

#: The one tool whose calls may be free, because the tool itself classifies its argument as a read
#: (GR-021). Named rather than inferred from capabilities: ``shell.run_irreversible`` carries the
#: same capability and must stay charged, so the distinction cannot live in the capability set.
READ_ONLY_SHELL_TOOL: Final = "shell.run"

#: The outcomes a **dispatched** call can return and still spend nothing (GR-023, GR-031).
#:
#: * ``denied`` — the gate allowed the call and the tool refused the work: the shell allowlist
#:   answers before PowerShell starts, so nothing spawned and nothing was written.
#: * ``error`` — the tool answered that it failed: a locator that matched nothing, a zero-area
#:   target, a COM exception, invalid arguments. The planner reads that as "nothing ran", which is
#:   what every measured failure was; :func:`_spent` records the residual uncertainty honestly.
#:
#: Everything else keeps its charge, and the narrowness is deliberate, not incidental:
#: ``timeout`` is exactly the case where the action **may** have happened (a UIA click whose window
#: stopped answering), and ``aborted``/``unavailable`` are outside what GR-031 measured — widening
#: the free set beyond the evidence would be a guess. Read by :func:`_spent`, never by the pre-gate
#: check: whether a call *would* spend an action and whether it *did* are two different questions.
_FREE_OUTCOMES: Final[frozenset[str]] = frozenset({"denied", "error"})

#: Longest observation string handed to the model. Bounded because a UIA tree, a PowerShell stdout
#: or a capture summary can be kilobytes, and a task's fifth step would otherwise spend its context
#: on the second one's noise. The renderer always produces *valid* JSON within this budget. A tool
#: may declare its own (:attr:`~allice_core.control.registry.ToolSpec.observation_chars`); this is
#: the default every other tool keeps.
MAX_OBSERVATION_CHARS: Final = DEFAULT_OBSERVATION_CHARS

#: The budget ``uia.list_windows`` declares (SP-8 node 8.1). Measured on GR-035: at 500 characters a
#: 14-window desktop reached the model as a handful of clipped four-key objects, so the real
#: ``File Explorer`` window was invisible and the task guessed localized titles until its error
#: budget ended it. 1 500 fits twenty ``title (class, pid)`` lines — a whole normal desktop — and
#: anything longer still carries an explicit ``(+N more)`` marker, so no inventory is silent.
WINDOW_LIST_CHARS: Final = 1_500

#: The reduction ladder the renderer climbs when an observation does not fit: (string characters,
#: list items). Coarse first so the head of a tree keeps its names, then finer, so a very chatty
#: payload degrades instead of disappearing.
#:
#: The rungs in the middle are what a *tree of short lines* needs: a dialog's controls are ~45
#: characters each, so trading line length for line count is what keeps the field that finishes the
#: task inside the budget (measured live 2026-10-28: the old ladder fell straight from 6 items to
#: 3, and the third line was still the dialog's chrome). Every rung narrows both, so the ladder is
#: still monotone and always terminates.
_FIT_STEPS: Final[tuple[tuple[int, int], ...]] = (
    (120, 12),
    (90, 9),
    (70, 7),
    (55, 6),
    (40, 5),
    (30, 4),
    (24, 3),
    (16, 2),
    (12, 1),
)

#: Longest user-visible failure line in ``task.error``.
MAX_ERROR_CHARS: Final = 200

#: What the model is told about the loop. Kept short and imperative: the tool descriptions carry the
#: per-tool contract, so this only shapes the order in which they are used.
PLANNER_PROMPT = """\
You operate a Windows desktop on the user's behalf, one tool call at a time.

How to work:
- Take exactly one tool call per step, then read its observation before deciding the next step.
- Start from `uia.list_windows` or `uia.read_tree` to learn the real window titles and control
  names. Never invent a title, an automation id or a coordinate.
- Address a window by its exact title. When its title is in another language, address it by
  identity instead: `pid:9256` (the process id the listing shows), `class:CabinetWClass` (the
  window class the listing shows), or `exe:explorer.exe` (the executable that owns it). A bare
  name is matched against the title only.
- Prefer the UIA tools (window + control names) over raw coordinates; use `input.*` only when the
  target has no usable control, and only with coordinates you read from an observation.
- Never repeat a failed step verbatim: read the observation's `detail`, then try a different tool,
  a different locator, or report the blocker.
- A `{"denied": true}` answer is a decision, not an error: do not retry that action or work around
  it; finish and say what was refused.
- Stop as soon as the goal is met, and finish by filling the final result: `summary` says what
  happened in one sentence, `ok` is true only if the goal was actually reached.
"""


class StepBudgetExceeded(RuntimeError):
    """The task asked for one action more than :data:`MAX_TASK_STEPS` allows.

    Raised inside the tool wrapper, so it unwinds the agent run and ends the task with
    ``task.error`` — the budget is one of the hard stops (the others are the refusal ceiling, the
    failure ceiling and cancellation). Since GR-020 the budget counts *actions*; since GR-021 an
    allowlisted read-only ``shell.run`` is not an action; since GR-023 a refusal is not one either;
    and since GR-031 neither is a call that failed — so none of a read, a lookup, a refusal or a
    failure raises this. ``limit`` is read from the constant so the detail can never disagree with
    the number that produced it.
    """

    def __init__(self, limit: int = MAX_TASK_STEPS) -> None:
        super().__init__(f"step budget exhausted after {limit} steps")
        self.limit = limit


class RefusalBudgetExceeded(RuntimeError):
    """The task collected :data:`MAX_TASK_REFUSALS` refusals without acting (GR-023).

    The second hard stop, and the one that replaced "a denial costs a step": refusals no longer
    spend the action budget, so a model that loops on them has to be stopped by a count of its own.
    Raised on the refusal that reaches the ceiling, *after* that refusal's own ``denied`` audit row
    and *after* its ``budget`` row is written here, so the trail shows both the repeated decision
    and the stop it bought.
    """

    def __init__(self, limit: int = MAX_TASK_REFUSALS, tool: str = "") -> None:
        detail = f"refused {limit} times without acting — stopping"
        if tool:
            detail += f" (the last was {tool})"
        super().__init__(detail)
        self.limit = limit
        self.tool = tool


class ErrorBudgetExceeded(RuntimeError):
    """The task collected :data:`MAX_TASK_ERRORS` failed calls (GR-031).

    The refusal ceiling's twin, and the reason a failed call can be free at all: since GR-031 a
    ``status="error"`` observation spends no action, so a model that loops on a broken locator
    would otherwise be unbounded in the one dimension the step budget no longer sees. Raised on
    the failure that reaches the ceiling, after that call's own outcome row (``outcome="error"``)
    and after its ``budget`` row is written here, so the trail shows both the repeated failure and
    the stop it bought. ``tool`` names the call that hit the ceiling, which is what a reader needs
    to find the locator the model kept inventing.
    """

    def __init__(self, limit: int = MAX_TASK_ERRORS, tool: str = "") -> None:
        detail = f"failed {limit} times without acting — stopping"
        if tool:
            detail += f" (the last was {tool})"
        super().__init__(detail)
        self.limit = limit
        self.tool = tool


class TaskCancelled(RuntimeError):
    """The task's cancel flag was set before a step could start.

    Distinct from :class:`asyncio.CancelledError` on purpose: an asyncio cancellation means the
    task coroutine is being torn down, while this means "the person pressed Cancel and this step
    must not run" — the run still unwinds, but as a normal, reportable ending.
    """


class GroundingBudgetExceeded(RuntimeError):
    """The task asked for more than ``MAX_GROUNDING_CALLS`` vision requests (4.2 c).

    A third hard stop, next to the step budget: each grounding call uploads a screenshot to the
    vision slot, so a model that keeps asking for windows it cannot read must be stopped by a count
    and not by the user's wallet. Raised by the observation policy *before* the 7th request, so the
    seven never happens; the audit row (``decision="budget"``) is written there, where the counter
    lives.
    """

    def __init__(self, detail: str = "grounding budget exhausted") -> None:
        super().__init__(detail)


class UiaUnusableError(RuntimeError):
    """The accessibility tree could not be read and there was no grounded fallback.

    Raised instead of handing the model an observation it cannot act on. With
    ``permissions.grounding`` off that is the honest end of the task — ``detail`` names UIA as the
    blocker (4.1 d) — and with it on but unusable (a rejected image, a dead capture, an empty
    answer) the detail names both, because both are true. Either way the task ends with
    ``task.error`` and nothing is clicked on a guess.
    """


class TaskOutcome(BaseModel):
    """What the model must report to finish a task.

    The ``output_type`` of the agent, so PydanticAI validates it (twice, per ``retries=2``, then
    gives up) instead of accepting prose: an unusable answer ends the task with ``task.error`` and
    **no** action is taken on a guess (node 3.6 g).
    """

    summary: str = Field(description="One sentence: what was done, or what blocked it.")
    ok: bool = Field(description="True only if the goal was actually reached.")


@dataclass(slots=True)
class StepCounter:
    """The mutable per-task call, action, refusal and failure counts.

    Four numbers, because they answer four different questions:

    * ``count`` — every call, reads, refusals and failures included. It numbers the panel rows and
      the audit steps, and it is what ``task.done`` reports, so a person sees every step the agent
      took.
    * ``actions`` — the calls the budget actually bounds: everything in
      :data:`BUDGETED_CAPABILITIES` (less an allowlisted read-only ``shell.run``, GR-021) that the
      gate allowed, **whose tool did not refuse** (GR-023) **and which did not fail** (GR-031). A
      refused or failed call did nothing, so it spends nothing.
    * ``refusals`` — the calls the gate refused, or whose tool refused them after the gate allowed
      the call. Bounded by :data:`MAX_TASK_REFUSALS`, which is the loop guarantee the old
      "denials are charged" rule provided.
    * ``errors`` — the calls whose tool answered ``status="error"``: a locator that matched nothing,
      a zero-area target, a COM exception. Bounded by :data:`MAX_TASK_ERRORS`, the same guarantee
      for the freedom GR-031 introduced.

    An ``int`` field on the deps would be a copy in every tool wrapper that read it; the counter has
    to be one object the wrappers increment, so the budgets are shared by every call of the task.
    """

    count: int = 0
    actions: int = 0
    refusals: int = 0
    errors: int = 0


@dataclass(frozen=True, slots=True)
class StepRecord:
    """One step of a finished task, as the skill proposer needs to see it (SP-7 node 4.1 d).

    Deliberately *not* the audit row and not the panel row, although it is built from the same
    material at the same moment: a transcript is handed to a **model**, so it must carry nothing a
    prompt should not see.

    * ``target`` is :func:`~allice_core.control.redact.task_summary`'s line — already bounded and
      path-free, which is what the panel shows. It is kept whole (tool name included) so a record
      reads on its own when it is serialised into a prompt or a test fixture.
    * ``args`` is :func:`~allice_core.control.redact.redact_args`'s mapping: ``text`` masked (typed
      input can be a password) and every string clipped. A transcript must never become the
      unmasked log the audit trail already refuses to be.
    * ``status`` is the tool's outcome (``ok``/``denied``/``timeout``/…), so a proposal is generated
      from steps that *worked* as well as from the ones that did not.
    * ``index`` is the task's own step number (1-based, the same number the panel and the audit row
      carry), which is what lets a reader line the transcript up with ``audit.jsonl``.

    ``detail`` is the tool's explanation, redacted and bounded by :func:`redact_text`; it is what
    says *why* a step failed, which is often the only hint a proposer has about the workaround.
    """

    index: int
    tool: str
    target: str
    status: TaskStepStatus
    detail: str = ""
    args: Mapping[str, object] = field(default_factory=dict)


def append_step(transcript: list[StepRecord], record: StepRecord) -> None:
    """Append one step, dropping the oldest so the list never exceeds :data:`MAX_TRANSCRIPT_STEPS`.

    A ring rather than a refusal: the *first* steps of a long task are the ones a proposer can spare
    (they established what was on screen), while the last ones are how the task got to its end.
    Written as a helper so the cap is one rule in one place and a test can drive it without an
    agent.
    """
    transcript.append(record)
    overflow = len(transcript) - MAX_TRANSCRIPT_STEPS
    if overflow > 0:
        del transcript[:overflow]


@dataclass(slots=True)
class ControlDeps:
    """What one task carries: its identity, its collaborators, and its own cancel/step state.

    The gate and the observation policy are **not** here. They are bound into the tool wrappers by
    :func:`build_agent`, which is what guarantees that every call of an agent built from a service
    asks *that* service's gate: a second ``Gate`` has its own pending map, so an approval POSTed to
    the service could never wake the agent's wait. The deps describe the task, not the wiring.

    ``settings`` is the zero-argument provider rather than a ``Settings`` snapshot, so a switch the
    user flips mid-task applies to the next decision instead of the next launch (R-005/R-011).

    ``transcript`` is the bounded record of what the task did (node 4.1 d). It is written beside the
    audit row, in :func:`_run_tool`, and read once the task is over — a *successful* task hands a
    copy to the skill proposer. Nothing else reads it: it exists for self-improvement, not for the
    panel (which has its own ``task.step`` events) and not for the audit trail (which has its file).
    """

    task_id: str
    registry: Registry
    audit: AuditLog
    bus: EventBus
    settings: SettingsProvider
    cancel: asyncio.Event
    steps: StepCounter
    transcript: list[StepRecord] = field(default_factory=list)


class ObservationPolicy(Protocol):
    """What the planner needs from the service: the observation the model is allowed to see.

    One method, implemented by :class:`allice_core.control.service.ControlService`. Keeping it a
    protocol is what lets the loop be tested with no service, no bus and no desktop — and what keeps
    the grounding policy (the capture, the vision call, the budget) out of this module.

    It is ``async`` because the policy may have to do I/O for the same reason it may answer
    instantly: node 4.2 attaches grounded targets to an unusable-tree observation, and that is a
    screenshot plus one model request. The extra arguments say *which* step is being observed, so
    the policy can tell a UIA observation from a shell one and bill the grounding budget to the
    right task.

    Raises:
        GroundingBudgetExceeded: the task has spent ``MAX_GROUNDING_CALLS`` vision requests.
        UiaUnusableError: the tree is unusable and no grounded fallback exists.
    """

    async def observe(
        self,
        observation: Observation,
        *,
        task_id: str = "",
        tool: str = "",
        step: int = 0,
    ) -> Mapping[str, object]: ...


# --------------------------------------------------------------------------- the tool declarations
#
# One declaration per primitive, in the order the model sees them: read the desktop, act on a
# control, then the input fallbacks, then the shell. Each declares its capabilities (the gate's only
# input), whether it is irreversible and whether it is destructive — and R-011 explains why those
# are two flags.
#
# Classification, stated rather than implied: the UIA and input primitives are *not* destructive,
# even though a click or a keystroke can delete something. R-011's class covers what overwrites or
# sends (a saved file, a message, a closed window) and what cannot be undone (delete, kill,
# registry); a click on a "Delete" button is undoable up to the moment a shell command performs the
# deletion, and classifying every click as destructive would make the computer unusable through
# confirmations while leaving the one irreversible path (`shell.run_irreversible`) no safer.
#
# The launcher is first because it is what makes a later step possible: the planner opens the app it
# needs, then reads the window that appeared. Its only argument is an alias from a closed table
# (`control/apps.py`), so no model-supplied text can become a command line.


@control_tool(
    name="app.launch",
    description=(
        "Open an application by name, before you look for its window. The accepted names are: "
        f"{', '.join(apps.ALLOWED_ALIASES)}. Nothing else is accepted — no executable names, no "
        "paths, no arguments. If the app is already open this starts nothing and tells you which "
        "window to use."
    ),
    capabilities=["proc.run"],
)
async def launch_app(name: str) -> Observation:
    """Open one allowlisted application by alias."""
    return await apps.launch(name)


@control_tool(
    name="uia.list_windows",
    description=(
        "List every top-level window, foreground first, as one line per window: "
        "'title (class, pid N)'. Call this first to learn the exact titles — never invent one. "
        "When a title is in another language, use the class or pid from this list as a locator "
        "(`pid:`, `class:` or `exe:`) instead of guessing the title."
    ),
    capabilities=["uia.read"],
    observation_chars=WINDOW_LIST_CHARS,
)
async def list_windows() -> Observation:
    """Every top-level window, foreground first, as a whole inventory.

    The model reads the compact ``lines`` form (one ``"title (class, pid N)"`` line per window,
    Z-order, with ``(+N more)`` when a desktop exceeds the list cap), not the four-key objects
    ``app.launch`` reads from the same primitive: a 14-window desktop of four-key objects cannot
    fit an observation budget, and the window a task needs was the one that fell out (GR-035,
    node 8.1). That is why this tool declares :data:`WINDOW_LIST_CHARS` while every other tool
    keeps :data:`MAX_OBSERVATION_CHARS`.
    """
    listed = await uia.uia_windows()
    if listed.status != "ok":
        return listed
    return Observation(
        status=listed.status,
        summary=listed.summary,
        detail=listed.detail,
        data={
            "lines": listed.data.get("lines", []),
            "windowCount": listed.data.get("windowCount", 0),
        },
    )


@control_tool(
    name="uia.read_tree",
    description=(
        "Read one window's accessibility tree as 'ControlType \"name\" [automation_id] (x,y,w,h)' "
        "lines. This is how you learn control names before clicking or typing into them. `window` "
        "is a title, or a `pid:`, `class:` or `exe:` locator from uia.list_windows."
    ),
    capabilities=["uia.read"],
)
async def read_tree(window: str) -> Observation:
    """The compact UIA tree of ``window``."""
    return await uia.uia_tree(window)


@control_tool(
    name="uia.click",
    description=(
        "Click one control in a window, located by automation id, exact name or a name substring."
    ),
    capabilities=["uia.act"],
)
async def click_control(window: str, control: str) -> Observation:
    """Click ``control`` inside ``window`` with a real mouse event."""
    return await uia.uia_click(window, control)


@control_tool(
    name="uia.set_text",
    description=(
        "Write text into one control of a window (a text field or a document editor). Prefers the "
        "control's value pattern and falls back to synthetic keystrokes."
    ),
    capabilities=["uia.act"],
)
async def set_text(window: str, control: str, text: str) -> Observation:
    """Write ``text`` into ``control`` inside ``window``."""
    return await uia.uia_set_text(window, control, text)


@control_tool(
    name="uia.get_text",
    description="Read one control's text, to verify that what you wrote actually landed.",
    capabilities=["uia.read"],
)
async def get_text(window: str, control: str) -> Observation:
    """Read ``control``'s value or accessible name."""
    return await uia.uia_get_text(window, control)


@control_tool(
    name="input.type_text",
    description=(
        "Type text into whatever currently has keyboard focus. Non-ASCII text is pasted through "
        "the clipboard, so accented characters survive."
    ),
    capabilities=["input.send"],
)
async def type_text(text: str) -> Observation:
    """Type ``text`` at the caret of the focused control."""
    return await input_layer.type_text(text)


@control_tool(
    name="input.hotkey",
    description=(
        'Press a key chord in one gesture, as a list of key names: ["ctrl", "s"] to save, '
        '["alt", "f4"] to close, ["enter"] to confirm a dialog.'
    ),
    capabilities=["input.send"],
)
async def press_keys(keys: list[str]) -> Observation:
    """Press ``keys`` together (a chord, not a sequence)."""
    return await input_layer.hotkey(*keys)


@control_tool(
    name="input.click_at",
    description=(
        "Click a physical screen pixel. Use it only for something with no usable control, and only "
        "with coordinates you read from an observation (a tree line or a capture)."
    ),
    capabilities=["input.send"],
)
async def click_at(x: int, y: int, button: str = "left", clicks: int = 1) -> Observation:
    """Click at the physical pixel ``(x, y)``."""
    return await input_layer.click_at(x, y, button, clicks)


@control_tool(
    name="input.scroll",
    description="Scroll the focused view: positive scrolls up, negative down, in wheel notches.",
    capabilities=["input.send"],
)
async def scroll(amount: int) -> Observation:
    """Scroll ``amount`` notches at the cursor."""
    return await input_layer.scroll(amount)


#: The one tool that is **not** in :data:`_DEFAULT_TOOLS`: it acts on an observation that only
#: exists when vision grounding is on (4.2 a).
CLICK_TARGET_TOOL_NAME: Final = "input.click_target"

CLICK_TARGET_DESCRIPTION: Final = (
    "Click one element of a grounded observation, by its id, at the centre of its box. This tool "
    "only exists when vision grounding is switched on; it is how you act on a window whose "
    "accessibility tree could not be read."
)

#: Appended to :data:`PLANNER_PROMPT` for a task whose tool set includes ``input.click_target``.
#: The model is told what a ``targets`` list means *before* it sees one, otherwise the first
#: grounded observation is a puzzle rather than a plan.
GROUNDED_TARGETS_NOTE: Final = """
When an observation carries `targets`, the accessibility tree of that window could not be read and
a screenshot was grounded instead: each row is `{id, label, x, y, w, h}` in physical screen pixels,
and `input.click_target(id)` clicks the centre of that box. Never invent a coordinate of your own
for a grounded window, and do not reuse an id after a later observation has replaced the list.
"""


async def _click_target_template(id: int) -> Observation:
    """The signature ``input.click_target`` keeps; never registered without a task's targets."""
    raise NotImplementedError("input.click_target is bound to one task's grounded targets")


def click_target_spec(click: Callable[[int], Awaitable[Observation]]) -> ToolSpec:
    """Build the ``input.click_target`` tool over one task's grounded target map.

    A factory rather than a declaration, because the tool needs the *task's* ids: a ``ToolSpec``
    callable is called with the model's arguments only, so the service closes over its own per-task
    state here. That is also what makes "the tool exists only when grounding is enabled" a fact of
    construction — an agent's tool set is ``deps.registry.specs()``, and only a grounded task's
    registry copy carries this spec.

    ``functools.wraps`` keeps ``{id}`` as the model-facing signature (the schema 4.2 works from) and
    ``__wrapped__`` for the declaration invariant node 1.3 (e) pinned. The spec is **not**
    destructive and **not** irreversible: a click is undoable except where the app makes it
    otherwise, and the irreversible path is ``shell.run_irreversible`` (R-011). It still goes
    through the gate — ``input.send`` is a capability, and a switched-off master switch refuses it.
    """

    @functools.wraps(_click_target_template)
    async def bound(id: int) -> Observation:
        return await click(id)

    return ToolSpec(
        name=CLICK_TARGET_TOOL_NAME,
        description=CLICK_TARGET_DESCRIPTION,
        capabilities=input_layer.CAPABILITIES,
        callable=bound,
    )


@control_tool(
    name="shell.run",
    description=(
        "Run one read-only PowerShell command (Get-*, Test-Path, Resolve-Path, Get-ChildItem, "
        "Get-Process, Get-ItemProperty) to check a file, a process or a setting. No pipelines, no "
        "statement separators, no redirection."
    ),
    capabilities=["shell.run"],
)
async def run_command(cmdlet: str) -> Observation:
    """Run an allowlisted read-only command."""
    return await shell.run(cmdlet)


@control_tool(
    name="shell.run_irreversible",
    description=(
        "Run any PowerShell command that changes the machine — delete a file, stop a process, "
        "write a registry value. It ALWAYS waits for the user's explicit approval, so phrase the "
        "command to be worth reading before you call it."
    ),
    capabilities=["shell.run"],
    irreversible=True,
    destructive=True,
)
async def run_confirmed_command(cmdlet: str) -> Observation:
    """Run a command that requires the user's approval, whatever the settings say."""
    return await shell.run_irreversible(cmdlet)


def default_registry() -> Registry:
    """The process's tool set, in the order the model sees it.

    A fresh :class:`Registry` per call: registration rejects a duplicate name, so one shared
    instance would make a second ``default_registry()`` (or a test that adds a spec) fail. The
    specs themselves are immutable, so they can be shared.
    """
    registry = Registry()
    registry.register_tools(_DEFAULT_TOOLS)
    return registry


# --------------------------------------------------------------------------- the agent


def build_agent(
    routed: RoutedModel,
    registry: Registry,
    gate: Gate,
    service: ObservationPolicy,
) -> Agent[ControlDeps, TaskOutcome]:
    """Build the one agent this task will run, with ``registry``'s tools registered in order.

    Args:
        routed: The ``chat`` slot's model (R-012: tasks run on the chat slot; there is no
            ``control`` settings section and no second model picker).
        registry: The tools to expose, in declaration order — order is part of the contract because
            it is the order the model reads them in.
        gate: The permission gate every call asks. Bound into the tool wrappers, so a task cannot
            accidentally ask a different one.
        service: The observation policy: what the model is allowed to see after each step.

    Returns:
        ``Agent[ControlDeps, TaskOutcome]`` with ``output_type=TaskOutcome``, ``deps_type=
        ControlDeps`` and ``retries=2`` (3.6 a).
    """
    agent: Agent[ControlDeps, TaskOutcome] = Agent(
        routed.model,
        deps_type=ControlDeps,
        output_type=TaskOutcome,
        instructions=(
            f"{PLANNER_PROMPT}{GROUNDED_TARGETS_NOTE}"
            if CLICK_TARGET_TOOL_NAME in registry
            else PLANNER_PROMPT
        ),
        retries=2,
    )
    for spec in registry.specs():
        agent.tool(name=spec.name, description=spec.description)(
            _instrument(spec, gate, service)
        )
    return agent


async def run_task(
    deps: ControlDeps,
    routed: RoutedModel,
    *,
    text: str,
    gate: Gate,
    service: ObservationPolicy,
) -> TaskOutcome | None:
    """Run one task to its end and publish how it ended. Never raises except a cancellation.

    The caller announces ``task.started`` before this runs (the service does, before the first
    model request could happen); this function owns the two terminal events:

    * ``task.error`` — the step budget ran out, the refusal ceiling was reached, the failure
      ceiling was reached, the grounding budget ran out, the window could not be observed, the
      model produced unusable output twice, or the run failed. No action is taken from a guess.
    * ``task.done`` — the model finished (``ok`` says whether the goal was reached) or the task was
      cancelled (``ok: false``).

    Returns:
        The model's :class:`TaskOutcome`, or ``None`` when the task did not finish normally.
    """
    agent = build_agent(routed, deps.registry, gate, service)
    try:
        result = await agent.run(text, deps=deps)
    except TaskCancelled:
        await deps.bus.publish(
            TASK_DONE, TaskDone(taskId=deps.task_id, ok=False, steps=deps.steps.count)
        )
        return None
    except StepBudgetExceeded as exc:
        await deps.bus.publish(TASK_ERROR, TaskError(taskId=deps.task_id, detail=str(exc)))
        return None
    except RefusalBudgetExceeded as exc:
        # The other count-based stop (GR-023): the task kept asking for what nobody would do. The
        # audit row is already on disk (written where the count lives), and the detail names the
        # repetition for the panel.
        await deps.bus.publish(TASK_ERROR, TaskError(taskId=deps.task_id, detail=str(exc)))
        return None
    except ErrorBudgetExceeded as exc:
        # The refusal ceiling's twin (GR-031): failed calls are free, so a model that loops on a
        # broken locator is stopped by its own count. Same shape — the `budget` row is already on
        # disk, and the detail names the tool that kept failing.
        await deps.bus.publish(TASK_ERROR, TaskError(taskId=deps.task_id, detail=str(exc)))
        return None
    except GroundingBudgetExceeded as exc:
        # Same shape as the step budget: a named end, and the audit row is already on disk (the
        # service wrote it where the count lives). The detail is the contract 4.2 (c) names.
        await deps.bus.publish(TASK_ERROR, TaskError(taskId=deps.task_id, detail=str(exc)))
        return None
    except UiaUnusableError as exc:
        # "I cannot see this window" is a reason to stop, not to guess a coordinate: the detail
        # names the blocker (UIA, or UIA and the grounding reason) for the panel.
        await deps.bus.publish(
            TASK_ERROR, TaskError(taskId=deps.task_id, detail=str(exc)[:MAX_ERROR_CHARS])
        )
        return None
    except asyncio.CancelledError:
        # `POST /control/tasks/{id}/cancel` cancels this coroutine. The ending is reported before
        # the cancellation is re-raised, so the panel is never left with a task that just stops.
        await deps.bus.publish(
            TASK_DONE, TaskDone(taskId=deps.task_id, ok=False, steps=deps.steps.count)
        )
        raise
    except Exception as exc:
        logger.info("control task %s failed: %s", deps.task_id, describe_failure(exc))
        await deps.bus.publish(
            TASK_ERROR, TaskError(taskId=deps.task_id, detail=describe_failure(exc))
        )
        return None
    await deps.bus.publish(
        TASK_DONE,
        TaskDone(taskId=deps.task_id, ok=result.output.ok, steps=deps.steps.count),
    )
    return result.output


def describe_failure(exc: BaseException) -> str:
    """A redacted, bounded line for ``task.error`` (never a stack trace, never a credential)."""
    detail = str(exc).strip() or type(exc).__name__
    return redact_text(f"{type(exc).__name__}: {detail}")[:MAX_ERROR_CHARS]


# --------------------------------------------------------------------------- the tool wrapper


def _instrument(
    spec: ToolSpec,
    gate: Gate,
    service: ObservationPolicy,
) -> Callable[..., Awaitable[str]]:
    """Wrap one declared tool as what PydanticAI registers: ``(ctx, …spec args) -> awaitable str``.

    ``functools.wraps`` is kept for the name and the docstring, but it is **not** what makes the
    schema right — see the module docstring. The signature and the annotations are set explicitly:
    ``ctx`` first (PydanticAI finds the ``RunContext`` and excludes it from the JSON schema) and
    ``str`` as the return type (a tool result is text; the ``Observation`` the primitive returns is
    rendered by :func:`_run_tool`).

    The parameter annotations are copied from the wrapped function as they are. The declarations in
    this module annotate with builtins only (``str``, ``int``, ``list[str]``), so evaluating them
    against *this* module's globals — which is what PydanticAI does — cannot fail.
    """
    signature = inspect.signature(spec.callable)
    annotations: dict[str, Any] = {
        name: parameter.annotation for name, parameter in signature.parameters.items()
    }
    annotations["ctx"] = RunContext[ControlDeps]
    annotations["return"] = str
    parameters = [
        inspect.Parameter(
            "ctx",
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            annotation=RunContext[ControlDeps],
        ),
        *signature.parameters.values(),
    ]

    @functools.wraps(spec.callable)
    async def wrapper(ctx: RunContext[ControlDeps], *args: Any, **kwargs: Any) -> str:
        # Bind against the *original* signature so a positional call and a keyword call both reach
        # the tool with named arguments (``dispatch`` takes a mapping, and a silently dropped
        # positional would run the wrong command). PydanticAI validates against this same
        # signature first, so ``bind`` cannot see a mismatch it did not already reject.
        bound = signature.bind(*args, **kwargs)
        return await _run_tool(ctx, spec, gate, service, bound.arguments)

    wrapper.__signature__ = signature.replace(  # type: ignore[attr-defined]
        parameters=parameters,
        return_annotation=str,
    )
    wrapper.__annotations__ = annotations
    return wrapper


async def _run_tool(
    ctx: RunContext[ControlDeps],
    spec: ToolSpec,
    gate: Gate,
    service: ObservationPolicy,
    kwargs: Mapping[str, object],
) -> str:
    """The one path every call takes: cancel → budget → gate → dispatch → charge → audit → event.

    A refusal returns ``{"denied": true, "reason": …}`` so the model can re-plan (3.6 b); the gate
    has already written the decision row for it. A successful call writes its own outcome row and
    announces ``task.step`` with a panel-safe target — never the raw arguments.

    The budget has one gate and one charge, and GR-023 is why they are no longer the same moment.
    The **gate** is before the permission question, because asking a person to confirm an action
    that cannot run is worse than not asking; it answers "would this call spend an action if it
    ran?" (:func:`_charged`). The **charge** happens after the call, because only then is it known
    that anything ran at all: a call the gate refused, a call whose own tool refused it (the shell
    allowlist answering ``status="denied"``), and — since GR-031 — a call that failed
    (``status="error"``: a locator that matched nothing, a zero-area target) spend nothing. The
    first two instead count against :data:`MAX_TASK_REFUSALS` and the third against
    :data:`MAX_TASK_ERRORS`, which is what keeps either loop bounded now that both are free. A read
    that is allowed is charged nothing at all, and since GR-021 so is an allowlisted read-only
    ``shell.run``.

    **The charge is decided by the outcome, never by the earlier decision.** ``budgeted`` is only
    the pre-gate "would this cost an action?" question; :func:`_spent` re-asks it against the
    observation the tool actually returned. Nothing here reads the gate's answer to decide a
    charge, which is what stops a call from spending budget on a decision instead of an effect.
    """
    deps = ctx.deps
    if deps.cancel.is_set():
        raise TaskCancelled(deps.task_id)
    budgeted = _charged(spec, kwargs)
    if budgeted and deps.steps.actions >= MAX_TASK_STEPS:
        _record_budget_stop(deps, spec, step=deps.steps.count + 1, args=kwargs)
        raise StepBudgetExceeded()

    deps.steps.count += 1
    step = deps.steps.count
    summary = task_summary(spec.name, kwargs)
    allowed = await gate.allow(
        spec, task_id=deps.task_id, summary=summary, args=kwargs, step=step
    )
    if not allowed:
        # A gate refusal never dispatched: no action is spent, and the refusal count is the bound.
        reason = _refusal(spec, deps)
        _count_refusal(deps, spec, step=step, args=kwargs)
        await _announce_step(deps, spec, step=step, status="denied", detail=reason)
        return _dumps({"denied": True, "reason": reason})

    started = time.perf_counter()
    observation = await deps.registry.dispatch(spec, dict(kwargs))
    duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
    # ``status="denied"`` from a dispatched tool is its own refusal (the shell allowlist refuses a
    # command before spawning anything) and ``status="error"`` is a failure that did nothing: both
    # are free, and each has its own ceiling for exactly the reason the gate's refusal does.
    refused = observation.status == "denied"
    failed = observation.status == "error"
    if _spent(spec, kwargs, observation):
        deps.steps.actions += 1
    deps.audit.append(
        AuditRecord(
            task_id=deps.task_id,
            tool=spec.name,
            # A tool may refuse the *call* after the gate allowed it (the shell allowlist does):
            # recording that as `decision="allow"` would claim an approval that never happened
            # (measured, node 5.1(b) steps 9/6).
            decision=_outcome_decision(observation),
            step=step,
            capabilities=tuple(sorted(spec.capabilities)),
            args=kwargs,
            outcome=observation.status,
            # The detail is what happened; the summary is what it was about. An abort has to be
            # able to explain itself in `audit.jsonl` (a failsafe detail names the corner and the
            # escape), and a primitive that bothers to say more must not be reduced to its label.
            # The fallback keeps a primitive with no detail from leaving an empty column; the
            # audit's own `clip_value` still bounds and the record's `to_wire` still redacts it.
            detail=observation.detail or observation.summary,
            duration_ms=duration_ms,
        )
    )
    _remember_step(
        deps,
        spec,
        step=step,
        status=observation.status,
        detail=observation.detail,
        args=kwargs,
    )
    await _announce_step(
        deps,
        spec,
        step=step,
        status=observation.status,
        detail=observation.detail,
        args=kwargs,
    )
    if refused:
        _count_refusal(deps, spec, step=step, args=kwargs)
    elif failed:
        # A failure is free, so its bound is its own count (GR-031). Raised after this call's own
        # ``outcome="error"`` row and its ``task.step``, so the trail shows the failure that bought
        # the stop as well as the stop itself.
        _count_error(deps, spec, step=step, args=kwargs)
    # The policy is the last thing between the tool and the model: it may attach grounded targets,
    # and it may end the task (no observation source, or the grounding budget is spent). Both of
    # those raise: see ``ObservationPolicy``.
    payload = await service.observe(
        observation, task_id=deps.task_id, tool=spec.name, step=step
    )
    return _render(payload, limit=spec.observation_chars)


def _budgeted(spec: ToolSpec) -> bool:
    """Whether this call is one the step budget bounds (GR-020).

    A tool with *any* mutating capability is an action. A tool with only read capabilities
    (``uia.read``, ``screen.capture``) is discovery and is free — that is the whole point of the
    change: a model that looks before it acts must not be punished for looking.

    Kept as the capability rule alone; :func:`_charged` is what a call site asks.
    """
    return bool(spec.capabilities & BUDGETED_CAPABILITIES)


def _charged(spec: ToolSpec, args: Mapping[str, object]) -> bool:
    """Whether this call would spend one of the task's :data:`MAX_TASK_STEPS` actions if it ran.

    The **pre-gate** half of the accounting (GR-023): it decides whether the call has to be stopped
    *before* the gate is asked, and whether an allowed, executed call is charged. It says nothing
    about refusals — those are settled after the call, in :func:`_run_tool`, and they are free.

    GR-020 charges every capability in :data:`BUDGETED_CAPABILITIES`; **GR-021 refines it for
    ``shell.run`` and nothing else.** An allowlisted read-only command — the one
    :func:`allice_core.control.shell.is_allowlisted` accepts, i.e. ``Get-*``, ``Test-Path``,
    ``Resolve-Path`` and their family, with no separator or redirect — only *looks*, so it is free
    exactly like ``uia.read`` and ``screen.capture``. Measured: the Explorer rename spent four or
    five such queries and was then cut one charged action short of its own rename.

    Everything else stays charged *when it runs*, without exception:

    * ``uia.act``, ``input.send``, ``proc.run`` and ``fs.*`` — the mutating capabilities, always;
    * ``shell.run_irreversible`` — an irreversible spec is never free *by this rule*, whatever its
      command, so ``Get-Date`` through the confirmed path still costs a step when it runs; a refusal
      (GR-023) or a failure (GR-031) frees it afterwards, because nothing ran;
    * any ``shell.run`` the allowlist would refuse — it is checked here so that a command outside
      the read-only table is treated as the action it is asking to be; the tool's refusal then makes
      it free again (GR-023), because nothing spawned. Keeping it "charged" here is what stops a
      mutating ``Remove-Item`` from being mistaken for a lookup by the pre-gate check.

    The decision lives in one function so the rule cannot drift between the pre-gate check and the
    post-call charge. It answers "would this call spend an action if it ran?"; :func:`_spent`
    answers "did it?".
    """
    if not _budgeted(spec):
        return False
    if spec.name == READ_ONLY_SHELL_TOOL and not spec.irreversible:
        cmdlet = args.get("cmdlet")
        return not (isinstance(cmdlet, str) and shell.is_allowlisted(cmdlet))
    return True


def _spent(spec: ToolSpec, args: Mapping[str, object], observation: Observation) -> bool:
    """Whether a call that **did run** spends one of the task's :data:`MAX_TASK_STEPS` actions.

    The post-call half of the accounting, and the only place a charge is decided. It is deliberately
    a function of the observation — never of the gate's decision — so a call cannot spend budget
    through anything but the outcome the tool actually reported:

    * the capability rule (:func:`_charged`) says whether the call *would* cost an action, which is
      what keeps every mutating tool charged by default and every read free;
    * :data:`_FREE_OUTCOMES` then subtracts the two outcomes that mean nothing ran: ``denied``
      (GR-023) and ``error`` (GR-031).

    **What this cannot know, and does not pretend to.** ``Observation`` carries no "I acted before I
    failed" marker, so an ``error`` from a primitive that can act and *then* raise — ``input``'s
    ``type_text`` mid-keystroke, ``uia.set_text``'s ``type_keys`` fallback, ``fs.write`` on a full
    disk, a UIA ``click_input`` that raises after the mouse moved — is free here exactly like a
    locator that matched nothing. The narrowest honest rule available without a new field on
    ``Observation`` (out of scope: ``registry.py`` is untouched) is therefore this one: the outcome
    the measurement named is free, every other outcome keeps its charge, and :data:`MAX_TASK_ERRORS`
    bounds how many such calls one task can collect. When a primitive grows a way to say "I acted,
    then failed", it belongs in :data:`_FREE_OUTCOMES`' complement, not in a guess here.
    """
    return _charged(spec, args) and observation.status not in _FREE_OUTCOMES


def _record_budget_stop(
    deps: ControlDeps,
    spec: ToolSpec,
    *,
    step: int,
    args: Mapping[str, object],
    detail: str = "",
) -> None:
    """Write the ``budget`` row for a call that will not run (3.6 c, GR-023).

    The row that makes an exhausted budget visible in the trail: the model may have stopped for any
    reason, but a budget stop has its own name (``audit.DECISIONS``) and its own detail, verbatim.
    ``detail`` lets the two count-based ceilings — refusals (GR-023) and failures (GR-031) — write
    their own sentence through the same shape: the three stops are the same kind of event, so they
    must not become three audit schemas. Every detail is derived from the constant that produced it,
    never hand-written.
    """
    deps.audit.append(
        AuditRecord(
            task_id=deps.task_id,
            tool=spec.name,
            decision="budget",
            step=step,
            capabilities=tuple(sorted(spec.capabilities)),
            args=args,
            outcome="budget",
            detail=detail or str(StepBudgetExceeded()),
        )
    )


def _count_refusal(
    deps: ControlDeps,
    spec: ToolSpec,
    *,
    step: int,
    args: Mapping[str, object],
) -> None:
    """Count one refusal and stop the task when it reaches :data:`MAX_TASK_REFUSALS` (GR-023).

    Called only where a refusal is a fact: after the gate said no, or after a dispatched tool
    answered ``status="denied"``. The ceiling row is written here, next to the count that decided
    it, so ``task.error`` and the trail cannot disagree about why the task ended.
    """
    deps.steps.refusals += 1
    if deps.steps.refusals >= MAX_TASK_REFUSALS:
        stopped = RefusalBudgetExceeded(tool=spec.name)
        _record_budget_stop(deps, spec, step=step, args=args, detail=str(stopped))
        raise stopped


def _count_error(
    deps: ControlDeps,
    spec: ToolSpec,
    *,
    step: int,
    args: Mapping[str, object],
) -> None:
    """Count one failed call and stop the task at :data:`MAX_TASK_ERRORS` (GR-031).

    The refusal ceiling's twin, called only where a failure is a fact: after a dispatched tool
    answered ``status="error"``. A failure is free of the action budget now, so this count is what
    keeps a model from spinning on a locator that will never resolve; the ceiling row is written
    here, next to the count that decided it, so ``task.error`` and the trail cannot disagree about
    why the task ended.
    """
    deps.steps.errors += 1
    if deps.steps.errors >= MAX_TASK_ERRORS:
        stopped = ErrorBudgetExceeded(tool=spec.name)
        _record_budget_stop(deps, spec, step=step, args=args, detail=str(stopped))
        raise stopped


def _remember_step(
    deps: ControlDeps,
    spec: ToolSpec,
    *,
    step: int,
    status: TaskStepStatus,
    detail: str,
    args: Mapping[str, object],
) -> None:
    """Record one dispatched step in the task's transcript, beside the audit row (4.1 d).

    Same moment as the audit row, deliberately: the two records answer the same question ("what did
    this task do?") for two different readers, and a transcript written anywhere else would drift
    from the trail a person checks it against. The *content* differs — the panel-safe target instead
    of the raw arguments, and the argument mapping masked rather than merely clipped — because a
    transcript is prompt material, and a prompt must not carry someone's typed text.
    """
    append_step(
        deps.transcript,
        StepRecord(
            index=step,
            tool=spec.name,
            target=_target(spec, args),
            status=status,
            detail=redact_text(detail)[:MAX_ERROR_CHARS] if detail else "",
            args=redact_args(args),
        ),
    )


def _outcome_decision(observation: Observation) -> str:
    """What the outcome row's ``decision`` column must say.

    Normally ``allow``: the gate let the call through and the tool ran (or failed). But a tool can
    refuse the work *after* the gate approved the call — ``shell.run`` answers ``status="denied"``
    for a command outside the read-only allowlist — and recording that as an approval is a claim
    that never happened (measured: node 5.1(b) steps 9 and 6). The column then says ``denied``,
    which is what the refusal was.
    """
    return "denied" if observation.status == "denied" else "allow"


def _refusal(spec: ToolSpec, deps: ControlDeps) -> str:
    """Why the gate said no, in the model's terms — recomputed, because ``allow`` returns a bool.

    The distinction matters for re-planning: a capability switched off is the user's standing
    decision, while a refused confirmation is an answer about *this* action. The precise decision
    (``denied``/``timeout``/``cancelled``) is in the audit row either way.
    """
    if policy_for(spec, deps.settings()) == "deny":
        return "this capability is switched off in Settings"
    return "the user did not approve this action"


async def _announce_step(
    deps: ControlDeps,
    spec: ToolSpec,
    *,
    step: int,
    status: TaskStepStatus,
    detail: str = "",
    args: Mapping[str, object] | None = None,
) -> None:
    """Publish one panel row: ``index · tool · target · status`` (never the raw arguments)."""
    payload = TaskStep(
        taskId=deps.task_id,
        index=step,
        tool=spec.name,
        target=_target(spec, args or {}),
        status=status,
    )
    if detail:
        payload["detail"] = detail[:MAX_ERROR_CHARS]
    await deps.bus.publish(TASK_STEP, payload)


def _target(spec: ToolSpec, args: Mapping[str, object]) -> str:
    """The panel-safe target of a call: ``task_summary`` without the leading tool name.

    ``task_summary`` is the only function allowed to turn arguments into a panel string (it drops
    masked values and collapses absolute paths), so the target is its argument part rather than a
    second, divergent formatter.
    """
    summary = task_summary(spec.name, args)
    prefix = f"{spec.name} "
    target = summary[len(prefix) :] if summary.startswith(prefix) else summary
    return target or "(no arguments)"


def _render(payload: Mapping[str, object], *, limit: int = MAX_OBSERVATION_CHARS) -> str:
    """The observation as the model reads it: valid JSON, bounded by ``limit``.

    ``limit`` is the calling tool's own budget
    (:attr:`~allice_core.control.registry.ToolSpec.observation_chars`), which defaults to
    :data:`MAX_OBSERVATION_CHARS`. A tool that answers with an inventory declares a larger one —
    ``uia.list_windows`` needs to show a whole desktop, and at 500 characters the window a task
    needed fell out of the list (GR-035).

    The budget is spent by *reducing* content, never by cutting the string: a truncated JSON object
    is unparseable and would teach the model to distrust every observation. Reduction is staged so
    the useful part survives — a 200-line tree is cut to its **head** (the tree renderer has already
    spread that head across control classes, so the model keeps a form field, a list row and a
    button plus a "… (+N more)" marker) and a long stdout is shortened, rather than ``data`` being
    dropped wholesale and the model being left with a summary and no content. Only a payload that
    cannot fit even after every ladder rung loses its data.
    """
    text = _dumps(payload)
    if len(text) <= limit:
        return text
    for string_cap, item_cap in _FIT_STEPS:
        body = dict(payload)
        if "data" in body:
            body["data"] = _reduce(body["data"], string_cap=string_cap, items=item_cap)
        text = _dumps(body)
        if len(text) <= limit:
            return text

    # Last resort: the free-text fields alone, halved until they fit (this always terminates).
    body = dict(payload)
    body.pop("data", None)
    text = _dumps(body)
    while len(text) > limit:
        shrunk = False
        for key in ("detail", "note", "summary"):
            value = body.get(key)
            if isinstance(value, str) and value:
                body[key] = value[: len(value) // 2]
                shrunk = True
        if not shrunk:  # pragma: no cover - every field is a bounded string by construction
            return _dumps(
                {"status": body.get("status", "error"), "summary": "observation truncated"}
            )
        text = _dumps(body)
    return text


def _reduce(value: object, *, string_cap: int, items: int) -> object:
    """A copy of ``value`` with long strings and long lists shortened, marking every cut.

    Markers rather than silence: "… (+192 more)" tells the model the tree continues, so it can act
    on the visible controls instead of concluding the window is empty (``tree_unusable`` is the
    separate signal for that).
    """
    if isinstance(value, str):
        return value if len(value) <= string_cap else f"{value[:string_cap]}…"
    if isinstance(value, Mapping):
        return {
            str(key): _reduce(item, string_cap=string_cap, items=items)
            for key, item in value.items()
        }
    if isinstance(value, Sequence):
        kept = [_reduce(item, string_cap=string_cap, items=items) for item in value[:items]]
        if len(value) > items:
            kept.append(f"… (+{len(value) - items} more)")
        return kept
    return value


def _dumps(payload: Mapping[str, object]) -> str:
    """One-line JSON with ``ensure_ascii=False`` so Spanish text stays readable."""
    return json.dumps(payload, ensure_ascii=False, default=str)


def _declared(function: Callable[..., object]) -> ToolSpec:
    """The spec a ``@control_tool`` declaration stored on ``function``.

    Raises:
        ValueError: the function was not declared with :func:`control_tool`, which is a bug in this
            module's declarations rather than anything a task can trigger.
    """
    spec = spec_of(function)
    if spec is None:  # pragma: no cover - every declaration below is decorated
        raise ValueError(f"{getattr(function, '__name__', function)!r} carries no ToolSpec")
    return spec


#: The tools, in the order the model reads them.
_DEFAULT_TOOLS: Final[tuple[ToolSpec, ...]] = (
    _declared(launch_app),
    _declared(list_windows),
    _declared(read_tree),
    _declared(click_control),
    _declared(set_text),
    _declared(get_text),
    _declared(type_text),
    _declared(press_keys),
    _declared(click_at),
    _declared(scroll),
    _declared(run_command),
    _declared(run_confirmed_command),
)
