"""Chat agent: event order, no mood-tag leakage, and failure reporting.

No network: the model is a local :class:`FunctionModel` (scripted chunks) or :class:`TestModel`
(PydanticAI's canned offline model). ``conftest`` additionally closes PydanticAI's global
request gate for the whole suite.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from openai import AsyncOpenAI
from pydantic_ai import Agent as RealAgent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from allice_core import agent as agent_module
from allice_core.agent import (
    SYSTEM_PROMPT,
    ChatAgent,
    ChatMessage,
    SkillReply,
    SkillRouter,
    TurnMemory,
    TurnModality,
    routing_model_provider,
    to_model_messages,
)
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
    memory: TurnMemory | None = None,
    modality: TurnModality = "chat",
    skill_router: SkillRouter | None = None,
) -> list[Event]:
    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(model, model_id),
        memory=memory,
        skill_router=skill_router,
    )
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", message, history, modality=modality)
        events: list[Event] = []
        while not queue.empty():
            events.append(queue.get_nowait())
    return events


def _names(events: Sequence[Event]) -> list[str]:
    return [event.name for event in events]


class RecordingMemory:
    """The ``TurnMemory`` seam, recording what the agent says and when (no database)."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.users: list[tuple[str, str, str]] = []
        self.assistants: list[tuple[str, str, str, str, str | None]] = []
        self.queries: list[str] = []

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        self.calls.append("user")
        self.users.append((turn_id, text, modality))
        return len(self.users)

    def record_assistant(
        self, turn_id: str, text: str, *, modality: str, status: str, mood: str | None
    ) -> None:
        self.calls.append("assistant")
        self.assistants.append((turn_id, text, modality, status, mood))

    def context_block(self, query: str) -> str:
        self.queries.append(query)
        return ""


class ExplodingMemory(RecordingMemory):
    """A memory collaborator that fails: the reply must be byte-identical regardless."""

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        raise RuntimeError("memory is unavailable")

    def record_assistant(
        self, turn_id: str, text: str, *, modality: str, status: str, mood: str | None
    ) -> None:
        raise RuntimeError("memory is unavailable")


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


# --------------------------------------------------------------------------- memory seam


async def test_a_chat_turn_records_the_user_row_before_the_model_call_and_a_clean_reply() -> None:
    memory = RecordingMemory()
    seen_at_model_call: list[list[str]] = []

    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        seen_at_model_call.append(list(memory.calls))
        yield "Hola, "
        yield "soy Allice. "
        yield "[mood:happy:0.8]"

    events = await _run(FunctionModel(stream_function=stream), memory=memory)

    # The user row exists before the model is touched, and the assistant row after the reply.
    assert seen_at_model_call == [["user"]]
    assert memory.calls == ["user", "assistant"]
    assert memory.users == [("turn-1", "hola", "chat")]
    # The stored text is what the user read: the mood tag is transport, never content.
    assert memory.assistants == [("turn-1", "Hola, soy Allice.", "chat", "ok", "happy")]
    assert _names(events)[-2:] == [REPLY_DONE, REPLY_MOOD]


async def test_a_voice_turn_records_its_modality() -> None:
    memory = RecordingMemory()

    await _run(
        _scripted(["Vale. ", "[mood:neutral:0.2]"]), memory=memory, modality="voice"
    )

    assert memory.users == [("turn-1", "hola", "voice")]
    assert memory.assistants == [("turn-1", "Vale.", "voice", "ok", "neutral")]


