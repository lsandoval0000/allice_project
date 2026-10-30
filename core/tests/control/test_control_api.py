"""Node 2.1 (a)-(f): the confirmation channel over ASGI, end to end.

No window, no model, no network: the app is built with voice off and memory off, and the control
service is either injected (the round trip) or built by ``create_app`` (construction and shutdown).
The audit trail is a real file in the test's own data home, because "the row says approved" is a
property of the bytes on disk rather than of a mock.

The round trip is the point of the file: subscribe to the bus *before* the request starts, read the
published ``permission.request``, answer it with the same HTTP call the confirm page makes, and let
a coroutine that was actually parked inside ``Gate.request`` return ``True``. If the bus event, the
pending map, the POST and the awaiting task ever disagreed, that test is what fails.
"""

from __future__ import annotations

import asyncio
import json
from typing import get_args, get_type_hints

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

from allice_core.app import create_app
from allice_core.config import Settings, SettingsProvider
from allice_core.control.audit import audit_path
from allice_core.control.gate import CONFIRM_TIMEOUT_SECONDS
from allice_core.control.registry import ToolSpec
from allice_core.control.service import ControlService
from allice_core.ipc import events
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    EVENT_NAMES,
    PERMISSION_REQUEST,
    PERMISSION_RESOLVED,
    PermissionDecision,
    PermissionRequest,
    PermissionResolved,
    TaskDone,
    TaskError,
    TaskStarted,
    TaskStep,
    TaskStepStatus,
)

#: The three routes node 2.1 adds, with the verb each one must answer.
CONTROL_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("/control/status", "GET"),
        ("/control/pending", "GET"),
        ("/control/requests/{request_id}", "POST"),
    }
)


async def _delete(path: str) -> dict[str, str]:
    """A stand-in tool: the gate never dispatches in these tests, it only decides."""
    return {"deleted": path}


def _delete_spec() -> ToolSpec:
    """An irreversible tool: the policy says ``confirm`` under every switch setting."""
    return ToolSpec(
        name="fs.delete",
        description="Delete a file",
        capabilities=frozenset({"fs.delete"}),
        callable=_delete,
        irreversible=True,
        destructive=True,
    )


def _settings(*, computer_control: bool = True) -> Settings:
    """A document with control on/off and memory left out (so these tests open no database)."""
    return Settings.model_validate(
        {"memory": {"enabled": False}, "permissions": {"computerControl": computer_control}}
    )


def _provider(*, computer_control: bool = True) -> SettingsProvider:
    """A settings provider whose answer the test can change between calls."""
    document = _settings(computer_control=computer_control)
    return lambda: document


def _app(
    control: ControlService | None = None,
    *,
    settings: Settings | None = None,
    bus: EventBus | None = None,
) -> FastAPI:
    document = settings if settings is not None else _settings()
    return create_app(
        settings_provider=lambda: document,
        bus=bus,
        control=control,
        enable_voice=False,
    )


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


def _audit_rows() -> list[dict[str, object]]:
    path = audit_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def _wait_for_pending(control: ControlService, count: int) -> None:
    """Wait until the gate has ``count`` requests parked (the loop has nothing else to do)."""
    for _ in range(400):
        if len(control.pending) >= count:
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"the gate never parked {count} request(s)")


# ------------------------------------------------------------------ (a) the pending read


async def test_pending_answers_available_false_when_computer_control_is_off() -> None:
    """Switched off is a state the confirm page draws, not a 4xx."""
    app = _app(settings=_settings(computer_control=False))
    assert app.state.control.available is False

    async with _client(app) as client:
        response = await client.get("/control/pending")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is False
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["requests"] == []


