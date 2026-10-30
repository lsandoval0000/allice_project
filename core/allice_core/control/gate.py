"""The permission gate: policy, pending confirmations, and a timeout that denies.

One question per control call — *may this run?* — answered in three steps, in this order:

1. **Policy** (:func:`policy_for`), pure and table-tested. The off-switches come first, so a
   capability the user switched off is refused no matter how the tool is classified; then
   irreversibility, which always confirms and cannot be switched off; then the
   ``destructiveAlwaysConfirm`` toggle, which only ever covers destructive-but-reversible actions.
2. **Confirmation** (:meth:`Gate.request`), when the policy says so. The request is inserted into
   the pending map *before* ``permission.request`` is published, so a UI that reacts to the event
   by fetching ``GET /control/pending`` cannot arrive early. The answer itself is an HTTP POST —
   the bus is fan-out with no reply channel — which is why :meth:`Gate.resolve` exists: it is the
   one place a decision enters this process.
3. **The timeout is a deny.** ``CONFIRM_TIMEOUT_SECONDS`` bounds the wait, an unanswered request
   is recorded as ``timeout`` and reported as a deny, and a late answer for it returns ``False``
   instead of reviving a dead action.

Branch 1 ships two resolvers that need no UI — :class:`NeverConfirm` (let it time out) and
:class:`AutoDeny` (answer no immediately) — because the gate has to be provable before there is a
window to click. The HTTP-backed resolver arrives with the confirmation channel (node 2.1).

**Not thread-safe, by design.** The pending map and the futures are only ever touched from the
event loop; the ``dict`` and ``asyncio.Future`` machinery is not made to pretend otherwise.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TypeAlias

from allice_core.config import Settings, SettingsProvider
from allice_core.control.audit import AuditLog, AuditRecord
from allice_core.control.redact import task_summary
from allice_core.control.registry import ToolSpec
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    PERMISSION_REQUEST,
    PERMISSION_RESOLVED,
    PermissionDecision,
    PermissionRequest,
    PermissionResolved,
)

__all__ = [
    "CONFIRM_TIMEOUT_SECONDS",
    "AutoDeny",
    "Decision",
    "Gate",
    "NeverConfirm",
    "PendingRequest",
    "PermissionResolver",
    "policy_for",
]

logger = logging.getLogger(__name__)

#: How long a confirmation waits for a person (node 1.5; R-005 raised it from the draft's 30 s
#: because the summary has to be read). A timeout is a deny, audited as ``timeout``.
CONFIRM_TIMEOUT_SECONDS: Final = 90.0

#: ``allow`` runs now, ``confirm`` asks first, ``deny`` refuses.
Decision: TypeAlias = Literal["allow", "confirm", "deny"]

#: The two answers a person can give. A timeout and a cancellation are not answers; they are
#: decisions the gate makes for the person.
Confirmation: TypeAlias = Literal["approved", "denied"]

#: The outcome each decision writes to the audit trail.
_OUTCOME: Final[dict[str, str]] = {
    "allow": "allowed",
    "approved": "allowed",
    "denied": "denied",
    "timeout": "denied",
    "cancelled": "cancelled",
}


@dataclass(frozen=True, slots=True)
class PendingRequest:
    """One confirmation the user has been asked for and has not answered yet."""

    requestId: str
    taskId: str
    tool: str
    summary: str
    capabilities: tuple[str, ...]
    irreversible: bool
    createdAt: float
    expiresAt: float

    def payload(self) -> PermissionRequest:
        """The wire form: what ``GET /control/pending`` serves and the bus announces."""
        return PermissionRequest(
            requestId=self.requestId,
            taskId=self.taskId,
            tool=self.tool,
            summary=self.summary,
            capabilities=list(self.capabilities),
            expiresAt=self.expiresAt,
        )


class PermissionResolver(Protocol):
    """A decision source for :class:`Gate`, so a confirmation needs no UI to be testable.

    Returning ``None`` means "no opinion": the gate keeps waiting and the timeout applies.
    """

    async def decide(self, pending: PendingRequest) -> Decision | None: ...


class NeverConfirm:
    """Answer nothing: every request waits out its timeout and is denied.

    The honest default when no confirmation surface exists — a task cannot be approved by accident.
    """

    async def decide(self, pending: PendingRequest) -> Decision | None:
        return None


class AutoDeny:
    """Answer no immediately, without waiting for the timeout.

    For a session that should keep running without a person in front of it: the task gets a fast
    denial it can re-plan around instead of a 90 s park.
    """

    async def decide(self, pending: PendingRequest) -> Decision | None:
        return "deny"


@dataclass(slots=True)
class _Open:
    """A pending request plus the future its awaiting caller is parked on."""

    pending: PendingRequest
    future: asyncio.Future[bool]
    step: int


def policy_for(spec: ToolSpec, settings: Settings) -> Decision:
    """Decide whether ``spec`` may run under ``settings``, without asking anybody.

    The order is the contract (node 1.5 a, R-011):

    1. ``permissions.computerControl`` off ⇒ ``deny`` for every capability, whatever else says.
    2. ``screen.capture`` with ``permissions.screenCapture`` off ⇒ ``deny``.
    3. ``irreversible`` ⇒ ``confirm``, always, even with ``destructiveAlwaysConfirm`` off.
    4. ``destructive`` ⇒ ``confirm`` while ``destructiveAlwaysConfirm`` is on (the default).
    5. Otherwise ⇒ ``allow``.
    """
    if not settings.permissions.computer_control:
        return "deny"
    if "screen.capture" in spec.capabilities and not settings.permissions.screen_capture:
        return "deny"
    if spec.irreversible:
        return "confirm"
    if spec.destructive and settings.permissions.destructive_always_confirm:
        return "confirm"
    return "allow"


class Gate:
    """Decides, asks, waits and records — once per control call.

    Args:
        settings: Zero-argument provider of the current document, so a switch change applies to the
            next decision rather than to the next launch.
        audit: The trail to write decision rows to; a default one points at the data home.
        bus: Where ``permission.request``/``permission.resolved`` are published. Optional: with no
            bus the gate still decides (branch 1 has no UI to tell).
        resolver: An automatic decision source; ``None`` means every confirmation waits for
            :meth:`resolve` or the timeout.
        timeout: How long a confirmation waits. Overridable so a test can use 50 ms.
    """

    def __init__(
        self,
        settings: SettingsProvider,
        *,
        audit: AuditLog | None = None,
        bus: EventBus | None = None,
        resolver: PermissionResolver | None = None,
        timeout: float = CONFIRM_TIMEOUT_SECONDS,
    ) -> None:
        self._settings = settings
        self._audit = audit if audit is not None else AuditLog()
        self._bus = bus
        self._resolver = resolver
        self._timeout = timeout
        self._requests: dict[str, _Open] = {}

    @property
    def timeout(self) -> float:
        """Seconds a confirmation waits before it is denied."""
        return self._timeout

    @property
    def pending(self) -> tuple[PendingRequest, ...]:
        """Every request still waiting for an answer, oldest first (insertion order).

        A request whose future already carries an answer is **not** pending, even during the
        handful of event-loop turns before its waiter runs its ``finally`` and pops the entry:
        :meth:`resolve` sets the result synchronously, so ``GET /control/pending`` must stop
        offering a question the moment it has been answered (SP-8 1.4). Filtering here changes
        only the view; :meth:`resolve`'s first-answer-wins semantics and the waiter's single
        audit row/``permission.resolved`` publication are untouched.
        """
        return tuple(
            open_request.pending
            for open_request in self._requests.values()
            if not open_request.future.done()
        )

    async def allow(
        self,
        spec: ToolSpec,
        *,
        task_id: str,
        summary: str | None = None,
        args: Mapping[str, object] | None = None,
        step: int = 0,
    ) -> bool:
        """The whole decision for one call: policy, then confirmation when it is required.

        Returns whether the tool may run. Exactly one audit row is written here for the paths this
        method decides (``allow``/``denied``); a confirmation's row is written by :meth:`request`
        once the person has answered. The call's *outcome* is a separate row written by the caller
        after dispatch, which is why ``outcome`` here says only whether the action was allowed.
        """
        decision = policy_for(spec, self._settings())
        line = summary if summary is not None else task_summary(spec.name, args)
        if decision == "allow":
            self._record(spec, task_id=task_id, step=step, decision="allow", detail=line, args=args)
            return True
        if decision == "deny":
            self._record(
                spec,
                task_id=task_id,
                step=step,
                decision="denied",
                detail=f"{line} — refused: the capability is switched off in Settings",
                args=args,
            )
            return False
        return await self.request(spec, task_id=task_id, summary=line, args=args, step=step)

    async def request(
        self,
        spec: ToolSpec,
        *,
        task_id: str,
        summary: str | None = None,
        args: Mapping[str, object] | None = None,
        step: int = 0,
    ) -> bool:
        """Ask for a confirmation and wait for it; a timeout, a cancel or a denial is ``False``.

        The pending entry is inserted **before** the event is published (so a consumer that fetches
        the pending list on receipt cannot miss it), and the wait is shielded so a timeout does not
        destroy a future a late answer would have resolved — that late answer simply finds no entry
        and is refused by :meth:`resolve`.
        """
        loop = asyncio.get_running_loop()
        now = time.time()
        line = summary if summary is not None else task_summary(spec.name, args)
        pending = PendingRequest(
            requestId=uuid.uuid4().hex,
            taskId=task_id,
            tool=spec.name,
            summary=line,
            capabilities=tuple(sorted(spec.capabilities)),
            irreversible=spec.irreversible,
            createdAt=now,
            expiresAt=now + self._timeout,
        )
        open_request = _Open(pending=pending, future=loop.create_future(), step=step)
        self._requests[pending.requestId] = open_request
        if self._bus is not None:
            await self._bus.publish(PERMISSION_REQUEST, pending.payload())

        consult = (
            asyncio.create_task(self._consult(open_request), name=f"permission-{pending.requestId}")
            if self._resolver is not None
            else None
        )
        decision: PermissionDecision = "denied"
        try:
            try:
                approved = await asyncio.wait_for(
                    asyncio.shield(open_request.future), self._timeout
                )
                decision = "approved" if approved else "denied"
            except TimeoutError:
                decision = "timeout"
            except asyncio.CancelledError:
                # The task is being cancelled: record it, then keep unwinding.
                decision = "cancelled"
                raise
        finally:
            if consult is not None:
                # Never awaited: an awaiting task would swallow our own cancellation. The callback
                # below consumes whatever the resolver eventually raised.
                consult.add_done_callback(_silence)
                consult.cancel()
            claimed = self._requests.pop(pending.requestId, None)
            if claimed is not None:
                await self._conclude(claimed.pending, claimed.step, decision, args)
        return decision == "approved"

    def resolve(self, request_id: str, decision: Confirmation) -> bool:
        """Answer one pending request. The first answer wins and returns ``True``.

        A second answer, an unknown id and an expired (timed-out or cancelled) request all return
        ``False`` without changing anything — which is what makes a duplicated POST a 409 in the
        route layer rather than a second decision.
        """
        if decision not in ("approved", "denied"):
            raise ValueError(f"an answer must be 'approved' or 'denied', not {decision!r}")
        open_request = self._requests.get(request_id)
        if open_request is None or open_request.future.done():
            return False
        open_request.future.set_result(decision == "approved")
        return True

    async def aclose(self) -> None:
        """Cancel every pending request so shutdown cannot leave a task parked for 90 s.

        Each waiter is resolved as a deny, its row is written with ``decision="cancelled"`` and
        ``permission.resolved`` is published for it. The awaiting :meth:`request` finds its entry
        already claimed and does not write a second row.
        """
        for request_id in tuple(self._requests):
            claimed = self._requests.pop(request_id, None)
            if claimed is None:  # pragma: no cover - the loop is the only writer
                continue
            if not claimed.future.done():
                claimed.future.set_result(False)
            await self._conclude(claimed.pending, claimed.step, "cancelled", None)

    async def _consult(self, open_request: _Open) -> None:
        """Let the injected resolver answer, if it has an opinion."""
        resolver = self._resolver
        if resolver is None:  # pragma: no cover - created only when a resolver exists
            return
        try:
            decision = await resolver.decide(open_request.pending)
        except Exception:  # a broken resolver must not wedge the request
            logger.warning("the permission resolver failed; waiting for the timeout", exc_info=True)
            return
        if decision is None:
            return
        self.resolve(
            open_request.pending.requestId,
            "approved" if decision == "allow" else "denied",
        )

    async def _conclude(
        self,
        pending: PendingRequest,
        step: int,
        decision: PermissionDecision,
        args: Mapping[str, object] | None,
    ) -> None:
        """Write the one row for ``decision`` and announce the resolution.

        The summary is the *question*; when the gate, rather than a person, concluded it, the row
        also says **who did not answer** — a bare ``timeout`` beside a task summary cannot tell a
        skill that overran from a confirmation nobody answered (SP-8 1.4 (2): the 60 s run bound
        used to expire first, so the row said ``cancelled`` and the panel blamed the skill).
        """
        detail = pending.summary
        if decision == "timeout":
            detail = (
                f"{pending.summary} — no answer arrived within {self._timeout:g} s, "
                "so the confirmation expired without an answer"
            )
        elif decision == "cancelled":
            detail = (
                f"{pending.summary} — the run was cancelled before the confirmation was answered"
            )
        self._write(
            task_id=pending.taskId,
            step=step,
            tool=pending.tool,
            capabilities=pending.capabilities,
            decision=decision,
            outcome=_OUTCOME.get(decision, "denied"),
            detail=detail,
            args=args,
        )
        if self._bus is not None:
            await self._bus.publish(
                PERMISSION_RESOLVED,
                PermissionResolved(
                    requestId=pending.requestId,
                    taskId=pending.taskId,
                    decision=decision,
                ),
            )

    def _record(
        self,
        spec: ToolSpec,
        *,
        task_id: str,
        step: int,
        decision: str,
        detail: str,
        args: Mapping[str, object] | None,
    ) -> None:
        self._write(
            task_id=task_id,
            step=step,
            tool=spec.name,
            capabilities=tuple(sorted(spec.capabilities)),
            decision=decision,
            outcome=_OUTCOME.get(decision, "denied"),
            detail=detail,
            args=args,
        )

    def _write(
        self,
        *,
        task_id: str,
        step: int,
        tool: str,
        capabilities: tuple[str, ...],
        decision: str,
        outcome: str,
        detail: str,
        args: Mapping[str, object] | None,
    ) -> None:
        self._audit.append(
            AuditRecord(
                task_id=task_id,
                tool=tool,
                decision=decision,
                step=step,
                capabilities=capabilities,
                args=args or {},
                outcome=outcome,
                detail=detail,
            )
        )


def _silence(task: asyncio.Task[None]) -> None:
    """Retrieve a resolver task's exception so a cancelled consult cannot warn at GC."""
    if task.cancelled():
        return
    task.exception()
