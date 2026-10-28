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
audit → ``task.step`` → the model. The cancel check comes first because a cancelled task must not
touch the machine; the budget second because a runaway loop must stop before it does anything else;
the gate third because that is the only thing allowed to refuse a call. The *decision* row is
written by the gate before the action runs — that is what makes a decision accountable — and the
*outcome* row is written here after dispatch, with the status and the duration.

**Two hard stops, plus the two the observation policy decides.** :class:`StepBudgetExceeded` (the
call after :data:`MAX_TASK_STEPS`), cancellation, and — from node 4.2 — the two endings that mean
"the machine cannot be observed any more": :class:`GroundingBudgetExceeded` (the 7th grounding call
of one task) and :class:`UiaUnusableError` (an unusable accessibility tree with no grounded targets
to fall back on). Both are raised from
:meth:`~allice_core.control.service.ControlService.observe`, caught here and published as
``task.error``, because a task that cannot see has to stop rather than guess a coordinate.
Everything else — a denial, a UIA timeout, a tool that raises, a window that does not exist — is an
``Observation`` or a denial the model reads.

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
from dataclasses import dataclass
from typing import Any, Final, Protocol

from pydantic import BaseModel, Field
from pydantic_ai import Agent, RunContext

from allice_core.config import SettingsProvider
from allice_core.control import input as input_layer
from allice_core.control import shell, uia
from allice_core.control.audit import AuditLog, AuditRecord
from allice_core.control.gate import Gate, policy_for
from allice_core.control.redact import redact_text, task_summary
from allice_core.control.registry import (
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
    "CLICK_TARGET_TOOL_NAME",
    "GROUNDED_TARGETS_NOTE",
    "MAX_OBSERVATION_CHARS",
    "MAX_TASK_STEPS",
    "PLANNER_PROMPT",
    "ControlDeps",
    "GroundingBudgetExceeded",
    "ObservationPolicy",
    "StepBudgetExceeded",
    "StepCounter",
    "TaskCancelled",
    "TaskOutcome",
    "UiaUnusableError",
    "build_agent",
    "click_target_spec",
    "default_registry",
    "describe_failure",
    "run_task",
]

logger = logging.getLogger(__name__)

#: How many tool calls one task may make (node 3.6 c, Implementation Notes). A constant rather than
#: a settings field: naming a planner model and a budget would mean a whole ``control`` section, a
#: migration and a tab for two knobs (R-012, ESC-4 — closed). The call after this raises.
MAX_TASK_STEPS: Final = 12

#: Longest observation string handed to the model. Bounded because a UIA tree, a PowerShell stdout
#: or a capture summary can be kilobytes, and a task's fifth step would otherwise spend its context
#: on the second one's noise. The renderer always produces *valid* JSON within this budget.
MAX_OBSERVATION_CHARS: Final = 500

#: The reduction ladder the renderer climbs when an observation does not fit: (string characters,
#: list items). Coarse first so the head of a tree keeps its names, then finer, so a very chatty
#: payload degrades instead of disappearing.
_FIT_STEPS: Final[tuple[tuple[int, int], ...]] = ((120, 8), (80, 6), (40, 3), (24, 2), (12, 1))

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
    """The task asked for one step more than :data:`MAX_TASK_STEPS` allows.

    Raised inside the tool wrapper, so it unwinds the agent run and ends the task with
    ``task.error`` — the budget is one of the two hard stops (the other is cancellation).
    """

    def __init__(self, limit: int = MAX_TASK_STEPS) -> None:
        super().__init__(f"step budget exhausted after {limit} steps")
        self.limit = limit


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
    """The mutable per-task step count.

    An ``int`` field on the deps would be a copy in every tool wrapper that read it; the counter has
    to be one object the wrappers increment, so the budget is shared by every call of the task.
    """

    count: int = 0


@dataclass(slots=True)
class ControlDeps:
    """What one task carries: its identity, its collaborators, and its own cancel/step state.

    The gate and the observation policy are **not** here. They are bound into the tool wrappers by
    :func:`build_agent`, which is what guarantees that every call of an agent built from a service
    asks *that* service's gate: a second ``Gate`` has its own pending map, so an approval POSTed to
    the service could never wake the agent's wait. The deps describe the task, not the wiring.

    ``settings`` is the zero-argument provider rather than a ``Settings`` snapshot, so a switch the
    user flips mid-task applies to the next decision instead of the next launch (R-005/R-011).
    """

    task_id: str
    registry: Registry
    audit: AuditLog
    bus: EventBus
    settings: SettingsProvider
    cancel: asyncio.Event
    steps: StepCounter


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