async def test_pending_lists_the_queue_oldest_first() -> None:
    control = ControlService(_provider(), timeout=5.0)
    app = _app(control)
    spec = _delete_spec()
    first = asyncio.create_task(
        control.gate.request(spec, task_id="task-a", summary="fs.delete hola.txt")
    )
    await _wait_for_pending(control, 1)
    second = asyncio.create_task(
        control.gate.request(spec, task_id="task-b", summary="fs.delete adios.txt")
    )
    await _wait_for_pending(control, 2)

    async with _client(app) as client:
        response = await client.get("/control/pending")
        # Answer both through the service so no task outlives the test.
        for pending in control.pending:
            assert control.resolve(pending.requestId, "approved") == "resolved"

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is True
    assert body["detail"] is None
    assert [row["taskId"] for row in body["requests"]] == ["task-a", "task-b"]
    assert body["requests"][0]["tool"] == "fs.delete"
    assert body["requests"][0]["summary"] == "fs.delete hola.txt"
    assert body["requests"][0]["capabilities"] == ["fs.delete"]
    assert isinstance(body["requests"][0]["requestId"], str)
    assert isinstance(body["requests"][0]["expiresAt"], float)
    allowed = await asyncio.gather(first, second)
    assert tuple(allowed) == (True, True)


# ------------------------------------------------------------------ (b) the decision route


async def test_the_asgi_round_trip_approves_a_parked_request() -> None:
    """(e): bus → pending → POST → the awaiting coroutine returns True, and is audited once."""
    bus = EventBus()
    app = _app(ControlService(_provider(), bus=bus, timeout=5.0), bus=bus)
    # The gate the app exposes is the one the route and the awaiting task both use.
    control: ControlService = app.state.control
    gate = control.gate

    # Subscribing before the request exists is what makes the event readable without a race.
    with bus.subscribe() as queue:
        waiting = asyncio.create_task(
            gate.request(
                _delete_spec(),
                task_id="task-1",
                summary="fs.delete hola.txt",
                args={"path": r"C:\Users\Luis\Desktop\hola.txt"},
            )
        )
        announced = await asyncio.wait_for(queue.get(), 1.0)

        assert announced.name == PERMISSION_REQUEST
        assert set(announced.payload) == {
            "requestId",
            "taskId",
            "tool",
            "summary",
            "capabilities",
            "expiresAt",
        }
        request_id = announced.payload["requestId"]
        assert isinstance(request_id, str) and request_id
        assert announced.payload["taskId"] == "task-1"
        assert announced.payload["capabilities"] == ["fs.delete"]

        async with _client(app) as client:
            # The event is published *after* the insert, so the fetch cannot arrive early.
            listed = await client.get("/control/pending")
            assert [row["requestId"] for row in listed.json()["requests"]] == [request_id]

            approved = await client.post(
                f"/control/requests/{request_id}", json={"decision": "approve"}
            )
            assert approved.status_code == 200
            assert approved.json() == {
                "requestId": request_id,
                "decision": "approved",
                "resolved": True,
            }

            assert await asyncio.wait_for(waiting, 1.0) is True
            resolved = await asyncio.wait_for(queue.get(), 1.0)
            assert resolved.name == PERMISSION_RESOLVED
            assert resolved.payload == {
                "requestId": request_id,
                "taskId": "task-1",
                "decision": "approved",
            }

            again = await client.post(
                f"/control/requests/{request_id}", json={"decision": "approve"}
            )

    assert again.status_code == 409
    rows = _audit_rows()
    assert [row["decision"] for row in rows] == ["approved"]
    assert rows[0]["taskId"] == "task-1"
    assert rows[0]["tool"] == "fs.delete"
    assert rows[0]["outcome"] == "allowed"