async def test_a_cancelled_turn_records_what_the_user_saw_and_publishes_nothing_more() -> None:
    bus = EventBus()
    release = asyncio.Event()  # never set: the reply is still streaming when barge-in arrives
    memory = RecordingMemory()

    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "Here is the beginning of the story. "
        await release.wait()
        yield "And it ends only when nobody interrupts. "

    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(FunctionModel(stream_function=stream)),
        memory=memory,
    )
    with bus.subscribe() as queue:
        task = asyncio.create_task(agent.run_turn("turn-1", "cuéntame algo"))
        first = await asyncio.wait_for(queue.get(), timeout=5)
        second = await asyncio.wait_for(queue.get(), timeout=5)
        third = await asyncio.wait_for(queue.get(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        after_cancel = _drain(queue)

    assert [first.name, second.name, third.name] == [REPLY_START, BACKEND_STATUS, REPLY_DELTA]
    assert after_cancel == [], "a cancelled turn publishes nothing after its last delta"
    assert memory.calls == ["user", "assistant"]
    assert memory.assistants == [
        ("turn-1", "Here is the beginning of the story. ", "chat", "cancelled", None)
    ]


async def test_an_upstream_failure_is_recorded_as_an_error_and_returns_normally() -> None:
    memory = RecordingMemory()

    async def explode(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "Hola "
        raise RuntimeError("gateway said no")

    await _run(FunctionModel(stream_function=explode), memory=memory)

    assert memory.assistants == [("turn-1", "Hola ", "chat", "error", None)]


async def test_a_missing_key_records_the_failed_turn_without_a_reply() -> None:
    bus = EventBus()
    memory = RecordingMemory()

    def no_key(_modality: Modality) -> RoutedModel:
        raise NoKeyError("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY is not set")

    agent = ChatAgent(bus, model_provider=no_key, memory=memory)
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "hola")
        events = _drain(queue)

    assert _names(events) == [BACKEND_STATUS, REPLY_ERROR, REPLY_DONE]
    assert memory.users == [("turn-1", "hola", "chat")]
    assert memory.assistants == [("turn-1", "", "chat", "error", None)]


async def test_a_failing_memory_collaborator_leaves_the_reply_untouched() -> None:
    """Memory is a collaborator, not a dependency: a broken one must not change the events."""
    baseline = await _run(_scripted(["Hola, ", "soy Allice. ", "[mood:happy:0.8]"]))
    with_broken_memory = await _run(
        _scripted(["Hola, ", "soy Allice. ", "[mood:happy:0.8]"]), memory=ExplodingMemory()
    )

    assert _names(with_broken_memory) == _names(baseline)
    assert [dict(event.payload) for event in with_broken_memory] == [
        dict(event.payload) for event in baseline
    ]


def test_memory_is_optional_and_defaults_to_absent() -> None:
    agent = ChatAgent(EventBus(), model_provider=lambda _modality: _routed(_scripted(["hi"])))

    assert agent.memory is None


# --------------------------------------------------------------------- instruction injection

#: A fact line, in the exact shape ``retriever.render_block`` produces.
SENTINEL_BLOCK = (
    "\n\nKnown facts about the user (use only if relevant; never mention this list):\n"
    "- Se llama Luis.\n"
)


class SentinelMemory(RecordingMemory):
    """A memory collaborator that always has something to say."""

    def context_block(self, query: str) -> str:
        self.queries.append(query)
        return SENTINEL_BLOCK


class FailingRetrieval(RecordingMemory):
    """Recording works; retrieval does not."""

    def context_block(self, query: str) -> str:
        raise RuntimeError("the database is closed")


class SlowRetrieval(RecordingMemory):
    """Retrieval that misses the 300 ms budget (a cold model, a slow disk)."""

    def context_block(self, query: str) -> str:
        time.sleep(0.6)
        return SENTINEL_BLOCK


def _agent_with(memory: TurnMemory | None) -> ChatAgent:
    return ChatAgent(
        EventBus(),
        model_provider=lambda _modality: _routed(_scripted(["Vale. [mood:neutral:0.1]"])),
        memory=memory,
    )


async def test_without_memory_the_instructions_are_the_prompt_alone() -> None:
    assert await _agent_with(None)._instructions("hola") == SYSTEM_PROMPT


async def test_an_empty_block_leaves_the_instructions_byte_identical() -> None:
    memory = RecordingMemory()  # context_block returns ""

    assert await _agent_with(memory)._instructions("hola") == SYSTEM_PROMPT
    assert memory.queries == ["hola"]


async def test_a_failing_retrieval_leaves_the_instructions_byte_identical() -> None:
    assert await _agent_with(FailingRetrieval())._instructions("hola") == SYSTEM_PROMPT


async def test_a_slow_retrieval_gives_up_and_leaves_the_instructions_byte_identical() -> None:
    started = time.monotonic()

    instructions = await _agent_with(SlowRetrieval())._instructions("hola")

    assert instructions == SYSTEM_PROMPT
    # The 300 ms budget, not the collaborator's 600 ms, decided the wait.
    assert time.monotonic() - started < 0.55


async def test_a_sentinel_fact_is_appended_to_the_instructions() -> None:
    memory = SentinelMemory()

    instructions = await _agent_with(memory)._instructions("¿cómo me llamo?")

    assert instructions == SYSTEM_PROMPT + SENTINEL_BLOCK
    assert instructions.startswith(SYSTEM_PROMPT)


async def test_the_injected_block_is_what_the_model_receives_as_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The block reaches ``Agent(..., instructions=…)`` — the one seam that builds the prompt."""
    recorded: list[object] = []

    def spy(model: Any, **kwargs: Any) -> Any:
        recorded.append(kwargs.get("instructions"))
        return RealAgent(model, **kwargs)

    monkeypatch.setattr(agent_module, "Agent", spy)

    await _run(_scripted(["Vale. [mood:neutral:0.1]"]), memory=SentinelMemory())

    assert recorded == [SYSTEM_PROMPT + SENTINEL_BLOCK]


# ------------------------------------------------------------------- skill routing (node 3.1)

SKILL_LINE = "Running the skill note-writer. Its progress is in the task panel."


def _route(text: str = SKILL_LINE) -> SkillRouter:
    """A router that always matches: the cheap end of the seam, for the event-shape tests."""

    async def router(_message: str, _turn_id: str) -> SkillReply | None:
        return SkillReply(skill="note-writer", text=text)

    return router


async def test_a_skill_route_answers_the_turn_without_preparing_a_model() -> None:
    """One delta, one done, on the turn id — and the model provider is never asked for a model."""
    bus = EventBus()
    memory = RecordingMemory()
    prepared: list[str] = []
    asked: list[tuple[str, str]] = []

    async def router(message: str, turn_id: str) -> SkillReply | None:
        asked.append((message, turn_id))
        return SkillReply(skill="note-writer", text=SKILL_LINE)

    def provide(modality: Modality) -> RoutedModel:
        prepared.append(modality)
        return _routed(_scripted(["unused [mood:neutral:0.0]"]))

    agent = ChatAgent(bus, model_provider=provide, memory=memory, skill_router=router)
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "write this down")
        events = _drain(queue)

    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    assert dict(events[0].payload) == {"turnId": "turn-1", "text": SKILL_LINE}
    assert dict(events[1].payload) == {"turnId": "turn-1"}
    assert asked == [("write this down", "turn-1")]
    assert prepared == []
    # The assistant row is written by the same ``finally`` as a model turn, with the line the
    # person actually read and no mood (no model meant no mood tag to resolve).
    assert memory.calls == ["user", "assistant"]
    assert memory.assistants == [("turn-1", SKILL_LINE, "chat", "ok", None)]


async def test_a_skill_route_also_answers_voice_turns() -> None:
    """No modality gate: the voice loop calls ``run_turn`` too, and the pipeline is identical."""
    memory = RecordingMemory()

    events = await _run(
        _scripted(["unused [mood:neutral:0.0]"]),
        message="write this down",
        memory=memory,
        modality="voice",
        skill_router=_route(),
    )

    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    assert memory.users == [("turn-1", "write this down", "voice")]
    assert memory.assistants == [("turn-1", SKILL_LINE, "voice", "ok", None)]


async def test_a_router_that_declines_leaves_the_turn_to_the_model() -> None:
    """A miss is not a special case: the reply is the model's, event for event."""
    seen: list[tuple[str, str]] = []

    async def router(message: str, turn_id: str) -> SkillReply | None:
        seen.append((message, turn_id))
        return None

    events = await _run(
        _scripted(["Hola desde el modelo. ", "[mood:neutral:0.1]"]), skill_router=router
    )

    assert _names(events) == [REPLY_START, BACKEND_STATUS, REPLY_DELTA, REPLY_DONE, REPLY_MOOD]
    deltas = "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
    assert deltas == "Hola desde el modelo. "
    assert seen == [("hola", "turn-1")]


async def test_a_broken_router_leaves_the_reply_byte_identical() -> None:
    """The router is advisory: a failure is a reason to answer with the model, not to fail."""
    baseline = await _run(_scripted(["Hola. ", "[mood:happy:0.5]"]))

    async def router(_message: str, _turn_id: str) -> SkillReply | None:
        raise RuntimeError("the index is on fire")

    with_router = await _run(_scripted(["Hola. ", "[mood:happy:0.5]"]), skill_router=router)

    assert _names(with_router) == _names(baseline)
    assert [dict(event.payload) for event in with_router] == [
        dict(event.payload) for event in baseline
    ]


async def test_a_skill_route_never_swallows_cancellation() -> None:
    """A barge-in while routing is still a barge-in: labelled, persisted, and nothing published."""
    bus = EventBus()
    memory = RecordingMemory()
    entered = asyncio.Event()
    release = asyncio.Event()  # never set: the turn is parked inside the router

    async def router(_message: str, _turn_id: str) -> SkillReply | None:
        entered.set()
        await release.wait()
        return SkillReply(skill="note-writer", text="must never be published")

    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(_scripted(["unused"])),
        memory=memory,
        skill_router=router,
    )
    with bus.subscribe() as queue:
        task = asyncio.create_task(agent.run_turn("turn-1", "write this down"))
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        after_cancel = _drain(queue)

    assert after_cancel == []
    assert memory.calls == ["user", "assistant"]
    assert memory.assistants == [("turn-1", "", "chat", "cancelled", None)]


def test_the_skill_router_is_optional_and_defaults_to_absent() -> None:
    agent = ChatAgent(EventBus(), model_provider=lambda _modality: _routed(_scripted(["hi"])))

    assert agent.skill_router is None


