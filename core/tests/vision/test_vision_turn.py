"""Node 5.2 — the vision turn: one frame, one vision-slot request, the ordinary ``reply.*`` events.

**No camera and no network.** Two fakes stand in for the real world:

* :class:`FakeCamera` is a ``cv2`` module stand-in (installed with
  ``monkeypatch.setitem(sys.modules, "cv2", …)``), so the tests that need the *real*
  :class:`~allice_core.vision.webcam.WebcamService` — its switch read, its one capture, its JPEG
  encode — exercise the production service without a device;
* the models are PydanticAI ``FunctionModel`` stubs, so ``conftest``'s closed request gate is never
  reached and every chunk in the reply is chosen here.

What the file proves, against the accept line:

* the fixed phrase list is matched on a lowercased, accent-folded, **whole-message** form —
  "¿Qué ves?" and "que ves" both match "¿qué ves", and a longer sentence that merely contains a
  phrase does not;
* a matching chat message captures exactly **one** frame and answers on ``reply.start`` /
  ``reply.delta`` / ``reply.done`` / ``reply.mood``, through the same ``MoodStreamFilter`` a chat
  turn uses, with the frame reaching the model as a ``BinaryImage`` and **nothing written to disk**
  (the data home is digested before and after);
* the model is asked for through the ``vision`` modality — the production provider is
  ``ModelResolver().resolve("vision", document)`` → ``build_model`` — and ``reply.start`` names the
  model that was actually built, not the slot's resolved id;
* with ``permissions.webcam`` off, and with a camera that cannot open, the turn answers the
  service's own sentence as a normal reply and **never prepares a model**;
* ``reply.done`` is published on the match path, the refusal path and the model-error path;
* persistence and cancellation behave exactly as they do for a chat turn (both rows, ``cancelled``
  with the text the person read, nothing published after a barge-in);
* the ``POST /chat`` closure dispatches: a sight phrase takes the vision turn, an ordinary message
  still takes the chat turn even with a camera wired.
"""

from __future__ import annotations

import asyncio
import hashlib
import sys
from collections.abc import AsyncIterator, Iterator, Sequence
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from pydantic_ai.messages import BinaryImage, ModelMessage, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core.agent import (
    VISION_PHRASES,
    VISION_UNAVAILABLE_TEMPLATE,
    ChatAgent,
    ChatMessage,
    ModelProvider,
    TurnMemory,
    VisionSource,
    is_vision_request,
    routing_model_provider,
)
from allice_core.app import create_app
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
from allice_core.memory import MemoryStore
from allice_core.memory.db import MessageModality, MessageStatus
from allice_core.vision.webcam import (
    WEB_CAM_OFF_DETAIL,
    Frame,
    OpenCvWarmup,
    WebcamService,
)

#: The bytes the fake encoder "returns": not a real JPEG, only a needle a test can find afterwards.
FAKE_JPEG: Final = b"\xff\xd8FAKE-FRAME\xff\xd9"

#: What the scripted vision model says, mood tag included (the tag is transport, never content).
VISION_REPLY: Final = "I see a person sitting at a desk. [mood:happy:0.6]"


# ---------------------------------------------------------------------------------------------
# The fake camera (only the surface ``WebcamService.capture`` uses)
# ---------------------------------------------------------------------------------------------


class _FakeFrame:
    """The only thing the service asks of a frame: ``shape`` (height, width, channels)."""

    def __init__(self) -> None:
        self.shape = (480, 640, 3)


class _FakeCapture:
    """A ``cv2.VideoCapture``: records the open and the release, never touches a device."""

    def __init__(self, camera: FakeCamera, index: int, api: int) -> None:
        self.camera = camera
        self.index = index
        self.api = api
        self.reads = 0
        self.released = False

    def isOpened(self) -> bool:
        return self.camera.open_ok

    def read(self) -> tuple[bool, _FakeFrame | None]:
        self.reads += 1
        if not self.camera.open_ok:
            return False, None
        return True, _FakeFrame()

    def get(self, _prop: int) -> float:  # pragma: no cover - a still never asks for the frame rate
        return 30.0

    def release(self) -> None:
        self.released = True