async def test_a_decided_request_leaves_the_queue_in_the_same_event_loop_turn() -> None:
    """SP-8 1.4(b): the queue stops offering a request the POST just answered — immediately.

    ``Gate.resolve`` sets the waiter's future synchronously, but the entry is popped only when the
    waiter runs its ``finally``, a couple of event-loop turns later. ``GET /control/pending`` is
    the confirm window's truth, so it must not list a decided request in between: a client that
    posts and then reads would otherwise see a question whose only remaining answer is a 409.

    No sleep and no retry: the very next read must already be empty. The waiter still concludes
    exactly once (one audit row, one ``permission.resolved``), and the gate's first-answer-wins
    semantics are unchanged — a second POST is still a 409.
    """
    bus = EventBus()
    app = _app(ControlService(_provider(), bus=bus, timeout=5.0), bus=bus)
    control: ControlService = app.state.control

    with bus.subscribe() as queue:
        waiting = asyncio.create_task(
            control.gate.request(
                _delete_spec(),
                task_id="task-immediate",
                summary="fs.delete hola.txt",
            )
        )
        announced = await asyncio.wait_for(queue.get(), 1.0)
        request_id = announced.payload["requestId"]

        async with _client(app) as client:
            before = await client.get("/control/pending")
            assert [row["requestId"] for row in before.json()["requests"]] == [request_id]

            answered = await client.post(
                f"/control/requests/{request_id}", json={"decision": "deny"}
            )
            assert answered.status_code == 200

            # The same task, the next await: no timer, no retry, no "eventually".
            after = await client.get("/control/pending")
            assert after.json()["requests"] == []
            assert control.pending == ()

            assert await asyncio.wait_for(waiting, 1.0) is False
            resolved = await asyncio.wait_for(queue.get(), 1.0)
            assert resolved.name == PERMISSION_RESOLVED
            assert resolved.payload["requestId"] == request_id

            again = await client.post(
                f"/control/requests/{request_id}", json={"decision": "approve"}
            )

    assert again.status_code == 409
    rows = _audit_rows()
    assert [row["decision"] for row in rows] == ["denied"]
    assert rows[0]["taskId"] == "task-immediate"


async def test_deny_resolves_the_waiter_as_false_and_is_audited() -> None:
    control = ControlService(_provider(), timeout=5.0)
    app = _app(control)

    waiting = asyncio.create_task(
        control.gate.request(_delete_spec(), task_id="task-deny", summary="fs.delete hola.txt")
    )
    await _wait_for_pending(control, 1)
    request_id = control.pending[0].requestId

    async with _client(app) as client:
        denied = await client.post(f"/control/requests/{request_id}", json={"decision": "deny"})

    assert denied.status_code == 200
    assert denied.json() == {
        "requestId": request_id,
        "decision": "denied",
        "resolved": True,
    }
    assert await asyncio.wait_for(waiting, 1.0) is False
    rows = _audit_rows()
    assert [row["decision"] for row in rows] == ["denied"]
    assert rows[0]["outcome"] == "denied"


async def test_an_unknown_request_id_is_a_404() -> None:
    app = _app(ControlService(_provider(), timeout=5.0))

    async with _client(app) as client:
        response = await client.post("/control/requests/nope", json={"decision": "approve"})

    assert response.status_code == 404
    assert "nope" in response.json()["detail"]


async def test_a_request_that_already_timed_out_is_a_404() -> None:
    """The gate popped it without an answer, so there is nothing to decide — and no revival."""
    control = ControlService(_provider(), timeout=0.05)
    app = _app(control)
    waiting = asyncio.create_task(
        control.gate.request(_delete_spec(), task_id="task-slow", summary="fs.delete hola.txt")
    )
    await _wait_for_pending(control, 1)
    request_id = control.pending[0].requestId
    assert await asyncio.wait_for(waiting, 1.0) is False

    async with _client(app) as client:
        response = await client.post(
            f"/control/requests/{request_id}", json={"decision": "approve"}
        )

    assert response.status_code == 404
    assert [row["decision"] for row in _audit_rows()] == ["timeout"]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({}, id="missing-decision"),
        pytest.param({"decision": "maybe"}, id="unknown-verb"),
        pytest.param({"decision": "approved"}, id="wrong-vocabulary"),
        pytest.param({"decision": None}, id="null"),
        pytest.param({"decision": 1}, id="not-a-string"),
    ],
)
async def test_a_malformed_body_is_a_422(body: dict[str, object]) -> None:
    app = _app(ControlService(_provider(), timeout=5.0))

    async with _client(app) as client:
        response = await client.post("/control/requests/whatever", json=body)

    assert response.status_code == 422


