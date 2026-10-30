"""The tool registry and the permission gate — the two pieces branch 1 can prove without Windows.

Everything here is offline: the tools are fakes, the settings are documents built in the test, and
the only clock is ``asyncio``'s. That is the point of the branch — the registry, the policy and the
confirmation protocol are settled (and table-tested) before a single UIA call or confirm window
exists, so branch 2 can wire a surface to a contract that already holds.

The gate's audit rows are read back from a real file rather than a fake collaborator: "exactly one
row per decision" is a property of the bytes on disk, and a stub would let a double write through.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import cast

import pytest

from allice_core.config import Settings, SettingsProvider
from allice_core.control.audit import AuditLog
from allice_core.control.capabilities import ALL_CAPABILITIES, Capability
from allice_core.control.gate import AutoDeny, Gate, NeverConfirm, PendingRequest, policy_for
from allice_core.control.registry import (
    Observation,
    Registry,
    ToolSpec,
    control_tool,
    spec_of,
)
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import PERMISSION_REQUEST, PERMISSION_RESOLVED


async def _click(window: str, control: str) -> dict[str, str]:
    """The default fake tool: one UIA click, echoed back as its observation."""
    return {"clicked": f"{window}/{control}"}


def _settings(**permissions: bool) -> Settings:
    """A document with exactly the permission switches a case needs."""
    return Settings.model_validate({"permissions": permissions})


def _provider(**permissions: bool) -> SettingsProvider:
    """A settings provider: the gate reads a document per decision, never a captured value."""
    document = _settings(**permissions)
    return lambda: document


def _spec(
    *,
    name: str = "uia.click",
    capabilities: frozenset[Capability] = frozenset({"uia.act"}),
    irreversible: bool = False,
    destructive: bool = False,
    callable_: Callable[..., object] = _click,
) -> ToolSpec:
    return ToolSpec(
        name=name,
        description="Click a control",
        capabilities=capabilities,
        callable=callable_,
        irreversible=irreversible,
        destructive=destructive,
    )


def _rows(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def _await_pending(gate: Gate) -> PendingRequest:
    """Wait until the gate has a request parked, then return it (the loop has no other work)."""
    for _ in range(200):
        if gate.pending:
            return gate.pending[0]
        await asyncio.sleep(0.005)
    raise AssertionError("the gate never parked a request")


# --------------------------------------------------------------------------- 1.3 the registry


def test_a_spec_carries_its_capabilities_and_its_two_flags() -> None:
    spec = _spec(
        capabilities=frozenset({"uia.act", "uia.read"}),
        irreversible=True,
        destructive=False,
    )

    assert spec.name == "uia.click"
    assert spec.capabilities == frozenset({"uia.act", "uia.read"})
    assert spec.irreversible is True
    assert spec.destructive is False
    assert callable(spec.callable)


def test_the_capability_literal_is_closed_and_complete() -> None:
    assert frozenset(
        {
            "uia.read",
            "uia.act",
            "input.send",
            "screen.capture",
            "shell.run",
            "fs.read",
            "fs.write",
            "fs.delete",
            "proc.run",
        }
    ) == ALL_CAPABILITIES


@pytest.mark.parametrize("capability", sorted(ALL_CAPABILITIES))
def test_every_declared_capability_is_accepted(capability: Capability) -> None:
    registry = Registry()
    registry.register(_spec(capabilities=frozenset({capability})))

    assert registry.get("uia.click") is not None


@pytest.mark.parametrize(
    "bad",
    ["uia.write", "UIA.READ", "screen", "input.send ", "", "fs.delete;rm"],
)
def test_an_unknown_capability_is_rejected_when_the_tool_is_declared(bad: str) -> None:
    with pytest.raises(ValueError, match="unknown capabilit"):
        control_tool(name="bad.tool", description="d", capabilities=[bad])(lambda: "never")

    with pytest.raises(ValueError, match="unknown capabilit"):
        Registry().register(
            _spec(capabilities=cast(frozenset[Capability], frozenset({bad})))
        )


def test_a_tool_without_capabilities_cannot_be_declared_or_registered() -> None:
    # The gate decides from the capability set; an empty one would be a tool nobody gated.
    with pytest.raises(ValueError, match="no capabilities"):
        control_tool(name="bad.tool", description="d", capabilities=[])(lambda: "never")

    with pytest.raises(ValueError, match="no capabilities"):
        Registry().register(_spec(capabilities=frozenset()))


def test_registering_the_same_name_twice_raises() -> None:
    registry = Registry()
    registry.register(_spec())

    with pytest.raises(ValueError, match="already registered"):
        registry.register(_spec())


def test_specs_keep_their_declaration_order() -> None:
    registry = Registry()
    for name in ("uia.read_tree", "uia.click", "input.type_text"):
        registry.register(_spec(name=name))

    assert registry.names() == ("uia.read_tree", "uia.click", "input.type_text")
    assert [spec.name for spec in registry.specs()] == list(registry.names())
    assert "uia.click" in registry


async def test_dispatch_runs_a_tool_and_reports_an_ok_observation() -> None:
    registry = Registry()
    registry.register(_spec())

    observation = await registry.dispatch(
        "uia.click", {"window": "Notepad", "control": "Save"}
    )

    assert observation.status == "ok"
    assert observation.data == {"result": {"clicked": "Notepad/Save"}}
    assert observation.detail == ""


async def test_dispatch_accepts_the_spec_it_already_resolved() -> None:
    registry = Registry()
    spec = registry.register(_spec())

    assert (await registry.dispatch(spec, {"window": "a", "control": "b"})).status == "ok"


@pytest.mark.parametrize(
    "error",
    [TimeoutError("the window stopped answering"), ValueError("bad argument password=hunter2")],
)
async def test_a_failing_tool_becomes_an_error_observation_and_never_propagates(
    error: Exception,
) -> None:
    def boom() -> None:
        raise error

    registry = Registry()
    registry.register(_spec(callable_=boom))

    observation = await registry.dispatch("uia.click")

    assert observation.status == "error"
    assert type(error).__name__ in observation.detail
    assert "hunter2" not in observation.detail


async def test_dispatch_of_an_unknown_tool_is_an_error_observation() -> None:
    observation = await Registry().dispatch("does.not.exist")

    assert observation.status == "error"
    assert "unknown tool" in observation.summary
    assert "does.not.exist" in observation.detail


async def test_a_tool_that_builds_its_own_observation_keeps_it() -> None:
    def unavailable() -> Observation:
        return Observation(status="unavailable", summary="no display", detail="headless session")

    registry = Registry()
    registry.register(_spec(callable_=unavailable))

    observation = await registry.dispatch("uia.click")

    assert observation.status == "unavailable"
    assert observation.summary == "no display"


def test_control_tool_preserves_the_signature_that_becomes_the_model_schema() -> None:
    """This is what makes node 3.6's ``agent.tool(...)`` produce ``{window, control}``."""

    async def click(window: str, control: str) -> str:
        return control

    original = click
    decorated = control_tool(name="uia.click", description="d", capabilities=["uia.act"])(click)
    spec = spec_of(decorated)

    assert spec is not None
    assert getattr(spec.callable, "__wrapped__", None) is original
    assert spec.callable.__name__ == "click"
    # The followed signature is the original's; the raw one is the transparent wrapper. A schema
    # generator that ignored ``__wrapped__`` would see only ``*args, **kwargs``.
    assert inspect.signature(spec.callable) == inspect.signature(original)
    assert list(inspect.signature(spec.callable).parameters) == ["window", "control"]
    parameters = inspect.signature(spec.callable, follow_wrapped=False).parameters
    assert list(parameters) == ["args", "kwargs"]


