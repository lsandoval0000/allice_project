"""The HTTP/SSE surface: ``/events`` frames, ``POST /chat`` acceptance and event flow.

``/events`` is an endless stream and ``httpx``'s ASGI transport buffers a response until the
app finishes, so the stream is tested at the generator level here — and end to end over a real
socket by ``test_entrypoint.py``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core.agent import ModelProvider
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    EVENT_NAMES,
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_MOOD,
    REPLY_START,
    BackendStatus,
    Event,
    ReplyDelta,
    encode_sse,
)
from allice_core.ipc.sse import KEEP_ALIVE_FRAME, event_stream
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel


def _scripted(chunks: Sequence[str]) -> Model:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _provider(model: Model) -> ModelProvider:
    routed = RoutedModel(
        info=ModelInfo(id="glm-5.3-flash", modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )

    def provide(_modality: str) -> RoutedModel:
        return routed

    return provide


def _payload(frame: str) -> dict[str, object]:
    _, data = frame.split("data: ", 1)
    payload = json.loads(data)
    assert isinstance(payload, dict)
    return payload


def test_every_catalogued_event_name_encodes_round_trip() -> None:
    for name in EVENT_NAMES:
        frame = encode_sse(Event(name=name, payload={"turnId": "t1"}))

        assert frame.startswith(f"event: {name}\n")
        assert _payload(frame) == {"event": name, "turnId": "t1"}


async def test_event_stream_replays_status_then_forwards_events() -> None:
    bus = EventBus()
    stream = event_stream(
        bus,
        initial=[(BACKEND_STATUS, BackendStatus(state="ready", detail="up"))],
        keep_alive_seconds=0.01,
    )

    first = await anext(stream)
    assert first.startswith("event: backend.status\n")
    assert _payload(first) == {"event": "backend.status", "state": "ready", "detail": "up"}

    await bus.publish(REPLY_DELTA, ReplyDelta(turnId="t1", text="hola"))
    second = await anext(stream)
    assert second.startswith("event: reply.delta\n")
    assert _payload(second) == {"event": "reply.delta", "turnId": "t1", "text": "hola"}

    keep_alive = await anext(stream)
    assert keep_alive == KEEP_ALIVE_FRAME

    await stream.aclose()
    assert bus.subscriber_count == 0


async def test_event_stream_frames_are_single_line_json() -> None:
    bus = EventBus()
    stream = event_stream(bus, keep_alive_seconds=5)
    await anext(stream)

    await bus.publish(REPLY_DELTA, ReplyDelta(turnId="t1", text="línea 1\nlínea 2"))
    frame = await anext(stream)
    await stream.aclose()

    assert frame.count("\n") == 3  # "event:", "data:", blank line
    assert _payload(frame)["text"] == "línea 1\nlínea 2"


def test_the_ipc_routes_are_registered() -> None:
    app = create_app(settings_provider=Settings)
    registered = {
        (route.path, method)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert ("/health", "GET") in registered
    assert ("/events", "GET") in registered
    assert ("/chat", "POST") in registered


async def test_post_chat_returns_a_turn_id_immediately_and_streams_the_reply() -> None:
    bus = EventBus()
    app = create_app(
        settings_provider=Settings,
        model_provider=_provider(_scripted(["Hola, ", "soy Allice. ", "[mood:happy:0.6]"])),
        bus=bus,
    )
    transport = ASGITransport(app=app)

    with bus.subscribe() as queue:
        async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
            response = await client.post("/chat", json={"message": "hola", "history": []})

        assert response.status_code == 200
        body = response.json()
        turn_id = body["turnId"]
        assert isinstance(turn_id, str) and turn_id

        events = await _collect(queue, until=REPLY_MOOD)
        await _settle(app)

    assert [event.name for event in events] == [
        REPLY_START,
        BACKEND_STATUS,
        REPLY_DELTA,
        REPLY_DELTA,
        REPLY_DONE,
        REPLY_MOOD,
    ]
    assert all(event.payload["turnId"] == turn_id for event in events if "turnId" in event.payload)
    assert (
        "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
        == "Hola, soy Allice. "
    )


async def test_post_chat_accepts_history() -> None:
    bus = EventBus()
    app = create_app(
        settings_provider=Settings,
        model_provider=_provider(_scripted(["Vale. [mood:neutral:0.1]"])),
        bus=bus,
    )
    transport = ASGITransport(app=app)

    with bus.subscribe() as queue:
        async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
            response = await client.post(
                "/chat",
                json={"message": "y ahora?", "history": [{"role": "user", "content": "hola"}]},
            )
        events = await _collect(queue, until=REPLY_MOOD)
        await _settle(app)

    assert response.status_code == 200
    assert [event.name for event in events][-2:] == [REPLY_DONE, REPLY_MOOD]


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"history": []}, id="missing-message"),
        pytest.param({"message": "", "history": []}, id="empty-message"),
        pytest.param({"message": "hola", "history": "nope"}, id="bad-history"),
        pytest.param(
            {"message": "hola", "history": [{"role": "system", "content": "x"}]},
            id="bad-role",
        ),
    ],
)
async def test_post_chat_rejects_malformed_bodies(body: dict[str, object]) -> None:
    app = create_app(settings_provider=Settings, model_provider=_provider(_scripted(["x"])))
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        response = await client.post("/chat", json=body)

    assert response.status_code == 422


async def test_health_reports_the_superset_contract_over_http() -> None:
    app = create_app(settings_provider=Settings, model_provider=_provider(_scripted(["x"])))
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        response = await client.get("/health")

    body = response.json()
    assert response.status_code == 200
    assert body["ok"] is True
    assert set(body) == {"ok", "version", "models"}
    assert set(body["models"]) == {"chat", "vision", "utility"}


async def test_cors_answers_the_app_origins_only() -> None:
    """The WebView calls the sidecar cross-origin; a foreign page must not be able to."""
    app = create_app(settings_provider=Settings, model_provider=_provider(_scripted(["x"])))
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        packaged = await client.get("/health", headers={"Origin": "http://tauri.localhost"})
        development = await client.get("/health", headers={"Origin": "http://localhost:1420"})
        foreign = await client.get("/health", headers={"Origin": "https://evil.example"})
        preflight = await client.options(
            "/chat",
            headers={
                "Origin": "http://localhost:1420",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

    assert packaged.headers["access-control-allow-origin"] == "http://tauri.localhost"
    assert development.headers["access-control-allow-origin"] == "http://localhost:1420"
    assert "access-control-allow-origin" not in foreign.headers

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:1420"
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "content-type" in preflight.headers["access-control-allow-headers"].lower()
    # No credentials: the sidecar authenticates nothing, and `*` must never appear.
    assert "access-control-allow-credentials" not in preflight.headers
    assert "*" not in preflight.headers["access-control-allow-origin"]


async def _collect(queue: asyncio.Queue[Event], *, until: str, timeout: float = 5.0) -> list[Event]:
    events: list[Event] = []

    async def pump() -> None:
        while True:
            event = await queue.get()
            events.append(event)
            if event.name == until:
                return

    await asyncio.wait_for(pump(), timeout=timeout)
    return events


async def _settle(app: FastAPI) -> None:
    """Wait for the app's in-flight turns so the test's event loop closes cleanly."""
    pending: set[asyncio.Task[None]] = app.state.pending_turns
    if pending:
        await asyncio.gather(*tuple(pending), return_exceptions=True)
        await asyncio.sleep(0)
