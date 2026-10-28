"""``ControlService``: the one object every control surface talks to.

Three responsibilities, all of them the confirmation channel's (node 2.1):

* **Availability.** ``permissions.computerControl`` is read *per request* — never captured at boot —
  and a shut-down process is not available either. :attr:`available` and :attr:`detail` are data,
  not errors: the read routes answer 200 with ``available: false`` and the reason, the way
  ``/memory/*`` does.
* **The pending confirmations.** :attr:`pending` is the queue a surface draws, oldest first, and
  :meth:`resolve` is the single place a person's answer enters this process. The answer arrives over
  HTTP, because the bus is fan-out with no reply channel.
* **The shutdown.** :meth:`aclose` resolves every waiter as ``cancelled``, so quitting never leaves
  a task parked on a 90 s confirmation.

The :class:`~allice_core.control.gate.Gate` already owns policy, waiting, the timeout and the audit
row; this object owns the *channel* around it — which answers a duplicate click with "already
decided" instead of "unknown request", and which turns a master switch that is off into
``available: false`` rather than an exception. Branch 3 adds the planner (start/cancel/run) to this
same object, which is why the gate lives here and not in the routes.
"""

from __future__ import annotations

from typing import Final, Literal, TypeAlias

from allice_core.config import SettingsProvider
from allice_core.control.audit import AuditLog
from allice_core.control.gate import (
    CONFIRM_TIMEOUT_SECONDS,
    Confirmation,
    Gate,
    PendingRequest,
)
from allice_core.ipc.bus import EventBus

__all__ = [
    "MAX_DECIDED",
    "ControlService",
    "ResolveOutcome",
]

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


class ControlService:
    """Computer control as one collaborator: the settings switch, the gate and its pending queue.

    Args:
        settings: Zero-argument provider of the current document. Availability and every decision
            read it per call, so toggling the switch applies to the next request rather than to the
            next launch.
        bus: Where the gate announces ``permission.request``/``permission.resolved``; optional so a
            test can watch the gate directly.
        gate: An already-built gate (tests, and branch 3's wiring). When omitted one is built here
            from ``settings`` and ``bus``.
        audit: The trail the gate writes decision rows to; defaults to ``audit.jsonl`` in the data
            home, resolved per append.
        timeout: How long a confirmation waits. Overridable so a test can use milliseconds.
    """

    def __init__(
        self,
        settings: SettingsProvider,
        *,
        bus: EventBus | None = None,
        gate: Gate | None = None,
        audit: AuditLog | None = None,
        timeout: float = CONFIRM_TIMEOUT_SECONDS,
    ) -> None:
        self._settings = settings
        self._gate = (
            gate if gate is not None else Gate(settings, bus=bus, audit=audit, timeout=timeout)
        )
        # requestId → the answer already given, oldest first (bounded by MAX_DECIDED).
        self._decided: dict[str, Confirmation] = {}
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

    # ------------------------------------------------------------------ shutdown

    async def aclose(self) -> None:
        """Resolve every waiter as ``cancelled`` and refuse further work. Idempotent.

        Runs from the lifespan's ``finally``: each parked task gets a deny, ``permission.resolved``
        with ``decision="cancelled"`` and one audit row (both written by the gate), so quitting does
        not leave a person's window open on a request that no longer exists.
        """
        if self._closed:
            return
        self._closed = True
        await self._gate.aclose()

    # ------------------------------------------------------------------ internals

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