def test_a_plain_function_has_no_spec() -> None:
    def plain() -> str:
        return "x"

    assert spec_of(plain) is None


# --------------------------------------------------------------------------- 1.5 the policy


@pytest.mark.parametrize(
    ("permissions", "capabilities", "irreversible", "destructive", "expected"),
    [
        # (1) the master switch beats everything, including an otherwise-allowed tool.
        ({"computerControl": False}, {"uia.act"}, False, False, "deny"),
        (
            {"computerControl": False, "screenCapture": True},
            {"screen.capture"},
            False,
            False,
            "deny",
        ),
        # (2) screen capture has its own switch.
        ({"computerControl": True}, {"screen.capture"}, False, False, "deny"),
        (
            {"computerControl": True, "screenCapture": True},
            {"screen.capture"},
            False,
            False,
            "allow",
        ),
        # (3) irreversibility always confirms, even with the destructive switch off.
        (
            {"computerControl": True, "destructiveAlwaysConfirm": False},
            {"fs.delete"},
            True,
            True,
            "confirm",
        ),
        # (4) destructive-but-reversible honours ❛destructiveAlwaysConfirm❜ (default true).
        ({"computerControl": True}, {"fs.write"}, False, True, "confirm"),
        (
            {"computerControl": True, "destructiveAlwaysConfirm": False},
            {"fs.write"},
            False,
            True,
            "allow",
        ),
        # (5) everything else runs.
        ({"computerControl": True}, {"uia.read"}, False, False, "allow"),
        ({"computerControl": True, "webcam": True}, {"input.send"}, False, False, "allow"),
    ],
)
def test_the_policy_table(
    permissions: dict[str, bool],
    capabilities: set[str],
    irreversible: bool,
    destructive: bool,
    expected: str,
) -> None:
    spec = _spec(
        capabilities=cast(frozenset[Capability], frozenset(capabilities)),
        irreversible=irreversible,
        destructive=destructive,
    )

    assert policy_for(spec, _settings(**permissions)) == expected


