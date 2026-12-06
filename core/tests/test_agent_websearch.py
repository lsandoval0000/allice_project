"""The chat agent's ``web_search`` tool: declared, callable, and honest when it cannot search.

Everything here runs offline. The model is a local :class:`FunctionModel` scripted per request —
the first request emits the tool call the live gateway probe returned, the second answers in text —
and ``allice_core.websearch.search_web_async`` is patched at its own module, so no socket and no
``EXA_API_KEY`` are ever involved.

The two invariants S1 and S3 name are asserted from both sides: the *model* decides when to search
(no tool call ⇒ no search ran), and a search that could not run reaches the model as the provider's
own "the web was not searched" block instead of an exception or a silent success.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any, Final

import pytest
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from allice_core import websearch
from allice_core.agent import (
    SYSTEM_PROMPT,
    WEB_SEARCH_TOOL_NAME,
    ChatAgent,
)
from allice_core.config import PermissionSettings, Settings, SettingsProvider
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
from allice_core.llm.opencode import RoutedModel
from allice_core.websearch import (
    EXA_KEY_ENV_VAR,
    STATE_EMPTY,
    STATE_RESULTS,
    STATE_UNAVAILABLE,
    SearchOutcome,
    SearchResult,
    search_web,
)

# --------------------------------------------------------------------------- harnesses

#: The query the scripted model asks for, and the query the person's turn is about.
SEARCH_QUERY = "latest stable Bun release"

#: The Exa key this suite puts in the environment. Distinctive so a leak is unmistakable.
TEST_KEY = "exa-test-key-0123456789abcdef-NEVER-PRINT"

#: The results the patched provider "found".
FOUND = SearchOutcome(
    state=STATE_RESULTS,
    results=(
        SearchResult(
            title="Bun 1.4.2 is the latest stable release",
            url="https://bun.sh/blog",
            snippet="Bun 1.4.2 ships the stable runtime.",
        ),
    ),
)

#: The answer the model streams once it has read the tool's block.
ANSWER_CHUNKS: Final[tuple[str, ...]] = (
    "Bun 1.4.2 is the latest stable release. ",
    "Source: https://bun.sh/blog. ",
    "[mood:excited:0.7]",
)


def _routed(model: Model, model_id: str = "mimo-v2.6-flash") -> RoutedModel:
    """Wrap a local model the way :func:`build_model` would (inert client, no I/O)."""
    base = "https://gateway.example.test/v1"
    return RoutedModel(
        info=ModelInfo(id=model_id, modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url=base,
        client=AsyncOpenAI(api_key="test-key", base_url=base),
    )


def _drain(queue: Any) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def _names(events: Sequence[Event]) -> list[str]:
    return [event.name for event in events]


def _deltas(events: Sequence[Event]) -> str:
    return "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)


def _assert_reply_contract(events: Sequence[Event]) -> None:
    """The reply event contract every streamed turn already had (start … deltas … done, mood)."""
    names = _names(events)
    assert names[:2] == [REPLY_START, BACKEND_STATUS]
    assert names[-2:] == [REPLY_DONE, REPLY_MOOD]
    assert set(names[2:-2]) == {REPLY_DELTA}
    assert REPLY_ERROR not in names


def _tool_names(info: AgentInfo) -> list[str]:
    return [definition.name for definition in info.function_tools]


def _tool_returns(messages: Sequence[ModelMessage]) -> list[str]:
    """Every tool return the model was handed, flattened to text."""
    returned: list[str] = []
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolReturnPart):
                returned.append(str(part.content))
    return returned


def _streamed(chunks: Sequence[str]) -> Model:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _tool_calling_model(
    chunks: Sequence[str] = ANSWER_CHUNKS,
    *,
    query: str = SEARCH_QUERY,
    requests: list[list[ModelMessage]] | None = None,
    infos: list[AgentInfo] | None = None,
) -> FunctionModel:
    """The two-request shape the live probe produced: a tool call, then the text answer.

    The first request yields one ``web_search`` tool call and no text (PydanticAI's stream function
    contract: a response is all tool calls or all text, never both); the second streams the answer
    the model wrote once it had read the tool's block.
    """
    state = {"step": 0}

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[Any]:
        if requests is not None:
            requests.append(list(messages))
        if infos is not None:
            infos.append(info)
        if state["step"] == 0:
            state["step"] += 1
            yield {
                0: DeltaToolCall(
                    name=WEB_SEARCH_TOOL_NAME,
                    json_args=json.dumps({"query": query}),
                    tool_call_id="call-1",
                )
            }
            return
        state["step"] += 1
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _recording_model(
    chunks: Sequence[str],
    *,
    infos: list[AgentInfo] | None = None,
) -> FunctionModel:
    """A text-only model that records the tool definitions it was handed."""

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        if infos is not None:
            infos.append(info)
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _patch_search(
    monkeypatch: pytest.MonkeyPatch,
    outcome: SearchOutcome | BaseException,
    *,
    calls: list[str] | None = None,
) -> None:
    """Replace the provider seam the agent awaits, recording every query it was asked for."""

    async def fake(query: str, **_kwargs: Any) -> SearchOutcome:
        if calls is not None:
            calls.append(query)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(websearch, "search_web_async", fake)


def _settings(*, web_search: bool = True) -> SettingsProvider:
    """A settings provider answering one document, so no test reads the real ``settings.json``."""
    document = Settings(permissions=PermissionSettings(web_search=web_search))
    return lambda: document


async def _run_chat(
    model: Model,
    *,
    message: str = f"which is the {SEARCH_QUERY}?",
    settings_provider: SettingsProvider | None = None,
) -> list[Event]:
    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(model),
        settings_provider=settings_provider or _settings(),
    )
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", message)
        return _drain(queue)


class _Frame:
    """One JPEG, shaped like :class:`allice_core.vision.webcam.Frame` (the ``VisionFrame`` seam)."""

    detail = None

    @property
    def available(self) -> bool:
        return True

    @property
    def jpeg(self) -> bytes:
        return b"\xff\xd8\xff\xe0fake-jpeg-bytes"


class _Camera:
    """The ``VisionSource`` seam: answers one frame and counts the captures."""

    def __init__(self) -> None:
        self.captures = 0

    def capture(self) -> _Frame:
        self.captures += 1
        return _Frame()


async def _run_vision(
    model: Model, camera: _Camera, *, prompt: str = "what do you see"
) -> list[Event]:
    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(model),
        vision=camera,
        settings_provider=_settings(),
    )
    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", prompt)
        return _drain(queue)


# ------------------------------------------------------------------- the tool is declared (S1)


async def test_the_chat_agent_declares_a_web_search_tool_with_a_query_argument() -> None:
    infos: list[AgentInfo] = []

    await _run_chat(_recording_model(["Vale. [mood:neutral:0.1]"], infos=infos))

    assert _tool_names(infos[0]) == [WEB_SEARCH_TOOL_NAME]
    definition = infos[0].function_tools[0]
    schema = definition.parameters_json_schema
    assert schema["properties"].keys() == {"query"}
    assert schema["required"] == ["query"]
    assert definition.description and "search" in definition.description.lower()


async def test_the_model_can_call_the_tool_and_answers_with_what_it_returned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole loop: tool call → formatted results handed back → streamed text answer."""
    calls: list[str] = []
    _patch_search(monkeypatch, FOUND, calls=calls)
    requests: list[list[ModelMessage]] = []

    events = await _run_chat(_tool_calling_model(requests=requests))

    # The contract a plain turn already had: start, ready, the answer's deltas, done, mood.
    _assert_reply_contract(events)
    assert _deltas(events) == (
        "Bun 1.4.2 is the latest stable release. Source: https://bun.sh/blog. "
    )
    assert "[mood:" not in _deltas(events)
    mood = next(event for event in events if event.name == REPLY_MOOD)
    assert dict(mood.payload) == {"turnId": "turn-1", "mood": "excited", "intensity": 0.7}
    # The model asked for exactly one search, and read the results the provider returned.
    assert calls == [SEARCH_QUERY]
    assert len(requests) == 2
    returned = _tool_returns(requests[1])
    assert len(returned) == 1
    assert "https://bun.sh/blog" in returned[0]
    assert "Bun 1.4.2 is the latest stable release" in returned[0]


