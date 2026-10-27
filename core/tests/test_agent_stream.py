"""Chat agent: event order, no mood-tag leakage, and failure reporting.

No network: the model is a local :class:`FunctionModel` (scripted chunks) or :class:`TestModel`
(PydanticAI's canned offline model). ``conftest`` additionally closes PydanticAI's global
request gate for the whole suite.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace

import pytest
from openai import AsyncOpenAI
from pydantic_ai.exceptions import (
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelUnavailableError,
)
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from allice_core.agent import ChatAgent, ChatMessage, routing_model_provider, to_model_messages
from allice_core.config import Modality, Settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_ERROR,
    REPLY_MOOD,
    REPLY_START,
    Event,
)
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import KEY_ENV_VAR, NoKeyError, RoutedModel


def _routed(model: Model, model_id: str = "glm-5.3-flash") -> RoutedModel:
    """Wrap a local model the way :func:`build_model` would (inert client, no I/O)."""
    return RoutedModel(
        info=ModelInfo(id=model_id, modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )


def _scripted(chunks: Sequence[str]) -> Model:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


async def _run(
    model: Model,
    *,
    message: str = "hola",
    history: Sequence[ChatMessage] = (),
    model_id: str = "glm-5.3-flash",
) -> list[Event]:
    bus = EventBus()
    agent = ChatAgent(bus, model_provider=lambda _modality: _routed(model, model_id))
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", message, history)
        events: list[Event] = []
        while not queue.empty():
            events.append(queue.get_nowait())
    return events


def _names(events: Sequence[Event]) -> list[str]:
    return [event.name for event in events]


async def test_deltas_stream_in_order_and_the_tag_never_leaks() -> None:
    events = await _run(_scripted(["Hola, ", "soy ", "Allice. ", "[mood:happy:0.8]"]))

    names = _names(events)
    assert names == [
        REPLY_START,
        BACKEND_STATUS,
        REPLY_DELTA,
        REPLY_DELTA,
        REPLY_DELTA,
        REPLY_DONE,
        REPLY_MOOD,
    ]

    deltas = "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
    assert deltas == "Hola, soy Allice. "
    assert "[mood:" not in deltas

    mood = next(event for event in events if event.name == REPLY_MOOD)
    assert dict(mood.payload) == {"turnId": "turn-1", "mood": "happy", "intensity": 0.8}

    start = events[0]
    assert dict(start.payload) == {"turnId": "turn-1", "model": "glm-5.3-flash"}


async def test_mood_is_published_after_done() -> None:
    events = await _run(_scripted(["Vale. ", "[mood:sad:0.25]"]))

    names = _names(events)
    assert names.index(REPLY_DONE) < names.index(REPLY_MOOD)
    assert names[-1] == REPLY_MOOD


async def test_every_event_carries_the_turn_id() -> None:
    events = await _run(_scripted(["Hola ", "[mood:neutral:0.0]"]))

    for event in events:
        if event.name == BACKEND_STATUS:
            continue
        assert event.payload["turnId"] == "turn-1"


async def test_a_reply_without_a_tag_is_neutral() -> None:
    events = await _run(_scripted(["Sin etiqueta."]))

    mood = next(event for event in events if event.name == REPLY_MOOD)
    assert dict(mood.payload) == {"turnId": "turn-1", "mood": "neutral", "intensity": 0.0}


async def test_works_with_pydantic_ais_test_model() -> None:
    model = TestModel(custom_output_text="Hola desde TestModel. [mood:excited:0.9]")

    events = await _run(model)

    deltas = "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
    mood = next(event for event in events if event.name == REPLY_MOOD)

    assert deltas == "Hola desde TestModel. "
    assert "[mood:" not in deltas
    assert (mood.payload["mood"], mood.payload["intensity"]) == ("excited", 0.9)
    assert _names(events)[-2:] == [REPLY_DONE, REPLY_MOOD]


async def test_history_is_forwarded_to_the_model() -> None:
    seen: list[list[ModelMessage]] = []

    async def stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        seen.append(messages)
        yield "Vale. [mood:neutral:0.1]"

    await _run(
        FunctionModel(stream_function=stream),
        message="¿y ahora?",
        history=[
            ChatMessage(role="user", content="hola"),
            ChatMessage(role="assistant", content="hey"),
        ],
    )

    assert len(seen) == 1
    assert isinstance(seen[0][0], ModelRequest)
    assert isinstance(seen[0][1], ModelResponse)

    flattened = " ".join(str(message) for message in seen[0])
    assert "hola" in flattened
    assert "hey" in flattened
    assert "¿y ahora?" in flattened


async def test_a_missing_key_becomes_a_visible_error() -> None:
    bus = EventBus()

    def no_key(_modality: Modality) -> RoutedModel:
        raise NoKeyError("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is not set")

    agent = ChatAgent(bus, model_provider=no_key)
    with bus.subscribe() as queue:
        await asyncio.wait_for(agent.run_turn("turn-1", "hola"), timeout=5)
        events = _drain(queue)

    assert _names(events) == [BACKEND_STATUS, REPLY_ERROR, REPLY_DONE]
    status, error, done = events
    assert status.payload["state"] == "error"
    assert "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY" in str(error.payload["detail"])
    assert done.payload["turnId"] == "turn-1"


async def test_an_upstream_failure_becomes_a_visible_error() -> None:
    async def explode(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "Hola "
        raise RuntimeError("gateway said no")

    events = await _run(FunctionModel(stream_function=explode))

    assert _names(events) == [
        REPLY_START,
        BACKEND_STATUS,
        REPLY_DELTA,
        BACKEND_STATUS,
        REPLY_ERROR,
        REPLY_DONE,
    ]
    error = events[-2]
    assert "gateway said no" in str(error.payload["detail"])


async def test_a_failed_model_build_becomes_a_visible_error() -> None:
    bus = EventBus()

    def broken(_modality: Modality) -> RoutedModel:
        raise ValueError("no route")

    agent = ChatAgent(bus, model_provider=broken)
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "hola")
        events = _drain(queue)

    assert _names(events) == [BACKEND_STATUS, REPLY_ERROR, REPLY_DONE]
    assert "could not prepare the chat model" in str(events[1].payload["detail"])


def test_history_translation_uses_the_right_message_types() -> None:
    messages = to_model_messages(
        [
            ChatMessage(role="user", content="hola"),
            ChatMessage(role="assistant", content="hey"),
        ]
    )

    assert len(messages) == 2
    assert isinstance(messages[0], ModelRequest)
    assert isinstance(messages[1], ModelResponse)
    assert messages[1].parts[0] == TextPart(content="hey")


def test_the_production_provider_re_reads_settings_on_every_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "test-key")
    selected = iter(["glm-5.3", "deepseek-v4-pro"])
    provide = routing_model_provider(
        lambda: Settings.model_validate({"models": {"chat": next(selected)}})
    )

    assert provide("chat").info.id == "glm-5.3"
    assert provide("chat").info.id == "deepseek-v4-pro"


def test_the_production_provider_honours_the_gateway_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "test-key")
    settings = Settings.model_validate(
        {"opencode": {"baseUrl": "https://gateway.example.test/openai/v1"}}
    )
    provide = routing_model_provider(lambda: settings)

    routed = provide("chat")

    assert routed.base_url == "https://gateway.example.test/openai/v1"
    assert routed.client.default_headers["User-Agent"] == "allice/1.0"


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def test_the_reply_names_a_non_opencode_provider() -> None:
    """opencode-go keeps the bare id in the footer; any other provider is ``provider:id``."""
    bus = EventBus()
    routed = replace(
        _routed(_scripted(["Hi."]), "anthropic/claude-haiku-5-5"), provider="openrouter"
    )
    agent = ChatAgent(bus, model_provider=lambda _modality: routed)
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "hola")
        start = queue.get_nowait()

    assert start.name == REPLY_START
    assert start.payload["model"] == "openrouter:anthropic/claude-haiku-5-5"

    opencode = await _run(_scripted(["Hi."]), model_id="glm-5.3")
    assert opencode[0].payload["model"] == "glm-5.3"


def _flaky(errors: Sequence[BaseException], chunks: Sequence[str]) -> tuple[Model, list[int]]:
    """Raises ``errors`` on the first calls, then streams ``chunks``; counts the calls."""
    calls = [0]

    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        calls[0] += 1
        if calls[0] <= len(errors):
            raise errors[calls[0] - 1]
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream), calls


async def _run_agent(
    agent_model: Model, routed: RoutedModel | None = None, **kwargs: float
) -> list[Event]:
    bus = EventBus()
    route = routed if routed is not None else _routed(agent_model)
    agent = ChatAgent(bus, model_provider=lambda _modality: route, retry_delay=0.0, **kwargs)
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "hola")
        events: list[Event] = []
        while not queue.empty():
            events.append(queue.get_nowait())
    return events


async def test_a_busy_provider_is_retried_once_before_failing() -> None:
    model, calls = _flaky(
        [ModelUnavailableError("glm-5.3-flash", "high demand")], ["Hola. ", "[mood:happy:0.5]"]
    )
    events = await _run_agent(model)

    assert calls[0] == 2
    assert REPLY_ERROR not in _names(events)
    assert "".join(str(e.payload["text"]) for e in events if e.name == REPLY_DELTA) == "Hola. "


async def test_a_provider_still_busy_after_the_retry_gets_a_plain_explanation() -> None:
    busy = ModelUnavailableError(
        "gemini-3.8-flash", "This model is currently experiencing high demand."
    )
    model, calls = _flaky([busy, busy], ["never"])
    routed = replace(_routed(model, "gemini-3.8-flash"), provider="gemini")
    events = await _run_agent(model, routed)

    assert calls[0] == 2
    error = next(e for e in events if e.name == REPLY_ERROR)
    detail = str(error.payload["detail"])
    assert detail.startswith(
        "Google Gemini is overloaded or unavailable right now for gemini-3.8-flash"
    )
    assert "pick another model" in detail
    assert _names(events)[-1] == REPLY_DONE


async def test_a_rate_limit_and_an_exhausted_quota_say_different_things() -> None:
    limited, _ = _flaky([ModelRateLimitError("m", "429")] * 2, [])
    quota, quota_calls = _flaky([ModelQuotaExceededError("m", "402")], [])

    limited_detail = str(
        next(e for e in await _run_agent(limited) if e.name == REPLY_ERROR).payload["detail"]
    )
    quota_detail = str(
        next(e for e in await _run_agent(quota) if e.name == REPLY_ERROR).payload["detail"]
    )

    assert "rate limit" in limited_detail
    assert "quota or credits" in quota_detail
    # Waiting does not refill a quota: no retry.
    assert quota_calls[0] == 1


async def test_a_hung_provider_fails_visibly_instead_of_waiting_forever() -> None:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        await asyncio.sleep(10)
        yield "too late"

    events = await _run_agent(FunctionModel(stream_function=stream), turn_timeout=0.05)

    error = next(e for e in events if e.name == REPLY_ERROR)
    assert "did not finish answering" in str(error.payload["detail"])
    assert _names(events)[-1] == REPLY_DONE


async def test_no_retry_once_text_is_on_screen() -> None:
    calls = [0]

    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        calls[0] += 1
        yield "Hola, "
        raise ModelUnavailableError("m", "dropped mid-stream")

    events = await _run_agent(FunctionModel(stream_function=stream))

    assert calls[0] == 1
    assert REPLY_ERROR in _names(events)