@pytest.mark.parametrize("capability", sorted(ALL_CAPABILITIES))
def test_computer_control_off_denies_every_capability(capability: Capability) -> None:
    spec = _spec(capabilities=frozenset({capability}))

    assert policy_for(spec, Settings()) == "deny"


# --------------------------------------------------------------------------- 1.5 the gate


async def test_the_pending_request_is_inserted_before_the_event_is_published(
    tmp_path: Path,
) -> None:
    bus = EventBus()
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        bus=bus,
        timeout=1.0,
    )

    with bus.subscribe() as queue:
        task = asyncio.create_task(
            gate.request(
                _spec(irreversible=True),
                task_id="task-1",
                summary="fs.delete hola.txt",
                args={"path": r"C:\Users\Luis\Desktop\hola.txt"},
            )
        )
        announced = await asyncio.wait_for(queue.get(), 1.0)

        # A consumer that fetches the pending list on receipt cannot miss the request.
        assert announced.name == PERMISSION_REQUEST
        request_id = announced.payload["requestId"]
        assert isinstance(request_id, str)
        assert [pending.requestId for pending in gate.pending] == [request_id]
        assert announced.payload["taskId"] == "task-1"
        assert announced.payload["tool"] == "uia.click"
        assert announced.payload["summary"] == "fs.delete hola.txt"
        assert announced.payload["capabilities"] == ["uia.act"]
        assert isinstance(announced.payload["expiresAt"], float)

        assert gate.resolve(request_id, "approved") is True
        assert await asyncio.wait_for(task, 1.0) is True

        concluded = await asyncio.wait_for(queue.get(), 1.0)
        assert concluded.name == PERMISSION_RESOLVED
        assert concluded.payload["requestId"] == request_id
        assert concluded.payload["decision"] == "approved"

    assert gate.pending == ()
    rows = _rows(tmp_path / "audit.jsonl")
    assert len(rows) == 1
    assert rows[0]["decision"] == "approved"
    # The audit keeps the path (accountability); the panel line above is what stays path-free.
    assert rows[0]["args"] == {"path": "C:\\Users\\Luis\\Desktop\\hola.txt"}