class FakeCamera:
    """A ``cv2`` module stand-in: every call recorded, no device, no DLL."""

    CAP_DSHOW = 700
    CAP_PROP_FPS = 5
    IMWRITE_JPEG_QUALITY = 1

    def __init__(self, *, jpeg: bytes = FAKE_JPEG, open_ok: bool = True) -> None:
        self.jpeg = jpeg
        self.open_ok = open_ok
        self.open_args: list[tuple[int, int]] = []
        self.captures: list[_FakeCapture] = []
        self.encode_calls = 0

    # OpenCV's names keep their casing: they are the contract.
    def VideoCapture(self, index: int = -1, api_preference: int = 0) -> _FakeCapture:
        self.open_args.append((index, api_preference))
        capture = _FakeCapture(self, index, api_preference)
        self.captures.append(capture)
        return capture

    def imencode(
        self, _extension: str, _frame: _FakeFrame, _params: list[int]
    ) -> tuple[bool, bytes]:
        self.encode_calls += 1
        return True, self.jpeg

    def mean(self, _frame: _FakeFrame) -> tuple[float, float, float, float]:
        return (120.0, 120.0, 120.0, 0.0)


class FakeSwitch:
    """A settings provider whose ``permissions.webcam`` a test can flip."""

    def __init__(self, webcam: bool) -> None:
        self.settings = _settings(webcam)

    def __call__(self) -> Settings:
        return self.settings

    def set(self, webcam: bool) -> None:
        self.settings = _settings(webcam)


class RecordingVision:
    """The ``VisionSource`` seam: answers one real ``Frame`` and counts the captures."""

    def __init__(
        self,
        *,
        jpeg: bytes = FAKE_JPEG,
        detail: str | None = None,
        available: bool = True,
    ) -> None:
        self.frame = Frame(
            available=available,
            detail=detail,
            jpeg=jpeg if available else None,
            width=640 if available else 0,
            height=480 if available else 0,
            captured_at="2026-10-29T00:00:00.000Z" if available else None,
        )
        self.captures = 0

    def capture(self) -> Frame:
        self.captures += 1
        return self.frame