async def test_a_decision_while_control_is_switched_off_is_refused() -> None:
    """Off is not a 404: the request may exist, but nobody may approve it under a dead switch."""
    control = ControlService(_provider(computer_control=False), timeout=5.0)
    app = _app(control, settings=_settings(computer_control=False))

    async with _client(app) as client:
        response = await client.post("/control/requests/anything", json={"decision": "approve"})

    assert response.status_code == 409
    assert "switched off" in response.json()["detail"]


# ------------------------------------------------------------------ (a)/(d) status


async def test_status_reports_availability_and_the_pending_count() -> None:
    control = ControlService(_provider(), timeout=5.0)
    app = _app(control)

    async with _client(app) as client:
        idle = await client.get("/control/status")

    assert idle.status_code == 200
    body = idle.json()
    # The availability half node 2.1 shipped (node 3.6 extends this payload: see
    # `tests/control/test_planner.py` for the `uia`/`grounding`/`planner`/`stepsInFlight` fields).
    assert body["available"] is True
    assert body["enabled"] is True
    assert body["detail"] is None
    assert body["pending"] == 0
    assert body["stepsInFlight"] == 0

    waiting = asyncio.create_task(
        control.gate.request(_delete_spec(), task_id="task-status", summary="fs.delete hola.txt")
    )
    await _wait_for_pending(control, 1)
    try:
        async with _client(app) as client:
            busy = await client.get("/control/status")
        assert busy.json()["pending"] == 1
    finally:
        assert control.resolve(control.pending[0].requestId, "denied") == "resolved"
        assert await asyncio.wait_for(waiting, 1.0) is False


async def test_status_with_computer_control_off_says_so_without_failing() -> None:
    app = _app(settings=_settings(computer_control=False))

    async with _client(app) as client:
        response = await client.get("/control/status")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is False
    assert body["enabled"] is False
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["pending"] == 0


# ------------------------------------------------------------------ (d) construction/shutdown


def test_the_app_builds_and_exposes_a_control_service_when_not_injected() -> None:
    app = _app()

    control: object = app.state.control
    assert isinstance(control, ControlService)
    assert control.available is True
    # The production gate keeps its own 90 s timeout: the route layer must not shorten it.
    assert control.gate.timeout == CONFIRM_TIMEOUT_SECONDS


async def test_shutdown_resolves_every_waiter_as_cancelled_and_pending_goes_unavailable() -> None:
    """(d): the lifespan's ``finally`` concludes the queue, and the routes then say so."""
    bus = EventBus()
    app = _app(bus=bus)
    control: ControlService = app.state.control
    waiter: asyncio.Task[bool]

    with bus.subscribe() as queue:
        async with app.router.lifespan_context(app):
            waiter = asyncio.create_task(
                control.gate.request(_delete_spec(), task_id="task-down", summary="fs.delete a")
            )
            await _wait_for_pending(control, 1)
            announced = await asyncio.wait_for(queue.get(), 1.0)
            assert announced.name == PERMISSION_REQUEST

            async with _client(app) as client:
                running = await client.get("/control/pending")
            assert running.json()["available"] is True
            assert len(running.json()["requests"]) == 1
        # Leaving the context runs the lifespan's finally, which calls aclose().

        assert await asyncio.wait_for(waiter, 1.0) is False
        resolved = await asyncio.wait_for(queue.get(), 1.0)
        assert resolved.name == PERMISSION_RESOLVED
        assert resolved.payload["decision"] == "cancelled"

    assert control.available is False
    assert control.closed is True

    async with _client(app) as client:
        after = await client.get("/control/pending")
        refused = await client.post("/control/requests/anything", json={"decision": "approve"})

    body = after.json()
    assert after.status_code == 200
    assert body["available"] is False
    assert isinstance(body["detail"], str) and body["detail"]
    assert body["requests"] == []
    assert refused.status_code == 409
    assert [row["decision"] for row in _audit_rows()] == ["cancelled"]