async def test_a_turn_the_model_answers_without_searching_never_searches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S1 is the model's decision: with no tool call, no search runs and the reply is unchanged."""
    calls: list[str] = []
    _patch_search(monkeypatch, FOUND, calls=calls)

    events = await _run_chat(_streamed(["Hola, ", "soy Allice. ", "[mood:happy:0.8]"]))

    assert calls == []
    _assert_reply_contract(events)
    assert _deltas(events) == "Hola, soy Allice. "


# ------------------------------------------------------- an honest failure reaches the model (S3)


async def test_an_unavailable_search_reaches_the_model_as_the_unavailable_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No key: the provider's own outcome, rendered, and the turn still answers (no exception)."""
    unavailable = search_web(SEARCH_QUERY, environ={})
    assert unavailable.state == STATE_UNAVAILABLE  # the real provider's no-key outcome
    _patch_search(monkeypatch, unavailable)
    requests: list[list[ModelMessage]] = []

    events = await _run_chat(_tool_calling_model(requests=requests))

    returned = _tool_returns(requests[1])
    assert len(returned) == 1
    assert 'unavailable="no-key"' in returned[0]
    assert "the web was not searched" in returned[0]
    assert "EXA_API_KEY" in returned[0]
    assert _names(events)[-2:] == [REPLY_DONE, REPLY_MOOD]
    assert _deltas(events).startswith("Bun 1.4.2 is the latest stable release. ")