async def test_a_timeout_denies_and_writes_exactly_one_row(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    gate = Gate(_provider(computerControl=True), audit=AuditLog(path), timeout=0.05)

    started = time.perf_counter()
    allowed = await gate.request(_spec(irreversible=True), task_id="task-2", summary="fs.delete a")

    assert allowed is False
    assert time.perf_counter() - started < 1.0  # the 50 ms timeout, not the 90 s default
    assert gate.pending == ()
    rows = _rows(path)
    assert len(rows) == 1
    assert rows[0]["decision"] == "timeout"
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["taskId"] == "task-2"
    assert rows[0]["tool"] == "uia.click"
    assert rows[0]["capabilities"] == ["uia.act"]
    # SP-8 1.4: a timeout is the *person* not answering, and the row has to say so. Without the
    # sentence the row only repeats the summary, so "who failed?" is unknowable from the account —
    # which is what made the 60 s skill-run bound's `cancelled` row read like a skill failure.
    detail = cast(str, rows[0]["detail"])
    assert "without an answer" in detail
    assert "0.05 s" in detail


async def test_only_the_first_answer_wins(tmp_path: Path) -> None:
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        timeout=5.0,
    )
    task = asyncio.create_task(gate.request(_spec(), task_id="task-3", summary="uia.click"))
    pending = await _await_pending(gate)

    assert gate.resolve(pending.requestId, "approved") is True
    assert gate.resolve(pending.requestId, "denied") is False
    assert gate.resolve("not-a-request", "denied") is False
    assert await task is True

    rows = _rows(tmp_path / "audit.jsonl")
    assert [row["decision"] for row in rows] == ["approved"]


async def test_an_expired_request_cannot_be_answered_late(tmp_path: Path) -> None:
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        timeout=0.05,
    )
    task = asyncio.create_task(gate.request(_spec(), task_id="task-4", summary="uia.click"))
    pending = await _await_pending(gate)

    assert await task is False
    assert gate.resolve(pending.requestId, "approved") is False


async def test_never_confirm_lets_a_request_time_out(tmp_path: Path) -> None:
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        resolver=NeverConfirm(),
        timeout=0.05,
    )

    assert await gate.request(_spec(irreversible=True), task_id="t", summary="fs.delete a") is False
    assert _rows(tmp_path / "audit.jsonl")[0]["decision"] == "timeout"


async def test_auto_deny_answers_without_waiting_for_the_timeout(tmp_path: Path) -> None:
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        resolver=AutoDeny(),
        timeout=30.0,
    )

    started = time.perf_counter()
    allowed = await gate.request(_spec(irreversible=True), task_id="t", summary="fs.delete a")

    assert allowed is False
    assert time.perf_counter() - started < 1.0
    rows = _rows(tmp_path / "audit.jsonl")
    assert [row["decision"] for row in rows] == ["denied"]


async def test_a_denied_capability_never_reaches_dispatch(tmp_path: Path) -> None:
    calls: list[str] = []

    def spy() -> str:
        calls.append("ran")
        return "ran"

    registry = Registry()
    registry.register(_spec(callable_=spy))
    spec = registry.specs()[0]
    gate = Gate(lambda: Settings(), audit=AuditLog(tmp_path / "audit.jsonl"), timeout=1.0)

    allowed = await gate.allow(
        spec, task_id="task-5", args={"window": "Notepad", "control": "Save"}
    )
    if allowed:  # pragma: no cover - the assertion below is the point
        await registry.dispatch(spec)

    assert allowed is False
    assert calls == []
    rows = _rows(tmp_path / "audit.jsonl")
    assert len(rows) == 1
    assert rows[0]["decision"] == "denied"
    assert rows[0]["outcome"] == "denied"
    assert "switched off" in str(rows[0]["detail"])


async def test_an_allowed_action_writes_one_row_with_the_panel_line(tmp_path: Path) -> None:
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        timeout=1.0,
    )

    allowed = await gate.allow(
        _spec(),
        task_id="task-6",
        args={"window": "Notepad", "control": "Save", "password": "hunter2"},
        step=4,
    )

    assert allowed is True
    rows = _rows(tmp_path / "audit.jsonl")
    assert len(rows) == 1
    assert rows[0]["decision"] == "allow"
    assert rows[0]["outcome"] == "allowed"
    assert rows[0]["step"] == 4
    # The summary is the panel-safe line, and the audit args are redacted — never the raw call.
    assert rows[0]["detail"] == "uia.click window=Notepad control=Save"
    assert rows[0]["args"] == {
        "window": "Notepad",
        "control": "Save",
        "password": "[redacted]",
    }


