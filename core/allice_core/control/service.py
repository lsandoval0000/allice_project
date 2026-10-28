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

**The observation policy.** :meth:`observe` is what the planner shows the model after each step.
It is deliberately small: the status, the panel-safe summary and the (redacted, clipped) tool data —
plus, when the accessibility tree was unusable *and* vision grounding is switched on, a note saying
that the fallback is not available in this build rather than letting the model invent coordinates.
That is the seam branch 4 replaces with real grounded targets.
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import uuid
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias

from allice_core.agent import ModelProvider
from allice_core.config import Settings, SettingsProvider
from allice_core.control.audit import AuditLog
from allice_core.control.gate import (
    CONFIRM_TIMEOUT_SECONDS,
    Confirmation,
    Gate,
    PendingRequest,
)
from allice_core.control.planner import (
    ControlDeps,
    StepCounter,
    default_registry,
    describe_failure,
    run_task,
)
from allice_core.control.redact import clip_value
from allice_core.control.registry import Observation, Registry
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TASK_ERROR, TASK_STARTED, TaskError, TaskStarted

__all__ = [
    "MAX_DECIDED",
    "ControlService",
    "ControlStatus",
    "GroundingStatus",
    "PlannerStatus",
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

#: What ``GET /control/status`` says about vision grounding in this build. Branch 4 replaces this
#: with the honest runtime verdict (one vision-slot call per unusable tree, or the gateway's
#: rejection); until then the switch exists and the fallback does not, and the status says so
#: instead of reporting an availability nobody implemented.
_GROUNDING_DETAIL: Final = (
    "vision grounding is not available in this build: UIA is the only observation source"
)

#: What the model is told when the accessibility tree was unusable and grounding is switched on.
#: Branch 4 replaces this note with real targets; until then the honest answer is "no fallback",
#: which is what keeps the model from inventing coordinates.
_GROUNDING_NOTE: Final = (
    "the accessibility tree of this window is unusable and vision grounding is not available in "
    "this build; do not invent coordinates — report the blocker instead"
)


@dataclass(frozen=True, slots=True)
class GroundingStatus:
    """The vision fallback, as ``/control/status`` reports it (3.6 f)."""

    enabled: bool
    available: bool
    detail: str | None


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
        # requestId → the answer already given, oldest first (bounded by MAX_DECIDED).
        self._decided: dict[str, Confirmation] = {}
        # taskId → the running task (removed by the done callback, so it is also the in-flight set).
        self._running: dict[str, _Running] = {}
        # The same tasks as a set, exposed to the app for shutdown and tests.
        self._pending_tasks: set[asyncio.Task[None]] = set()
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

    def observe(self, observation: Observation) -> dict[str, object]:
        """The next observation the model may see: status, panel-safe summary, redacted data.

        ``data`` goes through :func:`~allice_core.control.redact.clip_value`, so a capture's PNG
        bytes become ``"<N bytes>"`` and a long stdout is clipped — the model never receives a
        megabyte of pixels as text, and a credential-shaped key is masked on the way out as well as
        on the way into the audit file.

        An unusable accessibility tree is where grounding would attach targets (node 4.2). With the
        fallback not built yet the model is told so explicitly when the switch is on, because the
        alternative — silence — invites a guessed coordinate.
        """
        payload: dict[str, object] = {
            "status": observation.status,
            "summary": observation.summary,
        }
        if observation.detail:
            payload["detail"] = observation.detail
        if observation.data:
            payload["data"] = clip_value(dict(observation.data))
        if observation.tree_unusable:
            payload["treeUnusable"] = True
            if self._settings().permissions.grounding:
                payload["note"] = _GROUNDING_NOTE
        return payload

    # ------------------------------------------------------------------ status

    def status(self) -> ControlStatus:
        """Everything ``/control/status`` reports, read from the document on this very call."""
        document: Settings = self._settings()
        permissions = document.permissions
        return ControlStatus(
            available=self.available,
            enabled=permissions.computer_control,
            detail=self.detail,
            pending=len(self.pending),
            uia=uia_available(),
            grounding=GroundingStatus(
                enabled=permissions.grounding,
                available=False,
                detail=_GROUNDING_DETAIL,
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
        await self._gate.aclose()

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
        deps = ControlDeps(
            task_id=task_id,
            registry=self._registry,
            audit=self._audit,
            bus=bus,
            settings=self._settings,
            cancel=cancel,
            steps=StepCounter(),
        )
        await run_task(deps, routed, text=text, gate=self._gate, service=self)

    def _finished(self, task: asyncio.Task[None]) -> None:
        """Forget a finished task and surface a bug in it (the planner reports its own failures)."""
        self._pending_tasks.discard(task)
        for task_id, running in tuple(self._running.items()):
            if running.task is task:
                del self._running[task_id]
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