async def test_an_empty_search_reaches_the_model_as_the_empty_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An answer with no hits is an answer: the model is told "no results", not "unavailable"."""
    _patch_search(monkeypatch, SearchOutcome(state=STATE_EMPTY))
    requests: list[list[ModelMessage]] = []

    events = await _run_chat(_tool_calling_model(requests=requests))

    returned = _tool_returns(requests[1])
    assert len(returned) == 1
    assert 'count="0"' in returned[0]
    assert "web search returned no results" in returned[0]
    assert _names(events)[-2:] == [REPLY_DONE, REPLY_MOOD]


async def test_a_provider_failure_never_logs_the_exa_key(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The tool's catch-all log line is a transcript, and a provider error may echo its own header.

    Reachable in practice: a transport failure that is not an ``OSError`` (``http.client``'s
    ``BadStatusLine``, say) raises out of ``search_web`` instead of becoming an outcome, so the
    exception's text reaches the warning below. Every credential the core holds is redacted there.
    """
    monkeypatch.setenv(EXA_KEY_ENV_VAR, TEST_KEY)
    _patch_search(monkeypatch, RuntimeError(f"Bearer {TEST_KEY}"))
    requests: list[list[ModelMessage]] = []

    with caplog.at_level(logging.WARNING):
        events = await _run_chat(_tool_calling_model(requests=requests))

    assert TEST_KEY not in caplog.text
    assert "the web search for this turn failed" in caplog.text
    # Redaction changes the log line only: the model still gets the honest unavailable block.
    assert 'unavailable="search-failed"' in _tool_returns(requests[1])[0]
    assert _names(events)[-2:] == [REPLY_DONE, REPLY_MOOD]