async def test_aclose_is_idempotent() -> None:
    control = ControlService(_provider(), timeout=5.0)

    await control.aclose()
    await control.aclose()

    assert control.available is False
    assert control.pending == ()


# ------------------------------------------------------------------ (c) the event contract


def test_the_six_channel_names_are_declared_listed_and_documented() -> None:
    """A name that is not exported, not listed and not documented is a name nobody can rely on."""
    expected = {
        "PERMISSION_REQUEST": "permission.request",
        "PERMISSION_RESOLVED": "permission.resolved",
        "TASK_STARTED": "task.started",
        "TASK_STEP": "task.step",
        "TASK_DONE": "task.done",
        "TASK_ERROR": "task.error",
    }
    catalogue = events.__doc__ or ""

    for symbol, value in expected.items():
        assert getattr(events, symbol) == value
        assert symbol in events.__all__
        assert value in EVENT_NAMES
        # The module docstring *is* the catalogue; a name missing there is a name the next reader
        # will not know exists.
        assert f"``{value}``" in catalogue, f"{value} is missing from the catalogue"

    assert len(EVENT_NAMES) == len(set(EVENT_NAMES))


def test_the_payloads_carry_the_documented_fields() -> None:
    assert set(get_type_hints(PermissionRequest)) == {
        "requestId",
        "taskId",
        "tool",
        "summary",
        "capabilities",
        "expiresAt",
    }
    assert set(get_type_hints(PermissionResolved)) == {"requestId", "taskId", "decision"}
    assert set(get_type_hints(TaskStarted)) == {"taskId", "text"}
    assert set(get_type_hints(TaskStep)) == {
        "taskId",
        "index",
        "tool",
        "target",
        "status",
        "detail",
    }
    assert set(get_type_hints(TaskDone)) == {"taskId", "ok", "steps", "refusals"}
    assert set(get_type_hints(TaskError)) == {"taskId", "detail"}


def test_the_decision_vocabularies_are_closed() -> None:
    assert set(get_args(PermissionDecision)) == {"approved", "denied", "timeout", "cancelled"}
    assert set(get_args(TaskStepStatus)) == {
        "ok",
        "denied",
        "timeout",
        "aborted",
        "error",
        "unavailable",
    }


# ------------------------------------------------------------------ (f) verbs and CORS


def test_the_three_control_routes_exist_with_the_planned_verbs() -> None:
    app = _app()
    registered = {
        (route.path, method)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert registered >= CONTROL_ROUTES


def test_no_control_route_needs_a_verb_outside_the_cors_allow_list() -> None:
    app = _app()
    verbs = {
        method
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert verbs <= {"GET", "POST", "OPTIONS"}


async def test_the_decision_preflight_is_answered_for_the_app_origin() -> None:
    """The confirm page is a WebView document, so its POST needs the same preflight chat has."""
    app = _app()

    async with _client(app) as client:
        preflight = await client.options(
            "/control/requests/abc",
            headers={
                "Origin": "http://localhost:1420",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        foreign = await client.get("/control/pending", headers={"Origin": "https://evil.example"})

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:1420"
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "DELETE" not in preflight.headers["access-control-allow-methods"]
    assert "PATCH" not in preflight.headers["access-control-allow-methods"]
    # The read route is CORS-guarded too: a foreign document gets no allow-origin header.
    assert "access-control-allow-origin" not in foreign.headers
