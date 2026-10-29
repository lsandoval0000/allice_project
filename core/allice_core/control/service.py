"""``ControlService``: the one object every control surface talks to.

Four responsibilities:

* **Availability.** ``permissions.computerControl`` is read *per request* — never captured at boot —
  and a shut-down process is not available either. :attr:`available` and :attr:`detail` are data,
  not errors: the read routes answer 200 with ``available: false`` and the reason, the way
  ``/memory/*`` does.
* **The pending confirmations.** :attr:`pending` is the queue a surface draws, oldest first, and
  :meth:`resolve` is the single place a person's answer enters this process. The answer arrives over
  HTTP, because the bus is fan-out with no reply channel.
* **The tasks.** :meth:`start_task` announces ``task.started`` and hands the run to
  :func:`allice_core.control.planner.run_task`; :meth:`cancel` is the person's stop button; the
  terminal events come from the planner. A task is not a chat turn: it has a ``taskId`` and never
  touches the chat wire contract.
* **The shutdown.** :meth:`aclose` cancels every running task and resolves every waiter as
  ``cancelled``, so quitting never leaves a task parked on a 90 s confirmation.

The :class:`~allice_core.control.gate.Gate` already owns policy, waiting, the timeout and the audit
row for a decision; this object owns the *channel* around it — which answers a duplicate click with
"already decided" instead of "unknown request", and which turns a master switch that is off into
``available: false`` rather than an exception.

**The observation policy.** :meth:`observe` is what the planner shows the model after each step:
the status, the panel-safe summary and the (redacted, clipped) tool data — plus, when the
accessibility tree was unusable, vision grounding: one screenshot of the desktop and *one*
structured request on the ``vision`` slot, whose answer becomes a ``targets`` list the model can
act on with ``input.click_target(id)`` (nodes 4.1/4.2). The policy owns the three ways that can end:

* the switch is off for this task ⇒ ``task.error`` naming UIA as the blocker, because a window
  nobody can see must not be clicked on a guess;
* more than :data:`MAX_GROUNDING_CALLS` requests in one task ⇒ ``task.error`` "grounding budget
  exhausted" and an audit row ``budget``;
* grounding on but unusable (a rejected image, a dead capture, an empty answer) ⇒ ``task.error``
  naming both facts, and — for a gateway that refuses images — the reason is remembered for the
  session so ``/control/status`` tells the truth and no further request is made.

**Grounding is per task, not per process.** ``input.click_target`` needs *this* task's target list,
so a task started with the switch on gets its own copy of the registry with that tool bound to its
own map, and only that task's observations ever call the vision slot. A switch flipped mid-task
therefore applies to the next task, exactly like every other permission.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypeAlias, cast

from allice_core.agent import ModelProvider
from allice_core.config import Settings, SettingsProvider
from allice_core.control import grounding
from allice_core.control import input as input_layer
from allice_core.control.audit import AuditLog, AuditRecord
from allice_core.control.gate import (
    CONFIRM_TIMEOUT_SECONDS,
    Confirmation,
    Gate,
    PendingRequest,
)
from allice_core.control.grounding import ActionTarget, GroundingResult
from allice_core.control.planner import (
    ControlDeps,
    GroundingBudgetExceeded,
    StepCounter,
    StepRecord,
    UiaUnusableError,
    click_target_spec,
    default_registry,
    describe_failure,
    run_task,
)
from allice_core.control.redact import clip_value, redact_text
from allice_core.control.registry import Observation, Registry
from allice_core.control.screen import capture_screen
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TASK_ERROR, TASK_STARTED, TaskError, TaskStarted
from allice_core.llm.opencode import RoutedModel, build_model, has_subscription_key
from allice_core.llm.resolver import ModelResolver
from allice_core.skills.proposer import PROPOSAL_MIN_STEPS

if TYPE_CHECKING:
    from allice_core.control.screen import MonitorRect

__all__ = [
    "GROUNDING_BUDGET_DETAIL",
    "GROUNDING_NO_CAPTURE_DETAIL",
    "GROUNDING_NO_KEY_DETAIL",
    "GROUNDING_OFF_DETAIL",
    "MAX_DECIDED",
    "MAX_GROUNDING_CALLS",
    "PROPOSAL_COOLDOWN_S",
    "UIA_BLOCKER_DETAIL",
    "ControlService",
    "ControlStatus",
    "GroundingState",
    "GroundingStatus",
    "PlannerStatus",
    "ProposalGenerator",
    "ResolveOutcome",
    "TaskAccepted",
    "uia_available",
]

logger = logging.getLogger(__name__)

#: How many answers are remembered so a second click on the same request is a 409 ("already
#: decided") rather than a 404 ("never heard of it"). Bounded because the ledger exists for one
#: person's double click, not as a task history — the audit file is the history.
MAX_DECIDED: Final = 128

#: What a decision POST achieved:
#:
#: * ``resolved`` — the answer was accepted; the waiting task has its decision.
#: * ``decided`` — that request was already answered (a second click, a retry).
#: * ``unknown`` — this process has no record of the id: never issued here, or concluded by its
#:   timeout/shutdown, which removes it from the pending map.
#: * ``unavailable`` — control is switched off or the process is shutting down, so there is nobody
#:   left to decide for.
ResolveOutcome: TypeAlias = Literal["resolved", "decided", "unknown", "unavailable"]

#: Why control cannot run, worded for a person reading a disabled button.
_SWITCHED_OFF: Final = "computer control is switched off in Settings"
_SHUT_DOWN: Final = "computer control has shut down"

#: Why a task cannot start although control itself is available: a wiring problem, not a switch.
_NO_MODEL: Final = "the planner has no model: no model provider is wired into this process"
_NO_BUS: Final = "the planner has no event bus: its progress could not reach the task panel"
_EMPTY_TASK: Final = "the task text is empty"

#: How long :meth:`ControlService.cancel` waits for the cancelled coroutine to unwind before the
#: route answers. The wait is what lets the route promise "the task has ended" (3.6 e wants the
#: terminal ``task.done`` on the bus), and it is a *bound* rather than a delay: a cancellation is
#: delivered at the task's next await, which is microseconds away in every normal case. A tool that
#: is stuck inside a COM call still returns immediately — its ``await`` is cancelled even though the
#: thread is not (see ``control/uia.py``).
CANCEL_SETTLE_SECONDS: Final = 2.0

#: How many vision requests one task may make (4.2 c). Six covers "the window I need, the dialog
#: that answered, the panel that opened, and a retry" three times over; a task that needs more is
#: looping on windows it cannot read, and every call uploads a screenshot to a paid endpoint. The
#: call after this ends the task with ``task.error {detail: "grounding budget exhausted"}`` plus a
#: ``budget`` row in the audit trail.
MAX_GROUNDING_CALLS: Final = 6

#: The exact ``task.error`` detail an exhausted grounding budget produces (4.2 c's contract).
GROUNDING_BUDGET_DETAIL: Final = "grounding budget exhausted"

#: How long this process must wait between two skill proposals (SP-7 node 4.1 e). A constant rather
#: than a setting: the trigger is a heuristic about noise, not a preference, and a knob for it would
#: invite tuning against one person's task cadence. Ten minutes means a session of "open the notes
#: app and save a file" produces at most one card, which is the point — a proposal worth reviewing
#: is rare, and a card after every task is a card nobody reads. Counted per **process**, from the
#: moment a proposal is *scheduled* (not finished), so a slow or failing generation cannot be
#: retried in a tight loop either.
PROPOSAL_COOLDOWN_S: Final = 600.0

#: What the model is told — and what ``task.error`` says — when a window cannot be observed and
#: there is no grounded fallback. It names UIA, because that is the mechanism that failed (4.1 d).
UIA_BLOCKER_DETAIL: Final = (
    "the accessibility tree of this window is unusable and vision grounding is switched off in "
    "Settings: UIA is the only observation source"
)

#: Why grounding cannot run, in the three cases ``/control/status`` has to distinguish.
GROUNDING_OFF_DETAIL: Final = "vision grounding is switched off in Settings"
GROUNDING_NO_CAPTURE_DETAIL: Final = (
    "vision grounding needs screen capture, which is switched off in Settings"
)
GROUNDING_NO_KEY_DETAIL: Final = (
    "vision grounding has no model: the opencode-go subscription key is not set"
)

#: The note attached to a grounded observation, so the model knows what the list is and how to act.
GROUNDED_NOTE: Final = (
    "these targets come from one grounded screenshot: click one with input.click_target(id)"
)


@dataclass(frozen=True, slots=True)
class GroundingStatus:
    """The vision fallback, as ``/control/status`` reports it (3.6 f, 4.2 e).

    ``calls`` is the process-wide number of vision requests actually made: the one number that says
    whether this feature is costing anything, read from the same route a person or a test already
    polls. ``detail`` is the reason ``available`` is false — switched off, no capture permission, no
    credentials, or a measured image rejection.
    """

    enabled: bool
    available: bool
    detail: str | None
    calls: int


@dataclass(frozen=True, slots=True)
class PlannerStatus:
    """Which model runs tasks. Always the ``chat`` slot: there is no ``control`` section (R-012)."""

    slot: Literal["chat"]
    model: str


@dataclass(frozen=True, slots=True)
class ControlStatus:
    """Everything ``GET /control/status`` reports, read fresh on every request."""

    available: bool
    enabled: bool
    detail: str | None
    pending: int
    uia: bool
    grounding: GroundingStatus
    planner: PlannerStatus
    steps_in_flight: int


@dataclass(frozen=True, slots=True)
class TaskAccepted:
    """The outcome of a start request: an id, or the reason there is none."""

    task_id: str | None
    detail: str | None


@dataclass(slots=True)
class _Running:
    """One task in flight: its coroutine and its cancel flag."""

    task: asyncio.Task[None]
    cancel: asyncio.Event


@dataclass(slots=True)
class GroundingState:
    """One grounded task: its goal, its spent attempts, and the targets it can click right now.

    ``targets`` is replaced by every successful grounding — ids are numbered per screenshot, so a
    list from two steps ago names boxes that may have moved. ``calls`` is the budget counter, and it
    counts *attempts*, not successes: a rejected answer cost a screenshot, and even a capture that
    failed cost the task the step it was trying to observe.
    """

    task: str = ""
    task_id: str = ""
    calls: int = 0
    targets: dict[int, ActionTarget] = field(default_factory=dict)


def uia_available() -> bool:
    """Whether this process can drive UIA at all — the ``uia`` field of ``/control/status``.

    Probed without importing the library: :func:`importlib.util.find_spec` only searches
    ``sys.path``, so asking the question never initialises COM in a sidecar that may never control
    anything. A Windows build with ``pywinauto`` installed is the shipped configuration
    (``UIA_BACKEND=pywinauto``, node 3.1); anything else reports false rather than pretending.
    """
    if sys.platform != "win32":
        return False
    try:
        return importlib.util.find_spec("pywinauto") is not None
    except (ImportError, ValueError):  # a broken install must not fail the status route
        return False


class ProposalGenerator(Protocol):
    """What the service needs from the skill proposer: one method, called off the task's path.

    A protocol rather than the concrete :class:`~allice_core.skills.proposer.SkillProposer`, for the
    same reason :class:`~allice_core.control.planner.ObservationPolicy` is one: the service must not
    gain a dependency on a module that imports a model stack, and a test must be able to hand in a
    proposer that *waits* — which is the only way to prove a slow generation cannot delay
    ``task.done`` (node 4.1 e).

    The return value is ``object`` because the service has nothing to do with it: node 4.2's card
    reads the proposal from disk, and the hand-off is fire-and-forget by design.
    """

    async def propose(self, transcript: Sequence[StepRecord], task_summary: str) -> object: ...


class ControlService:
    """Computer control as one collaborator: the switch, the gate, the tasks and their status.

    Args:
        settings: Zero-argument provider of the current document. Availability, every decision and
            every status field read it per call, so toggling a switch applies to the next request
            rather than to the next launch.
        bus: Where the gate announces ``permission.request``/``permission.resolved`` and where the
            planner announces ``task.*``; optional so a test can watch the gate directly. Without
            one a task cannot start (its progress would be invisible), which :meth:`start_task`
            reports as data.
        gate: An already-built gate (tests, and this class's own construction). When omitted one is
            built here from ``settings`` and ``bus``.
        audit: The trail the gate writes decision rows to and the planner its outcome rows;
            defaults to ``audit.jsonl`` in the data home, resolved per append.
        timeout: How long a confirmation waits. Overridable so a test can use milliseconds.
        model_provider: The production router, called as ``provider("chat")`` once per task. Tests
            inject one that returns a ``FunctionModel``; ``None`` means tasks cannot start.
        registry: The tools a task may call. Defaults to
            :func:`~allice_core.control.planner.default_registry`.
        vision_provider: Where the ``vision`` slot's model comes from, called once per grounding
            request. Defaults to the production route —
            ``build_model(ModelResolver().resolve("vision", settings))`` — read per call so a model
            change applies to the next request. Tests inject one that returns a ``FunctionModel``;
            nothing here downloads or loads a local model.
        proposer: Where a **successful** task is offered for skill generation (node 4.1 e).
            ``None`` — the default, and the only state the rest of the tree ships with — means
            self-improvement is simply off. When one is wired, a task that ends ``ok`` hands it a
            *copy* of its bounded transcript on a background task: the proposer cannot delay
            ``task.done`` (already published by the planner) or the task's own cleanup, and nothing
            it raises can reach the task. See :meth:`_propose` for the three trigger conditions.
    """

    def __init__(
        self,
        settings: SettingsProvider,
        *,
        bus: EventBus | None = None,
        gate: Gate | None = None,
        audit: AuditLog | None = None,
        timeout: float = CONFIRM_TIMEOUT_SECONDS,
        model_provider: ModelProvider | None = None,
        registry: Registry | None = None,
        vision_provider: Callable[[], RoutedModel] | None = None,
        proposer: ProposalGenerator | None = None,
    ) -> None:
        self._settings = settings
        self._bus = bus
        self._audit = audit if audit is not None else AuditLog()
        self._gate = (
            gate
            if gate is not None
            else Gate(settings, bus=bus, audit=self._audit, timeout=timeout)
        )
        self._model_provider = model_provider
        self._registry = registry if registry is not None else default_registry()
        self._vision_provider = vision_provider
        # requestId → the answer already given, oldest first (bounded by MAX_DECIDED).
        self._decided: dict[str, Confirmation] = {}
        # taskId → the running task (removed by the done callback, so it is also the in-flight set).
        self._running: dict[str, _Running] = {}
        # The same tasks as a set, exposed to the app for shutdown and tests.
        self._pending_tasks: set[asyncio.Task[None]] = set()
        # taskId → grounding state, for tasks started with the switch on (4.2).
        self._grounding: dict[str, GroundingState] = {}
        # A gateway that refuses images is a session-wide fact: once measured, every later attempt
        # would ask the same question and get the same 400/415/422 (4.1 c).
        self._grounding_rejection: str | None = None
        # The number of vision requests this process has made — the number 4.3 reads back.
        self._grounding_calls = 0
        # The skill proposer (node 4.1), or None: self-improvement is off unless it is wired.
        self._proposer = proposer
        # The proposal hand-offs in flight, kept so shutdown can cancel them and a test can await.
        self._proposal_tasks: set[asyncio.Task[None]] = set()
        # When the last proposal was *scheduled* (monotonic), for PROPOSAL_COOLDOWN_S.
        self._last_proposal_at: float | None = None
        self._closed = False

    # ------------------------------------------------------------------ availability

    @property
    def available(self) -> bool:
        """Whether control can be used right now: switched on and not shutting down."""
        return self._reason() is None

    @property
    def detail(self) -> str | None:
        """Why control is unavailable, when it is; ``None`` while it is available."""
        return self._reason()

    @property
    def closed(self) -> bool:
        """True once :meth:`aclose` has run (the lifespan's shutdown path)."""
        return self._closed

    # ------------------------------------------------------------------ the channel

    @property
    def gate(self) -> Gate:
        """The gate every control call asks (branch 3's planner, and the tests that prove it)."""
        return self._gate

    @property
    def registry(self) -> Registry:
        """The tools a task may call (read-only for callers; the planner dispatches through it)."""
        return self._registry

    @property
    def grounding_detail(self) -> str | None:
        """Why grounding cannot run, or ``None`` — including a measured image rejection (4.1 c).

        Session-wide on purpose: a gateway that answered 400/415/422 to an image part will answer
        the same to the next one, so the first measured rejection is what ``/control/status``
        reports until the process ends. A transient failure (a timeout, a 500) is *not* remembered
        here — it belongs to the attempt, and the next step may well succeed.
        """
        return self._grounding_reason()

    @property
    def grounding_calls(self) -> int:
        """How many vision requests this process has made so far (the number 4.3 reads back)."""
        return self._grounding_calls

    @property
    def pending(self) -> tuple[PendingRequest, ...]:
        """Every unanswered confirmation, oldest first; empty while control is unavailable.

        Insertion order is the contract: the confirm window shows the *oldest* request, so a queue
        that reordered would answer a different question than the one being asked.
        """
        if not self.available:
            return ()
        return self._gate.pending

    def resolve(self, request_id: str, decision: Confirmation) -> ResolveOutcome:
        """Answer one pending confirmation. The first answer wins; nothing raises.

        Returns what the route needs to pick a status code (see :data:`ResolveOutcome`) rather than
        a bare ``bool``, because "that id was never here" and "that id was already answered" are a
        404 and a 409 to the caller — and the gate, by design, reports both as ``False``.

        A request that timed out or was cancelled before a click cannot be answered: it is no longer
        in the pending map and was never answered, so it reads ``unknown``. That is deliberate — a
        late answer must not revive an action the gate has already concluded.
        """
        if not self.available:
            return "unavailable"
        if request_id in self._decided:
            return "decided"
        if not self._gate.resolve(request_id, decision):
            return "unknown"
        self._remember(request_id, decision)
        return "resolved"

    # ------------------------------------------------------------------ the tasks

    @property
    def in_flight(self) -> tuple[str, ...]:
        """The ids of the tasks running right now, oldest first."""
        return tuple(self._running)

    @property
    def pending_tasks(self) -> set[asyncio.Task[None]]:
        """The live task set, exposed as ``app.state.pending_tasks`` for shutdown and tests.

        Handed out rather than copied on purpose: the lifespan's ``finally`` and a test both need to
        see the *current* set, not a snapshot taken when the app was built. Callers must not mutate
        it — :meth:`aclose` and :meth:`cancel` are the only supported ways to stop a task.
        """
        return self._pending_tasks

    @property
    def proposal_tasks(self) -> set[asyncio.Task[None]]:
        """The live skill-proposal hand-offs, oldest first by creation.

        Separate from :attr:`pending_tasks` on purpose: a proposal is **not** a task. It starts
        after the task ended, it publishes nothing, and stopping the sidecar must not be reported
        as cancelling a person's work. A test that wants to wait for the proposal (rather than
        prove it does not block) gathers this set.
        """
        return self._proposal_tasks

    async def start_task(self, text: str) -> TaskAccepted:
        """Announce and start one task; never raises and never guesses.

        ``task.started`` is published **before** the coroutine is created, so it is on the bus
        before the first model request can happen (3.6 d) — and before this method returns, which is
        what makes that ordering observable from a test without racing the loop.

        Returns:
            The task id, or ``None`` with the reason: control switched off or shut down, no model
            provider wired, no bus to report progress on, or an empty task text. Callers answer 200
            with ``available: false`` rather than an error — a feature that cannot run is data.
        """
        if not self.available:
            return TaskAccepted(task_id=None, detail=self._reason())
        if self._model_provider is None:
            return TaskAccepted(task_id=None, detail=_NO_MODEL)
        if self._bus is None:
            return TaskAccepted(task_id=None, detail=_NO_BUS)
        cleaned = text.strip()
        if not cleaned:  # a body of spaces passes the route's length check and is still no task
            return TaskAccepted(task_id=None, detail=_EMPTY_TASK)
        task_id = uuid.uuid4().hex
        await self._bus.publish(TASK_STARTED, TaskStarted(taskId=task_id, text=cleaned))
        cancel = asyncio.Event()
        task = asyncio.create_task(
            self._run(task_id, cleaned, cancel),
            name=f"control-task-{task_id}",
        )
        self._running[task_id] = _Running(task=task, cancel=cancel)
        self._pending_tasks.add(task)
        task.add_done_callback(self._finished)
        return TaskAccepted(task_id=task_id, detail=None)

    async def cancel(self, task_id: str) -> bool:
        """Stop one running task; ``False`` when there is nothing by that id still running.

        Both signals are sent: the flag stops the *next* tool call even if it is already scheduled
        (3.6 e — a cancel between two calls must stop before the second dispatch), and the asyncio
        cancellation stops whatever the task is awaiting right now — a model request or a
        confirmation.

        The wait is what makes the route's answer truthful: when this returns ``True`` the task has
        ended (its terminal ``task.done {ok: false}`` was published by the planner) or the settle
        bound expired. It is bounded because a tool inside a thread cannot be interrupted from
        Python — the *await* is cancelled, the thread is abandoned, exactly as ``uia.py`` documents.
        """
        running = self._running.get(task_id)
        if running is None or running.task.done():
            return False
        running.cancel.set()
        running.task.cancel()
        await asyncio.wait({running.task}, timeout=CANCEL_SETTLE_SECONDS)
        return True

    # ------------------------------------------------------------------ the observation policy

    async def observe(
        self,
        observation: Observation,
        *,
        task_id: str = "",
        tool: str = "",
        step: int = 0,
    ) -> dict[str, object]:
        """The next observation the model may see: status, panel-safe summary, redacted data.

        ``data`` goes through :func:`~allice_core.control.redact.clip_value`, so a capture's PNG
        bytes become ``"<N bytes>"`` and a long stdout is clipped — the model never receives a
        megabyte of pixels as text, and a credential-shaped key is masked on the way out as well as
        on the way into the audit file.

        When the accessibility tree is unusable — or the read itself failed — the policy grounds the
        screen instead (4.2 a): one screenshot and one vision request, with the answer's boxes
        attached as ``targets`` so the model can click one by id. A locator that matched nothing
        (``target_missing``) is **not** one of those cases: it is handed back unchanged so the model
        can try another name. The three ways grounding can end are the three raises below;
        everything else is data.

        Raises:
            UiaUnusableError: there is no grounded fallback for this window (switched off, or the
                attempt produced nothing), so the task must stop instead of clicking a guess.
            GroundingBudgetExceeded: this task has spent :data:`MAX_GROUNDING_CALLS` requests.
        """
        payload: dict[str, object] = {
            "status": observation.status,
            "summary": observation.summary,
        }
        if observation.detail:
            payload["detail"] = observation.detail
        if observation.data:
            payload["data"] = clip_value(dict(observation.data))
        if not _needs_grounding(observation, tool):
            return payload

        payload["treeUnusable"] = True
        state = self._grounding.get(task_id)
        if state is None:
            # The task started with the switch off, so it has no ``input.click_target`` tool and no
            # budget: the honest answer is that this window cannot be observed at all (4.1 d).
            raise UiaUnusableError(UIA_BLOCKER_DETAIL)

        result = await self._ground(state, observation, task_id=task_id, tool=tool, step=step)
        if result.available and result.targets:
            payload["targets"] = result.payload()
            payload["note"] = GROUNDED_NOTE
            return payload
        raise UiaUnusableError(_blocked_detail(result))

    async def _ground(
        self,
        state: GroundingState,
        observation: Observation,
        *,
        task_id: str,
        tool: str,
        step: int,
    ) -> GroundingResult:
        """Capture the desktop and ask the vision slot once; record what that cost.

        The order is the budget first, then the capture, then the request: a spent budget must cost
        nothing (no screenshot, no upload), and the audit row it leaves says so. The row for a
        request that *was* made is written either way — a screenshot leaving the machine is an
        action, and the trail is where a person finds out it happened.
        """
        if state.calls >= MAX_GROUNDING_CALLS:
            self._audit.append(
                AuditRecord(
                    task_id=task_id,
                    tool=tool,
                    decision="budget",
                    step=step,
                    capabilities=(),
                    args={},
                    outcome="budget",
                    detail=GROUNDING_BUDGET_DETAIL,
                )
            )
            raise GroundingBudgetExceeded(GROUNDING_BUDGET_DETAIL)

        document = self._settings()
        if self._grounding_rejection is not None:
            # Measured already: asking again would spend a screenshot on a question the gateway has
            # answered for the session (4.1 c, "a second attempt is not made for that task").
            return GroundingResult(
                targets=[], available=False, detail=self._grounding_rejection, rejected=True
            )
        state.calls += 1
        self._grounding_calls += 1

        started = time.perf_counter()
        shot = await capture_screen(0)
        if shot.status != "ok":
            return await self._record(
                state,
                tool=tool,
                step=step,
                started=started,
                result=GroundingResult(
                    targets=[],
                    available=False,
                    detail=shot.detail or shot.summary or "the screen could not be captured",
                ),
            )

        png = shot.data.get("png")
        monitor = shot.data.get("monitor")
        if not isinstance(png, bytes) or not isinstance(monitor, dict):
            return await self._record(
                state,
                tool=tool,
                step=step,
                started=started,
                result=GroundingResult(
                    targets=[],
                    available=False,
                    detail="the capture produced no image to ground",
                ),
            )

        try:
            routed = await self._vision(document)
        except Exception as exc:  # no key, a broken catalog entry: data, like everything here
            logger.info("grounding could not build the vision model: %s", exc)
            return await self._record(
                state,
                tool=tool,
                step=step,
                started=started,
                result=GroundingResult(
                    targets=[],
                    available=False,
                    detail=redact_text(f"{type(exc).__name__}: {exc}"),
                ),
            )

        result = await grounding.describe(
            png,
            monitor_rect=cast("MonitorRect", monitor),
            hint=_hint(state.task, observation, tool),
            routed=routed,
        )
        return await self._record(
            state, tool=tool, step=step, started=started, result=result
        )

    async def _record(
        self,
        state: GroundingState,
        *,
        tool: str,
        step: int,
        started: float,
        result: GroundingResult,
    ) -> GroundingResult:
        """Keep the targets, remember a rejection, and write the row for the request."""
        state.targets = {target.id: target for target in result.targets}
        if result.rejected and result.detail:
            self._grounding_rejection = result.detail
        self._audit.append(
            AuditRecord(
                task_id=state.task_id,
                tool="grounding",
                decision="allow",
                step=step,
                capabilities=("screen.capture",),
                args={"tool": tool},
                outcome="ok" if result.available else "unavailable",
                detail=result.detail or f"{len(result.targets)} grounded target(s)",
                duration_ms=round((time.perf_counter() - started) * 1000.0, 1),
            )
        )
        return result

    async def _vision(self, document: Settings) -> RoutedModel:
        """The model for this request: the injected one, or the ``vision`` slot's own route.

        Built per request rather than cached, so changing the vision model in Settings applies to
        the next grounding call; ``build_model`` is the same factory the app uses, which is why its
        ``google``-style fallback (openai-completions, ``used_fallback``) is the path this feature
        actually runs on. The build happens on a worker thread because it constructs an HTTP client,
        and the task loop must not wait on that before it can be cancelled.
        """
        provider = self._vision_provider
        if provider is not None:
            return await asyncio.to_thread(provider)
        return await asyncio.to_thread(
            lambda: build_model(ModelResolver().resolve("vision", document))
        )

    def _grounded_registry(self, task_id: str) -> Registry:
        """A copy of the tool set with ``input.click_target`` bound to ``task_id``'s targets.

        A copy, not a mutation: the process's registry is shared by every task, and a tool that
        clicked the wrong task's ids would be a silent, dangerous bug. The specs are immutable, so
        registering the same objects in a new :class:`~allice_core.control.registry.Registry` is
        cheap.
        """

        def click(target_id: int) -> Awaitable[Observation]:
            return self._click_target(task_id, target_id)

        registry = Registry()
        registry.register_tools(self._registry.specs())
        registry.register(click_target_spec(click))
        return registry

    async def _click_target(self, task_id: str, target_id: int) -> Observation:
        """Click the centre of one grounded target, or say why that id is not clickable.

        The coordinates are the *denormalised* ones: the box came back from
        :func:`~allice_core.control.grounding.describe` in physical screen pixels, so the centre is
        arithmetic on those and nothing here rescales anything again.

        A box with no area is refused before the pointer moves. :func:`grounding.describe` already
        drops degenerate boxes, so this is the second of the two guards the input path needs: an
        empty rectangle must never become a click at the corner of the screen, which is what armed
        pyautogui's failsafe in the measured live run (node 5.1(b)).
        """
        state = self._grounding.get(task_id)
        target = state.targets.get(target_id) if state is not None else None
        if target is None:
            return Observation(
                status="error",
                summary=f"no grounded target {target_id}",
                detail=(
                    "this task has no grounded target with that id: use an id from the most recent "
                    "observation's `targets` list"
                ),
            )
        if target.w <= 0 or target.h <= 0:
            return Observation(
                status="error",
                summary=f"grounded target {target_id} has no clickable area",
                detail=(
                    f"grounded target {target_id} ({target.label!r}) is at ({target.x},{target.y}) "
                    f"with size {target.w}x{target.h}: nothing was clicked, because an empty box "
                    "cannot aim the pointer"
                ),
                data={
                    "target": target_id,
                    "label": target.label,
                    "x": target.x,
                    "y": target.y,
                    "w": target.w,
                    "h": target.h,
                    "clicked": False,
                },
            )
        return await input_layer.click_at(
            target.x + target.w // 2,
            target.y + target.h // 2,
        )

    def _grounding_reason(self) -> str | None:
        """The single answer to "why can grounding not run?", read from the document per call."""
        document = self._settings()
        if not document.permissions.grounding:
            return GROUNDING_OFF_DETAIL
        if self._grounding_rejection is not None:
            return self._grounding_rejection
        if not document.permissions.screen_capture:
            # A grounding call *is* a screenshot: with capture switched off, running it would make
            # that switch decorative — the same reasoning as R-011's separation of the two flags.
            return GROUNDING_NO_CAPTURE_DETAIL
        if self._vision_provider is None and not has_subscription_key():
            return GROUNDING_NO_KEY_DETAIL
        return None

    # ------------------------------------------------------------------ status

    def status(self) -> ControlStatus:
        """Everything ``/control/status`` reports, read from the document on this very call."""
        document: Settings = self._settings()
        permissions = document.permissions
        grounding_reason = self._grounding_reason()
        return ControlStatus(
            available=self.available,
            enabled=permissions.computer_control,
            detail=self.detail,
            pending=len(self.pending),
            uia=uia_available(),
            grounding=GroundingStatus(
                enabled=permissions.grounding,
                available=grounding_reason is None,
                detail=grounding_reason,
                calls=self._grounding_calls,
            ),
            planner=PlannerStatus(slot="chat", model=document.models.chat),
            steps_in_flight=len(self._running),
        )

    # ------------------------------------------------------------------ shutdown

    async def aclose(self) -> None:
        """Stop every task, resolve every waiter as ``cancelled`` and refuse further work.

        Idempotent, and it runs from the lifespan's ``finally``. Tasks go first: a task parked on a
        confirmation is unwound by its own cancellation (the gate records ``cancelled`` and
        announces ``permission.resolved``), and then :meth:`Gate.aclose` finds an empty queue. Both
        paths end the same way, so a quit cannot leave a person's confirm window open or a task
        holding the process for its 90 s timeout.
        """
        if self._closed:
            return
        self._closed = True
        for running in tuple(self._running.values()):
            running.cancel.set()
            running.task.cancel()
        if self._pending_tasks:
            await asyncio.gather(*tuple(self._pending_tasks), return_exceptions=True)
        # A proposal is a background write, not a person's work: it is cancelled and awaited so the
        # process does not exit mid-rename with a stray staging folder, and nothing it was doing can
        # be mistaken for a task that had to be stopped.
        for proposal in tuple(self._proposal_tasks):
            proposal.cancel()
        if self._proposal_tasks:
            await asyncio.gather(*tuple(self._proposal_tasks), return_exceptions=True)
        await self._gate.aclose()
        self._grounding.clear()

    # ------------------------------------------------------------------ internals

    async def _run(self, task_id: str, text: str, cancel: asyncio.Event) -> None:
        """One task: resolve the model, build its deps, and let the planner run it."""
        provider = self._model_provider
        bus = self._bus
        if provider is None or bus is None:  # pragma: no cover - start_task refuses these first
            return
        try:
            routed = provider("chat")
        except Exception as exc:
            # A missing key, a broken catalog entry: the task ends with the honest reason instead of
            # a coroutine that dies silently.
            logger.info("control task %s could not resolve its model: %s", task_id, exc)
            await bus.publish(TASK_ERROR, TaskError(taskId=task_id, detail=describe_failure(exc)))
            return
        # Grounding is decided for the whole task, at its start: the tool set it needs
        # (`input.click_target`) has to be registered before the agent exists, and a permission that
        # changed under a running task must not change what the model can call mid-plan (the next
        # task picks it up — R-005's rule for every other switch).
        registry = self._registry
        if self._settings().permissions.grounding:
            self._grounding[task_id] = GroundingState(task=text, task_id=task_id)
            registry = self._grounded_registry(task_id)
        deps = ControlDeps(
            task_id=task_id,
            registry=registry,
            audit=self._audit,
            bus=bus,
            settings=self._settings,
            cancel=cancel,
            steps=StepCounter(),
        )
        outcome = await run_task(deps, routed, text=text, gate=self._gate, service=self)
        if outcome is not None and outcome.ok:
            # The hand-off is last and it does not await: `task.done` is already on the bus (the
            # planner published it), so a proposer cannot delay it, delay the task's own cleanup, or
            # reach the terminal events with a failure of its own.
            self._propose(outcome.summary, list(deps.transcript))

    # ------------------------------------------------------------------ the proposal hand-off

    def _propose(self, task_summary: str, transcript: Sequence[StepRecord]) -> None:
        """Offer a finished, successful task to the proposer — if this process may propose now.

        Node 4.1 (e) names three conditions, and all three are here rather than inside the proposer
        because two of them are facts about *this process*:

        1. the task recorded at least :data:`~allice_core.skills.proposer.PROPOSAL_MIN_STEPS`
           steps: two steps is a click and a keystroke, not a procedure;
        2. no proposal was scheduled in the last :data:`PROPOSAL_COOLDOWN_S` seconds — the clock
           starts when the proposal is **scheduled**, so a failing generation is not retried at task
           cadence;
        3. (checked by the proposer, after generation) the generated name is not already a skill.

        Nothing here raises and nothing here awaits: the caller is the task coroutine, whose last
        act must be to return.
        """
        proposer = self._proposer
        if proposer is None:
            return
        if len(transcript) < PROPOSAL_MIN_STEPS:
            logger.debug(
                "no skill proposal for %r: %d step(s) recorded, below %d",
                task_summary,
                len(transcript),
                PROPOSAL_MIN_STEPS,
            )
            return
        now = time.monotonic()
        if (
            self._last_proposal_at is not None
            and now - self._last_proposal_at < PROPOSAL_COOLDOWN_S
        ):
            logger.debug(
                "no skill proposal for %r: one was scheduled less than %g s ago",
                task_summary,
                PROPOSAL_COOLDOWN_S,
            )
            return
        self._last_proposal_at = now
        task = asyncio.create_task(
            self._let_propose(proposer, task_summary, tuple(transcript)),
            name="control-skill-proposal",
        )
        self._proposal_tasks.add(task)
        task.add_done_callback(self._proposal_tasks.discard)

    async def _let_propose(
        self,
        proposer: ProposalGenerator,
        task_summary: str,
        transcript: tuple[StepRecord, ...],
    ) -> None:
        """Run one proposal and swallow everything: a background job may not surface anywhere.

        ``CancelledError`` is re-raised (a shutdown is a shutdown, and swallowing it would leave a
        task that looks finished); every other exception is a log line. A proposal that fails is a
        card that never appears — never a broken task panel and never a traceback in the sidecar's
        log without a name attached.
        """
        try:
            await proposer.propose(transcript, task_summary)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "the skill proposal for %r failed, and nothing was written: %s",
                task_summary,
                describe_failure(exc),
            )

    def _finished(self, task: asyncio.Task[None]) -> None:
        """Forget a finished task and surface a bug in it (the planner reports its own failures)."""
        self._pending_tasks.discard(task)
        for task_id, running in tuple(self._running.items()):
            if running.task is task:
                del self._running[task_id]
                # The target map dies with the task: nothing else may click it, and holding a
                # screenshot's boxes after the task is over would be a small memory of the screen.
                self._grounding.pop(task_id, None)
                break
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:  # pragma: no cover - run_task maps every failure it knows about
            logger.error("control task crashed: %s", error)

    def _reason(self) -> str | None:
        """The single answer to "why not?", shared by :attr:`available` and :attr:`detail`."""
        if self._closed:
            return _SHUT_DOWN
        if not self._settings().permissions.computer_control:
            return _SWITCHED_OFF
        return None

    def _remember(self, request_id: str, decision: Confirmation) -> None:
        """Record an answer so a repeat POST is a 409 instead of a 404.

        The gate pops a request the moment it concludes, so without this the second click would
        look like an id that never existed. Bounded: the oldest entry is dropped once the ledger is
        full, and an id that fell out simply reads ``unknown`` again.
        """
        self._decided[request_id] = decision
        while len(self._decided) > MAX_DECIDED:
            del self._decided[next(iter(self._decided))]


# ---------------------------------------------------------------------------- the policy's helpers
#
# Pure functions, so the three questions the policy asks are table-testable on their own: does this
# observation need grounding, what does the model get told when it cannot be had, and what context
# does the vision call carry.

#: How long the hint may be. It is prepended to a fixed prompt, so a long task text would spend the
#: request's context on instructions rather than on the question.
MAX_HINT_CHARS: Final = 300


def _needs_grounding(observation: Observation, tool: str) -> bool:
    """Whether this observation is one the model cannot act on (4.2 a).

    Two cases, both about the *accessibility tree* being read and found empty:

    * ``tree_unusable`` — the tree came back with fewer than three lines or no named control at all
      (``uia.uia_tree`` sets it), so there is nothing to click by name;
    * a failed read — ``uia.read_tree`` answering ``error``/``timeout`` means the window could not
      be read at all, which is the same problem one step earlier.

    A **missing target** is deliberately neither: a title or control that matched nothing is the
    model's own mistake, and the observation already tells it what was searched. Grounding on it
    would spend a screenshot (and, with grounding off, end the task) because a name was misspelled —
    the measured cause of the failed live Notepad run (node 5.1(a)).

    Deliberately keyed on the tool name, not on every ``status="error"``: a failed click or a
    PowerShell command that exits non-zero is a result the model reasons about, and grounding the
    screen for it would spend a request on a step that has nothing to do with vision.
    """
    if observation.target_missing:
        return False
    if observation.tree_unusable:
        return True
    return tool == "uia.read_tree" and observation.status in {"error", "timeout"}


def _blocked_detail(result: GroundingResult) -> str:
    """``task.error``'s detail when grounding was on but produced no targets.

    Both facts belong in the line: the tree was unusable *and* the fallback said why (a rejected
    image, a dead capture, an empty answer). Naming only the second would hide that the task stopped
    because nothing could observe the window.
    """
    reason = result.detail or "it produced no targets"
    return redact_text(
        f"the accessibility tree of this window is unusable and vision grounding could not "
        f"replace it ({reason}): UIA and grounding both failed to observe the window"
    )


def _hint(task: str, observation: Observation, tool: str) -> str:
    """What the vision call is told besides the fixed rules: the goal and the window it is about."""
    window = observation.data.get("window")
    parts = [f"the user's task is: {task.strip()[:MAX_HINT_CHARS]}"]
    if isinstance(window, str) and window.strip():
        parts.append(f"the window of interest is {window.strip()!r}")
    if tool:
        parts.append(f"the accessibility read that failed was {tool}")
    return "; ".join(parts)