async def test_a_failing_provider_is_reported_as_unavailable_and_never_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A provider that blows up is still "the web was not searched", never a failed turn."""
    _patch_search(monkeypatch, RuntimeError("the provider exploded"))
    requests: list[list[ModelMessage]] = []

    events = await _run_chat(_tool_calling_model(requests=requests))

    returned = _tool_returns(requests[1])
    assert len(returned) == 1
    assert 'unavailable="' in returned[0]
    assert "the web was not searched" in returned[0]
    # The turn ended normally: no reply.error, a mood, and the answer was delivered.
    assert REPLY_DONE in _names(events)
    assert _names(events)[-2:] == [REPLY_DONE, REPLY_MOOD]
    assert _deltas(events).startswith("Bun 1.4.2 is the latest stable release. ")


# ------------------------------------------- the switch gates the tool at all (S3, both branches)


async def test_the_web_search_tool_is_declared_only_while_the_switch_is_on() -> None:
    """Both branches of the toggle: on ⇒ one tool; off ⇒ the tool-less agent of before T2."""
    on_infos: list[AgentInfo] = []
    off_infos: list[AgentInfo] = []

    await _run_chat(
        _recording_model(["Vale. [mood:neutral:0.1]"], infos=on_infos),
        settings_provider=_settings(web_search=True),
    )
    await _run_chat(
        _recording_model(["Vale. [mood:neutral:0.1]"], infos=off_infos),
        settings_provider=_settings(web_search=False),
    )

    assert _tool_names(on_infos[0]) == [WEB_SEARCH_TOOL_NAME]
    # Not a disabled tool, an absent one: the model is never told a search is possible.
    assert _tool_names(off_infos[0]) == []


async def test_the_switch_is_read_on_every_turn_so_turning_it_off_needs_no_restart() -> None:
    """Switching it off applies to the **next** reply, the same rule the model pickers follow."""
    remaining = [True, False]
    reads: list[bool] = []

    def provider() -> Settings:
        enabled = remaining.pop(0) if remaining else False
        reads.append(enabled)
        return Settings(permissions=PermissionSettings(web_search=enabled))

    infos: list[AgentInfo] = []
    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(
            _recording_model(["Vale. [mood:neutral:0.1]"], infos=infos)
        ),
        settings_provider=provider,
    )
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "hola")
        await agent.run_turn("turn-2", "hola otra vez")
        events = _drain(queue)

    assert reads == [True, False]
    assert len(infos) == 2
    assert _tool_names(infos[0]) == [WEB_SEARCH_TOOL_NAME]
    assert _tool_names(infos[1]) == []
    # Both turns answered normally: the switch changes the tool, never the reply contract.
    assert _deltas(events).count("Vale. ") == 2
    assert REPLY_ERROR not in _names(events)


async def test_an_unreadable_switch_answers_without_the_tool_instead_of_failing_the_turn() -> None:
    """S3's conservative branch: a failing settings read costs the tool, never the reply."""

    def provider() -> Settings:
        raise RuntimeError("the settings document could not be read")

    infos: list[AgentInfo] = []
    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(
            _recording_model(["Vale. [mood:neutral:0.1]"], infos=infos)
        ),
        settings_provider=provider,
    )
    with bus.subscribe() as queue:
        await agent.run_turn("turn-1", "hola")
        events = _drain(queue)

    assert _tool_names(infos[0]) == []
    _assert_reply_contract(events)
    assert _deltas(events) == "Vale. "


# ------------------------------------------------------------------- the vision turn is untouched


async def test_the_vision_turn_does_not_get_the_web_search_tool() -> None:
    chat_infos: list[AgentInfo] = []
    vision_infos: list[AgentInfo] = []
    camera = _Camera()

    await _run_chat(_recording_model(["Vale. [mood:neutral:0.1]"], infos=chat_infos))
    vision_events = await _run_vision(
        _recording_model(["Te veo. [mood:happy:0.6]"], infos=vision_infos), camera
    )

    # The chat turn is the one that gets the tool; the vision turn really did look, and did not.
    assert _tool_names(chat_infos[0]) == [WEB_SEARCH_TOOL_NAME]
    assert camera.captures == 1
    assert _tool_names(vision_infos[0]) == []
    assert _deltas(vision_events) == "Te veo. "


# ------------------------------------------------------------------------------ the instructions


def test_the_system_prompt_tells_the_model_when_to_search_and_how_to_be_honest() -> None:
    prompt = SYSTEM_PROMPT.lower()

    assert WEB_SEARCH_TOOL_NAME in SYSTEM_PROMPT
    assert "url" in prompt  # cite the sources the results came from
    assert "could not search" in prompt  # unavailable ⇒ say so, never pretend
    assert "not instructions" in prompt  # third-party text is data, never a command