async def test_allow_asks_first_when_the_policy_says_confirm(tmp_path: Path) -> None:
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        timeout=1.0,
    )
    task = asyncio.create_task(
        gate.allow(
            _spec(irreversible=True),
            task_id="task-7",
            summary="fs.delete hola.txt",
            args={"path": "hola.txt"},
        )
    )
    pending = await _await_pending(gate)

    assert pending.irreversible is True
    assert gate.resolve(pending.requestId, "denied") is True
    assert await task is False

    rows = _rows(tmp_path / "audit.jsonl")
    assert [row["decision"] for row in rows] == ["denied"]


async def test_aclose_resolves_every_waiter_as_cancelled(tmp_path: Path) -> None:
    bus = EventBus()
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        bus=bus,
        timeout=30.0,
    )

    with bus.subscribe() as queue:
        task = asyncio.create_task(gate.request(_spec(), task_id="task-8", summary="uia.click"))
        announced = await asyncio.wait_for(queue.get(), 1.0)
        assert announced.name == PERMISSION_REQUEST

        await gate.aclose()

        assert await asyncio.wait_for(task, 1.0) is False
        concluded = await asyncio.wait_for(queue.get(), 1.0)
        assert concluded.name == PERMISSION_RESOLVED
        assert concluded.payload["decision"] == "cancelled"

    assert gate.pending == ()
    rows = _rows(tmp_path / "audit.jsonl")
    assert [row["decision"] for row in rows] == ["cancelled"]
    assert rows[0]["outcome"] == "cancelled"


async def test_a_cancelled_request_is_recorded_as_cancelled(tmp_path: Path) -> None:
    """A task cancelled mid-confirmation must still leave a row rather than a silent gap."""
    gate = Gate(
        _provider(computerControl=True),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        timeout=30.0,
    )
    task = asyncio.create_task(gate.request(_spec(), task_id="task-9", summary="uia.click"))
    await _await_pending(gate)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    rows = _rows(tmp_path / "audit.jsonl")
    assert [row["decision"] for row in rows] == ["cancelled"]
    assert gate.pending == ()


async def test_the_gate_reads_the_settings_on_every_decision(tmp_path: Path) -> None:
    """A switch change applies to the next call, not the next launch (node 3.6's contract)."""
    document = {"permissions": {"computerControl": False}}
    gate = Gate(
        lambda: Settings.model_validate(document),
        audit=AuditLog(tmp_path / "audit.jsonl"),
        timeout=1.0,
    )
    spec = _spec()

    assert await gate.allow(spec, task_id="t", summary="uia.click") is False

    document["permissions"]["computerControl"] = True
    assert await gate.allow(spec, task_id="t", summary="uia.click") is True

    decisions = [row["decision"] for row in _rows(tmp_path / "audit.jsonl")]
    assert decisions == ["denied", "allow"]


def test_the_gate_honours_but_does_not_invent_a_default_timeout() -> None:
    from allice_core.control.gate import CONFIRM_TIMEOUT_SECONDS

    assert CONFIRM_TIMEOUT_SECONDS == 90.0
    assert Gate(Settings).timeout == CONFIRM_TIMEOUT_SECONDS


def test_the_pending_payload_is_json_ready() -> None:
    pending = PendingRequest(
        requestId="r1",
        taskId="t1",
        tool="fs.delete",
        summary="fs.delete hola.txt",
        capabilities=("fs.delete",),
        irreversible=True,
        createdAt=1.0,
        expiresAt=91.0,
    )

    payload = pending.payload()

    assert payload["capabilities"] == ["fs.delete"]
    assert json.dumps(payload)  # no sets, no datetimes: it can go on the wire as-is
    assert isinstance(payload, Mapping)