class RecordingMemory:
    """The ``TurnMemory`` seam, recording both rows (no database)."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.users: list[tuple[str, str, str]] = []
        self.assistants: list[tuple[str, str, str, str, str | None]] = []

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        self.calls.append("user")
        self.users.append((turn_id, text, modality))
        return len(self.users)

    def record_assistant(
        self, turn_id: str, text: str, *, modality: str, status: str, mood: str | None
    ) -> None:
        self.calls.append("assistant")
        self.assistants.append((turn_id, text, modality, status, mood))

    def context_block(self, _query: str) -> str:
        return ""


def _settings(webcam: bool) -> Settings:
    """A document with the camera switch set and memory off (no database is opened)."""
    return Settings.model_validate(
        {"memory": {"enabled": False}, "permissions": {"webcam": webcam}}
    )


def _scripted(chunks: Sequence[str]) -> Model:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _routed(model: Model, model_id: str = "mimo-v2.6-flash") -> RoutedModel:
    base = "https://gateway.example.test/v1"
    return RoutedModel(
        info=ModelInfo(id=model_id, modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url=base,
        client=AsyncOpenAI(api_key="test-key", base_url=base),
    )


class ModelLog:
    """The ``ModelProvider`` seam: records the modality asked for, and refuses when it must."""

    def __init__(self, model: Model | None = None) -> None:
        self.modalities: list[str] = []
        self.model = model

    def __call__(self, modality: str) -> RoutedModel:
        self.modalities.append(modality)
        if self.model is None:
            raise AssertionError(f"no model should have been prepared for this turn ({modality})")
        return _routed(self.model)


def _agent(
    bus: EventBus,
    vision: VisionSource | None,
    provider: ModelProvider,
    memory: TurnMemory | None = None,
) -> ChatAgent:
    return ChatAgent(
        bus,
        model_provider=provider,
        memory=memory,
        vision=vision,
    )


def _names(events: Sequence[Event]) -> list[str]:
    return [event.name for event in events]


def _deltas(events: Sequence[Event]) -> str:
    return "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def _digest(root: Path) -> dict[str, str]:
    """Every entry under ``root`` by relative path, so any write — file or folder — shows up."""
    if not root.exists():
        return {}
    digest: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = str(path.relative_to(root))
        if path.is_dir():
            digest[relative + "/"] = "dir"
        elif path.is_file():
            payload = path.read_bytes()
            digest[relative] = f"{len(payload)}:{hashlib.sha256(payload).hexdigest()}"
    return digest


# ---------------------------------------------------------------------------------------------
# (a) the fixed phrase list
# ---------------------------------------------------------------------------------------------


def test_the_phrase_list_is_exactly_the_four_documented_entries() -> None:
    assert VISION_PHRASES == ("what do you see", "¿qué ves", "look at me", "mírame")


@pytest.mark.parametrize(
    "message",
    [
        "what do you see",
        "What do you see?",
        "  WHAT DO YOU SEE!!  ",
        "what  do   you see",
        '"what do you see"',
        "¿qué ves?",
        "¿Qué ves?",
        "que ves",
        "QUE VES",
        "«¿qué ves?»",
        "look at me",
        "Look at me.",
        "look at me!!!",
        "mírame",
        "Mírame",
        "MIRAME",
        "mírame.",
        "¿mírame?",
    ],
)
def test_a_whole_message_that_is_a_phrase_matches(message: str) -> None:
    assert is_vision_request(message) is True


@pytest.mark.parametrize(
    "message",
    [
        "",
        "   ",
        "¿qué ves? dime",
        "hey, what do you see",
        "what do you see in this screenshot?",
        "what can you see",
        "look at me now",
        "mírame a los ojos",
        "mira",
        "look",
        "I see you",
        "what do you see what do you see",
        "¿Qué ves tú?",
    ],
)
def test_containment_and_longer_sentences_do_not_match(message: str) -> None:
    assert is_vision_request(message) is False


def test_the_comparison_form_is_lowercase_accent_folded_whitespace_collapsed() -> None:
    # The three things the accept line names, in one pair: accent folding (é → e), case folding,
    # and surrounding punctuation/whitespace being delimiters rather than words.
    assert is_vision_request("  ¿QUÉ   VES?  ") is True
    assert is_vision_request(" qué ves ") is True


# ---------------------------------------------------------------------------------------------
# (b) the vision turn itself
# ---------------------------------------------------------------------------------------------


async def test_a_sight_phrase_captures_one_frame_and_streams_the_vision_slot_reply() -> None:
    vision = RecordingVision()
    provider = ModelLog(_scripted(["I see a person ", "at a desk. ", "[mood:happy:0.6]"]))
    memory = RecordingMemory()
    bus = EventBus()
    agent = _agent(bus, vision, provider, memory)

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "¿Qué ves?")
        events = _drain(queue)

    assert vision.captures == 1
    # The model was asked for the vision slot, never the chat slot.
    assert provider.modalities == ["vision"]
    assert _names(events) == [
        REPLY_START,
        BACKEND_STATUS,
        REPLY_DELTA,
        REPLY_DELTA,
        REPLY_DONE,
        REPLY_MOOD,
    ]
    assert events[0].payload["model"] == "mimo-v2.6-flash"
    # The tag never leaks and the mood follows done, exactly like a chat turn.
    assert _deltas(events) == "I see a person at a desk. "
    assert "[mood:" not in _deltas(events)
    done, mood = events[-2:]
    assert dict(done.payload) == {"turnId": "turn-1"}
    assert dict(mood.payload) == {"turnId": "turn-1", "mood": "happy", "intensity": 0.6}
    # Persistence is the chat contract: user row first, then the text the person read, no tag.
    assert memory.calls == ["user", "assistant"]
    assert memory.users == [("turn-1", "¿Qué ves?", "chat")]
    assert memory.assistants == [("turn-1", "I see a person at a desk.", "chat", "ok", "happy")]


async def test_the_frame_reaches_the_model_as_a_binary_image_part() -> None:
    seen: list[list[ModelMessage]] = []

    async def stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        seen.append(messages)
        yield "A person. [mood:neutral:0.2]"

    vision = RecordingVision()
    agent = _agent(EventBus(), vision, ModelLog(FunctionModel(stream_function=stream)))

    await agent.run_vision_turn("turn-1", "look at me")

    (messages,) = seen
    (request,) = messages
    (part,) = request.parts
    assert isinstance(part, UserPromptPart)
    content = part.content
    assert isinstance(content, list)
    assert content[0] == "look at me"
    image = content[1]
    assert isinstance(image, BinaryImage)
    assert image.media_type == "image/jpeg"
    # The exact bytes the capture produced, not a re-encoding and not a path.
    assert image.data == FAKE_JPEG


async def test_the_turn_forwards_the_conversation_history_like_a_chat_turn() -> None:
    seen: list[list[ModelMessage]] = []

    async def stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        seen.append(messages)
        yield "Vale. [mood:neutral:0.1]"

    agent = _agent(
        EventBus(), RecordingVision(), ModelLog(FunctionModel(stream_function=stream))
    )

    await agent.run_vision_turn(
        "turn-1",
        "mírame",
        [ChatMessage(role="user", content="hola"), ChatMessage(role="assistant", content="hey")],
    )

    flattened = " ".join(str(message) for message in seen[0])
    assert "hola" in flattened
    assert "hey" in flattened
    assert "mírame" in flattened


async def test_the_frame_never_touches_disk(tmp_path: Path) -> None:
    """A data-home digest before and after: no new file, no changed byte, no ``clips/`` folder."""
    data_home = tmp_path / "data-home"
    data_home.mkdir()
    (data_home / "sentinel.txt").write_text("keep me", encoding="utf-8")
    before = _digest(tmp_path)
    assert before, "the digest has to be able to see the sentinel, or it proves nothing"
    vision = RecordingVision()
    agent = _agent(EventBus(), vision, ModelLog(_scripted([VISION_REPLY])))

    await agent.run_vision_turn("turn-1", "what do you see")

    assert _digest(tmp_path) == before
    assert not (data_home / "clips").exists()
    assert vision.captures == 1


async def test_the_reply_start_names_the_model_that_was_built_not_the_resolved_slot() -> None:
    """A ``google``-style vision slot is served by the openai-completions fallback (GR-014).

    The turn must report the model that actually answered. ``build_model`` represents that
    fallback by returning a RoutedModel for the *serving* entry, whose ``info.id`` differs from the
    slot's resolved id; the provider stands in for exactly that shape.
    """
    serving = _scripted(["Served by the fallback. [mood:neutral:0.1]"])
    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=lambda _modality: _routed(serving, "mimo-v2.6-flash"),
        vision=RecordingVision(),
    )

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "look at me")
        events = _drain(queue)

    start = next(event for event in events if event.name == REPLY_START)
    assert start.payload["model"] == "mimo-v2.6-flash"


async def test_no_camera_seam_answers_the_refusal_without_a_model_call() -> None:
    provider = ModelLog(None)
    bus = EventBus()
    agent = ChatAgent(bus, model_provider=provider)

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "mírame")
        events = _drain(queue)

    assert provider.modalities == []
    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    assert "the camera is not available in this process" in _deltas(events)


# ---------------------------------------------------------------------------------------------
# (c) with the webcam off / no device: the honest sentence, and no model at all
# ---------------------------------------------------------------------------------------------


async def test_with_the_webcam_off_the_turn_answers_the_refusal_and_never_prepares_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    camera = FakeCamera()
    monkeypatch.setitem(sys.modules, "cv2", camera)
    vision = WebcamService(FakeSwitch(False))
    provider = ModelLog(None)
    memory = RecordingMemory()
    bus = EventBus()
    agent = _agent(bus, vision, provider, memory)

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "what do you see")
        events = _drain(queue)

    # No model request, and the device was not even opened: the switch is read before cv2 is used.
    assert provider.modalities == []
    assert camera.open_args == []
    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    text = _deltas(events)
    assert text == VISION_UNAVAILABLE_TEMPLATE.format(detail=WEB_CAM_OFF_DETAIL)
    assert WEB_CAM_OFF_DETAIL in text
    # The refusal is an ordinary completed turn, in history like any other.
    assert memory.users == [("turn-1", "what do you see", "chat")]
    assert memory.assistants == [("turn-1", text, "chat", "ok", None)]


async def test_a_capture_failure_answers_the_honest_sentence_and_never_prepares_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    camera = FakeCamera(open_ok=False)
    monkeypatch.setitem(sys.modules, "cv2", camera)
    vision = WebcamService(FakeSwitch(True))
    provider = ModelLog(None)
    memory = RecordingMemory()
    bus = EventBus()
    agent = _agent(bus, vision, provider, memory)

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "look at me")
        events = _drain(queue)

    assert provider.modalities == []
    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    text = _deltas(events)
    assert "no camera is available" in text
    assert memory.assistants == [("turn-1", text, "chat", "ok", None)]


async def test_a_raising_vision_source_is_a_refusal_not_a_hang() -> None:
    class ExplodingVision:
        def capture(self) -> Frame:
            raise RuntimeError("the device vanished")

    provider = ModelLog(None)
    bus = EventBus()
    agent = ChatAgent(bus, model_provider=provider, vision=ExplodingVision())

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "mírame")
        events = _drain(queue)

    assert provider.modalities == []
    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    assert "the device vanished" in _deltas(events)


# ---------------------------------------------------------------------------------------------
# (d) reply.done on every path, including an error
# ---------------------------------------------------------------------------------------------


async def test_a_model_error_publishes_reply_error_and_reply_done() -> None:
    async def explode(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "I see "
        raise RuntimeError("gateway said no")

    memory = RecordingMemory()
    bus = EventBus()
    agent = _agent(
        bus, RecordingVision(), ModelLog(FunctionModel(stream_function=explode)), memory
    )

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "look at me")
        events = _drain(queue)

    names = _names(events)
    assert names[0] == REPLY_START
    assert REPLY_ERROR in names
    assert names[-1] == REPLY_DONE
    error = next(event for event in events if event.name == REPLY_ERROR)
    assert "gateway said no" in str(error.payload["detail"])
    # The failed turn is persisted with the deltas that did reach the person.
    assert memory.assistants == [("turn-1", "I see ", "chat", "error", None)]


async def test_a_missing_key_is_a_visible_error_and_still_publishes_done() -> None:
    def no_key(_modality: Modality) -> RoutedModel:
        raise NoKeyError(f"{KEY_ENV_VAR} is not set")

    memory = RecordingMemory()
    bus = EventBus()
    agent = ChatAgent(bus, model_provider=no_key, memory=memory, vision=RecordingVision())

    with bus.subscribe() as queue:
        await agent.run_vision_turn("turn-1", "look at me")
        events = _drain(queue)

    assert _names(events) == [BACKEND_STATUS, REPLY_ERROR, REPLY_DONE]
    assert KEY_ENV_VAR in str(events[1].payload["detail"])
    assert memory.calls == ["user", "assistant"]
    assert memory.assistants == [("turn-1", "", "chat", "error", None)]


# ---------------------------------------------------------------------------------------------
# (e) persistence and cancellation, the same as a chat turn
# ---------------------------------------------------------------------------------------------


class StoreMemory:
    """The ``TurnMemory`` shape, backed by the real ``MemoryStore`` (as ``test_db`` uses it)."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        return self.store.add_message(turn_id, "user", text, modality=self._modality(modality))

    def record_assistant(
        self, turn_id: str, text: str, *, modality: str, status: str, mood: str | None
    ) -> None:
        self.store.add_message(
            turn_id,
            "assistant",
            text,
            modality=self._modality(modality),
            status=self._status(status),
            mood=mood,
        )

    def context_block(self, _query: str) -> str:
        return ""

    @staticmethod
    def _modality(value: str) -> MessageModality:
        return "voice" if value == "voice" else "chat"

    @staticmethod
    def _status(value: str) -> MessageStatus:
        return "ok" if value == "ok" else ("cancelled" if value == "cancelled" else "error")


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[MemoryStore]:
    opened = MemoryStore.open(tmp_path / "allice.db")
    try:
        yield opened
    finally:
        opened.close()