@control_tool(
    name="uia.list_windows",
    description=(
        "List every top-level window with its title, process id and rectangle. Call this first to "
        "learn the exact window titles — never invent one."
    ),
    capabilities=["uia.read"],
)
async def list_windows() -> Observation:
    """Every top-level window, foreground first."""
    return await uia.uia_windows()


@control_tool(
    name="uia.read_tree",
    description=(
        "Read one window's accessibility tree as 'ControlType \"name\" [automation_id] (x,y,w,h)' "
        "lines. This is how you learn control names before clicking or typing into them."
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

    * ``task.error`` — the step budget ran out, the grounding budget ran out, the window could not
      be observed, the model produced unusable output twice, or the run failed. No action is taken
      from a guess.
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
    """The one path every tool call takes: cancel → budget → gate → dispatch → audit → event.

    A denial returns ``{"denied": true, "reason": …}`` so the model can re-plan (3.6 b); the gate
    has already written the decision row for it. A successful call writes its own outcome row and
    announces ``task.step`` with a panel-safe target — never the raw arguments.
    """
    deps = ctx.deps
    if deps.cancel.is_set():
        raise TaskCancelled(deps.task_id)
    if deps.steps.count >= MAX_TASK_STEPS:
        # The row that makes an exhausted budget visible in the trail: the model may have stopped
        # for any reason, but a budget stop has its own name (3.6 c, `audit.DECISIONS`).
        deps.audit.append(
            AuditRecord(
                task_id=deps.task_id,
                tool=spec.name,
                decision="budget",
                step=deps.steps.count + 1,
                capabilities=tuple(sorted(spec.capabilities)),
                args=kwargs,
                outcome="budget",
                detail=str(StepBudgetExceeded()),
            )
        )
        raise StepBudgetExceeded()

    # A denied call is a step too: the panel shows the attempt, and the budget bounds attempts
    # rather than successes, so a model that loops on a denial cannot run forever.
    deps.steps.count += 1
    step = deps.steps.count
    summary = task_summary(spec.name, kwargs)
    if not await gate.allow(spec, task_id=deps.task_id, summary=summary, args=kwargs, step=step):
        reason = _refusal(spec, deps)
        await _announce_step(deps, spec, step=step, status="denied", detail=reason)
        return _dumps({"denied": True, "reason": reason})

    started = time.perf_counter()
    observation = await deps.registry.dispatch(spec, dict(kwargs))
    duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
    deps.audit.append(
        AuditRecord(
            task_id=deps.task_id,
            tool=spec.name,
            decision="allow",
            step=step,
            capabilities=tuple(sorted(spec.capabilities)),
            args=kwargs,
            outcome=observation.status,
            detail=observation.summary,
            duration_ms=duration_ms,
        )
    )
    await _announce_step(
        deps,
        spec,
        step=step,
        status=observation.status,
        detail=observation.detail,
        args=kwargs,
    )
    # The policy is the last thing between the tool and the model: it may attach grounded targets,
    # and it may end the task (no observation source, or the grounding budget is spent). Both of
    # those raise: see ``ObservationPolicy``.
    payload = await service.observe(
        observation, task_id=deps.task_id, tool=spec.name, step=step
    )
    return _render(payload)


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


def _render(payload: Mapping[str, object]) -> str:
    """The observation as the model reads it: valid JSON, bounded by :data:`MAX_OBSERVATION_CHARS`.

    The budget is spent by *reducing* content, never by cutting the string: a truncated JSON object
    is unparseable and would teach the model to distrust every observation. Reduction is staged so
    the useful part survives — a 200-line tree is cut to its **head** (the model keeps the first
    controls plus a "… (+N more)" marker) and a long stdout is shortened, rather than ``data`` being
    dropped wholesale and the model being left with a summary and no content. Only a payload that
    cannot fit even after every ladder rung loses its data.
    """
    text = _dumps(payload)
    if len(text) <= MAX_OBSERVATION_CHARS:
        return text
    for string_cap, item_cap in _FIT_STEPS:
        body = dict(payload)
        if "data" in body:
            body["data"] = _reduce(body["data"], string_cap=string_cap, items=item_cap)
        text = _dumps(body)
        if len(text) <= MAX_OBSERVATION_CHARS:
            return text

    # Last resort: the free-text fields alone, halved until they fit (this always terminates).
    body = dict(payload)
    body.pop("data", None)
    text = _dumps(body)
    while len(text) > MAX_OBSERVATION_CHARS:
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