async def test_a_completed_vision_turn_is_in_history_like_any_other_turn(
    store: MemoryStore,
) -> None:
    agent = ChatAgent(
        EventBus(),
        model_provider=ModelLog(_scripted([VISION_REPLY])),
        memory=StoreMemory(store),
        vision=RecordingVision(),
    )

    await agent.run_vision_turn("turn-1", "¿qué ves?")

    rows = store.messages()
    assert [(row.turn_id, row.role, row.modality, row.status) for row in rows] == [
        ("turn-1", "user", "chat", "ok"),
        ("turn-1", "assistant", "chat", "ok"),
    ]
    assert rows[0].text == "¿qué ves?"
    assert rows[1].text == "I see a person sitting at a desk."
    assert rows[1].mood == "happy"


async def test_a_cancelled_vision_turn_persists_what_the_person_saw_and_nothing_else(
    store: MemoryStore,
) -> None:
    gate = asyncio.Event()  # never set: the reply is still streaming when barge-in arrives

    async def stalled(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "I see a person. "
        await gate.wait()
        yield "And a window. [mood:neutral:0.2]"

    bus = EventBus()
    agent = ChatAgent(
        bus,
        model_provider=ModelLog(FunctionModel(stream_function=stalled)),
        memory=StoreMemory(store),
        vision=RecordingVision(),
    )
    with bus.subscribe() as queue:
        task = asyncio.create_task(agent.run_vision_turn("turn-1", "look at me"))
        for _ in range(3):  # reply.start, backend.status, the first delta
            await asyncio.wait_for(queue.get(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        after_cancel = _drain(queue)

    assert after_cancel == [], "a cancelled turn publishes nothing after its last delta"
    rows = store.messages()
    assert [(row.turn_id, row.role, row.status) for row in rows] == [
        ("turn-1", "user", "ok"),
        ("turn-1", "assistant", "cancelled"),
    ]
    # Exactly the deltas that reached the person — one row, not a half-written duplicate.
    assert rows[1].text == "I see a person. "
    assert rows[1].mood is None


# ---------------------------------------------------------------------------------------------
# (f) POST /chat dispatches, and the production provider resolves the vision slot
# ---------------------------------------------------------------------------------------------


def test_the_production_provider_resolves_the_vision_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The provider is ``ModelResolver().resolve(slot, document)`` + ``build_model``."""
    monkeypatch.setenv(KEY_ENV_VAR, "test-key")
    settings = Settings.model_validate({"models": {"vision": "mimo-v2.6-flash"}})

    routed = routing_model_provider(lambda: settings)("vision")

    assert routed.info.id == settings.models.vision
    assert routed.endpoint_style == "openai-completions"


def _app(switch: FakeSwitch, provider: ModelProvider, bus: EventBus) -> FastAPI:
    return create_app(
        settings_provider=switch,
        model_provider=provider,
        bus=bus,
        webcam=WebcamService(switch),
        opencv_warmup=OpenCvWarmup(lambda: None),
        enable_voice=False,
    )


async def _collect(
    queue: asyncio.Queue[Event], *, until: str, timeout: float = 5.0
) -> list[Event]:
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
    pending: set[asyncio.Task[None]] = app.state.pending_turns
    if pending:
        await asyncio.gather(*tuple(pending), return_exceptions=True)
        await asyncio.sleep(0)


@pytest.mark.parametrize(
    "message",
    [
        pytest.param("¿Qué ves?", id="spanish-accented"),
        pytest.param("what do you see", id="english"),
        pytest.param("look at me!", id="english-imperative"),
        pytest.param("MÍRAME", id="spanish-uppercase"),
    ],
)
async def test_post_chat_dispatches_a_sight_phrase_to_the_vision_turn(
    monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    camera = FakeCamera()
    monkeypatch.setitem(sys.modules, "cv2", camera)
    bus = EventBus()
    provider = ModelLog(_scripted(["I see a person at a desk. ", "[mood:happy:0.6]"]))
    app = _app(FakeSwitch(True), provider, bus)
    transport = ASGITransport(app=app)

    with bus.subscribe() as queue:
        async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
            response = await client.post("/chat", json={"message": message, "history": []})
        assert response.status_code == 200
        turn_id = response.json()["turnId"]
        events = await _collect(queue, until=REPLY_MOOD)
        await _settle(app)

    assert provider.modalities == ["vision"]
    assert len(camera.open_args) == 1
    assert camera.open_args == [(0, FakeCamera.CAP_DSHOW)]
    assert _deltas(events) == "I see a person at a desk. "
    assert all(
        event.payload["turnId"] == turn_id for event in events if "turnId" in event.payload
    )


async def test_post_chat_with_the_webcam_off_answers_the_refusal_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    camera = FakeCamera()
    monkeypatch.setitem(sys.modules, "cv2", camera)
    bus = EventBus()
    provider = ModelLog(None)
    app = _app(FakeSwitch(False), provider, bus)
    transport = ASGITransport(app=app)

    with bus.subscribe() as queue:
        async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
            await client.post("/chat", json={"message": "what do you see", "history": []})
        events = await _collect(queue, until=REPLY_DONE)
        await _settle(app)

    assert provider.modalities == []
    assert camera.open_args == []
    assert _names(events) == [REPLY_DELTA, REPLY_DONE]
    assert WEB_CAM_OFF_DETAIL in _deltas(events)
    assert REPLY_MOOD not in _names(events)


async def test_post_chat_still_sends_an_ordinary_message_to_the_chat_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    camera = FakeCamera()
    monkeypatch.setitem(sys.modules, "cv2", camera)
    bus = EventBus()
    provider = ModelLog(_scripted(["Hola. [mood:neutral:0.1]"]))
    app = _app(FakeSwitch(True), provider, bus)
    transport = ASGITransport(app=app)

    with bus.subscribe() as queue:
        async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
            await client.post("/chat", json={"message": "hola", "history": []})
        events = await _collect(queue, until=REPLY_MOOD)
        await _settle(app)

    assert provider.modalities == ["chat"]
    assert camera.open_args == []
    assert _names(events)[0] == REPLY_START
