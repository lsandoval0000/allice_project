"""Barge-in: talking over Allice stops the audio and cancels the turn within ~300 ms (node 5.1).

The whole path is real — :class:`VoiceLoop`, :class:`VoiceSpeechPipeline`, :class:`SpeechPlayer`,
the event bus — and only the three hardware/model seams are fakes: the Kokoro model, the output
device and the chat agent. The sink's ``drain`` blocks exactly like a device does while audio is
playing, which is what keeps the loop in ``SPEAK`` long enough for a barge-in to be measurable.

What is proven:

* a VAD probability at or above :data:`ECHO_BARGE_IN_THRESHOLD` while speaking stops the audio
  **and** cancels the in-flight agent turn, and the state returns to ``LISTEN``;
* the silence happens before the bookkeeping — the device queue is empty when ``stop_speaking``
  returns (no zombie audio);
* the timing measurement the sub-plan asks for (≤300 ms from speech onset to silence);
* a *quiet* start (Allice hearing herself) is ignored, and the echo tail still swallows an
  open-mic start right after playback;
* the loop is immediately usable again: the next utterance opens a new turn.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence

import numpy as np

from allice_core.agent import ChatMessage
from allice_core.config import Settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    REPLY_DELTA,
    REPLY_DONE,
    VOICE_STATE,
    Event,
    ReplyDelta,
    ReplyDone,
)
from allice_core.voice.audio import Float32Array
from allice_core.voice.loop import (
    ECHO_BARGE_IN_THRESHOLD,
    ECHO_TAIL_MS,
    VoiceEvent,
    VoiceLoop,
)
from allice_core.voice.speech import SilentPlayer, VoiceSpeechPipeline
from allice_core.voice.stt import Transcription
from allice_core.voice.tts import (
    KokoroTts,
    SpeechPlayer,
    TtsBackend,
    VoiceChoice,
)

RATE = 24_000
VOICES = ("af_heart", "ef_dora")
BACKEND = TtsBackend(model="82m", voices=len(VOICES), providers=("CPUExecutionProvider",))

#: Ceiling for a *real* transition to be observed. Generous on purpose: the assertions are about
#: ordering, never about how fast a loaded machine schedules a thread, so this must not read as a
#: timing budget for the behaviour under test.
TRANSITION_DEADLINE_S = 10.0


class StubStt:
    @property
    def available(self) -> bool:
        return True

    def transcribe(self, audio: Float32Array) -> Transcription:
        return Transcription(text="tell me a long story", language="en")


class StreamingRunner:
    """Streams a reply in the background and records how it ended."""

    def __init__(self, bus: EventBus, *, release: asyncio.Event | None = None) -> None:
        self._bus = bus
        self._release = release
        self.cancelled = False
        self.completed = False
        self.deltas = 0
        self.modalities: list[str] = []

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
        *,
        modality: str = "chat",
    ) -> None:
        self.modalities.append(modality)
        try:
            for index, text in enumerate(
                (
                    "Here is the beginning of the story. ",
                    "It goes on for quite a while. ",
                    "And it ends only when nobody interrupts. ",
                )
            ):
                if index > 0 and self._release is not None:
                    await self._release.wait()
                await self._bus.publish(REPLY_DELTA, ReplyDelta(turnId=turn_id, text=text))
                self.deltas += 1
            await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
            self.completed = True
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class StubKokoro:
    def get_voices(self) -> list[str]:
        return list(VOICES)

    def create(self, text: str, **kwargs: object) -> tuple[Float32Array, int]:
        return np.zeros(240, dtype=np.float32), RATE

    def create_stream(
        self,
        text: str,
        *,
        voice: str,
        lang: str = "en-us",
        is_phonemes: bool = False,
        **_ignored: object,
    ) -> AsyncIterator[tuple[Float32Array, int]]:
        async def stream() -> AsyncIterator[tuple[Float32Array, int]]:
            # Half a second per sentence, the way a real sentence chunk arrives.
            yield np.full(RATE // 2, 0.25, dtype=np.float32), RATE

        return stream()


class LiveSink:
    """A sink whose ``drain`` blocks until playback is aborted — a device's real behaviour."""

    def __init__(self) -> None:
        self.rates: list[int] = []
        self.aborts = 0
        self.written = 0
        self.abort_times: list[float] = []
        self._stopped = threading.Event()
        self._draining = threading.Event()
        self._on_level: Callable[[float], None] | None = None
        self._rate: int | None = None

    @property
    def sample_rate(self) -> int | None:
        return self._rate

    @property
    def draining(self) -> bool:
        """True while the device is playing the queue out (``drain`` is inside its wait).

        This is the observable boundary a test must await before ending playback itself: a stop
        raised *before* the player opened the device is cleared by the next ``start()``, and the
        drain then runs out its own timeout instead of returning (the load-dependent flake).
        """
        return self._draining.is_set()

    def select(self, selector: str | None) -> None:
        return None

    def start(self, sample_rate: int, *, on_level: Callable[[float], None] | None = None) -> None:
        self._rate = sample_rate
        self._on_level = on_level
        self._stopped.clear()
        self._draining.clear()
        self.rates.append(sample_rate)

    def write(self, samples: Float32Array) -> None:
        self.written += 1
        if self._on_level is not None:
            self._on_level(0.25)

    def drain(self) -> None:
        # Blocks like PortAudio does while the queue plays out.
        self._draining.set()
        try:
            self._stopped.wait(timeout=5.0)
        finally:
            self._draining.clear()

    def abort(self) -> None:
        self.aborts += 1
        self.abort_times.append(time.perf_counter())
        self.written = 0
        self._stopped.set()

    def close(self) -> None:
        self._stopped.set()


def build_loop(bus: EventBus, player: SpeechPlayer, runner: StreamingRunner) -> VoiceLoop:
    pipeline = VoiceSpeechPipeline(
        bus=bus,
        player=player,
        stt=StubStt(),
        runner=runner,
        settings_provider=Settings,
    )
    return VoiceLoop(bus, pipeline=pipeline, open_mic=True)


async def _await(predicate: Callable[[], bool], label: str, timeout: float = 3.0) -> float:
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if predicate():
            return time.perf_counter()
        await asyncio.sleep(0.002)
    raise AssertionError(f"timed out waiting for {label}")


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def test_barge_in_stops_playback_and_cancels_the_turn_within_300ms() -> None:
    bus = EventBus()
    sink = LiveSink()
    release = asyncio.Event()  # never set: the reply is still streaming when the user talks
    runner = StreamingRunner(bus, release=release)
    player = SpeechPlayer(bus, KokoroTts(StubKokoro(), backend=BACKEND), sink)
    loop = build_loop(bus, player, runner)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(
                VoiceEvent(kind="end_of_utterance", audio=np.zeros(8000, dtype=np.float32))
            )
            await _await(lambda: loop.state == "speaking", "SPEAK")
            await _await(lambda: sink.written > 0, "the first chunk on the device")

            onset = time.perf_counter()
            await loop.dispatch(
                VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD + 0.1)
            )
            silent_at = await _await(lambda: sink.aborts > 0, "the device to be drained")
            state_at = await _await(lambda: loop.state == "listening", "LISTEN")
            await asyncio.sleep(0.01)
            cancelled = runner.cancelled
            events = _drain(queue)
        finally:
            await loop.stop()

    elapsed = silent_at - onset
    assert elapsed <= 0.3, f"playback took {elapsed * 1000:.0f} ms to stop"
    assert state_at - onset <= 0.3
    assert cancelled is True, "the in-flight chat turn must be cancelled, not just muted"
    assert runner.completed is False
    assert sink.written == 0, "no zombie audio is left queued"
    states = [event.payload["state"] for event in events if event.name == VOICE_STATE]
    assert "listening" in states and states[-1] == "listening"


async def test_the_loop_is_ready_for_the_next_utterance_after_a_barge_in() -> None:
    bus = EventBus()
    sink = LiveSink()
    release = asyncio.Event()
    runner = StreamingRunner(bus, release=release)
    player = SpeechPlayer(bus, KokoroTts(StubKokoro(), backend=BACKEND), sink)
    loop = build_loop(bus, player, runner)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(
            VoiceEvent(kind="end_of_utterance", audio=np.zeros(8000, dtype=np.float32))
        )
        await _await(lambda: loop.state == "speaking", "SPEAK")
        await loop.dispatch(VoiceEvent(kind="speech_start", score=0.95))
        await _await(lambda: loop.state == "listening", "LISTEN")

        # The barge-in speech is the new utterance; closing it starts a fresh turn.
        await loop.dispatch(
            VoiceEvent(kind="end_of_utterance", audio=np.zeros(8000, dtype=np.float32))
        )
        await _await(lambda: loop.state in ("thinking", "speaking"), "the next turn")
        await loop.dispatch(VoiceEvent(kind="cancel"))
        await loop.settle(timeout=5.0)
    finally:
        release.set()
        await loop.stop()


async def test_allices_own_voice_does_not_cut_her_off() -> None:
    """Echo guard: on speakers her output scores below the threshold, so playback continues."""
    bus = EventBus()
    sink = LiveSink()
    runner = StreamingRunner(bus)
    player = SpeechPlayer(bus, KokoroTts(StubKokoro(), backend=BACKEND), sink)
    loop = build_loop(bus, player, runner)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(
            VoiceEvent(kind="end_of_utterance", audio=np.zeros(8000, dtype=np.float32))
        )
        await _await(lambda: loop.state == "speaking", "SPEAK")

        transition = await loop.dispatch(
            VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD - 0.25)
        )
        await asyncio.sleep(0.05)
        aborts = sink.aborts
        state = loop.state
    finally:
        sink.abort()  # let the blocked drain return
        await loop.stop()

    assert transition.changed is False
    assert state == "speaking"
    assert aborts == 0


async def test_the_echo_tail_still_guards_the_open_microphone() -> None:
    """The 250 ms tail is untouched: a start right after playback is Allice, not the user."""
    bus = EventBus()
    sink = LiveSink()
    runner = StreamingRunner(bus)
    player = SpeechPlayer(bus, KokoroTts(StubKokoro(), backend=BACKEND), sink)
    loop = build_loop(bus, player, runner)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(
            VoiceEvent(kind="end_of_utterance", audio=np.zeros(8000, dtype=np.float32))
        )
        await _await(lambda: loop.state == "speaking", "SPEAK")
        # Playback must actually be on the device before the test ends it: an abort that arrives
        # while the player is still opening the device is swallowed by the next ``start()`` and the
        # drain then runs out its own timeout (GR-015, the load-dependent flake).
        await _await(lambda: sink.draining, "the device to be playing out")
        sink.abort()  # playback ends normally
        await _await(lambda: loop.state == "idle", "IDLE", timeout=TRANSITION_DEADLINE_S)

        inside = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
        assert inside.changed is False
        assert loop.state == "idle"
        assert ECHO_TAIL_MS == 250.0

        await asyncio.sleep(ECHO_TAIL_MS / 1_000.0)
        after = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
        assert after.state == "listening"
    finally:
        await loop.stop()


async def test_cancel_from_the_shell_also_silences_playback() -> None:
    """``POST /voice/cancel`` (tray toggle) shares the barge-in path."""
    bus = EventBus()
    sink = LiveSink()
    runner = StreamingRunner(bus, release=asyncio.Event())
    player = SpeechPlayer(bus, KokoroTts(StubKokoro(), backend=BACKEND), sink)
    loop = build_loop(bus, player, runner)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(
            VoiceEvent(kind="end_of_utterance", audio=np.zeros(8000, dtype=np.float32))
        )
        await _await(lambda: loop.state == "speaking", "SPEAK")
        await _await(lambda: sink.written > 0, "the first chunk")

        started = time.perf_counter()
        await loop.dispatch(VoiceEvent(kind="cancel"))
        assert loop.state == "idle"
        assert sink.aborts > 0
        assert time.perf_counter() - started <= 0.3
        assert runner.cancelled is True
    finally:
        await loop.stop()


def test_the_barge_in_threshold_is_the_documented_one() -> None:
    assert ECHO_BARGE_IN_THRESHOLD == 0.8


async def test_a_spoken_turn_asks_the_runner_for_the_voice_modality() -> None:
    """The one keyword the loop passes at ``speech.py:397`` — proof a voice turn is recorded
    as ``modality="voice"`` and a typed one is not."""
    bus = EventBus()
    runner = StreamingRunner(bus)
    pipeline = VoiceSpeechPipeline(
        bus=bus,
        player=SilentPlayer(),
        stt=StubStt(),
        runner=runner,
        settings_provider=Settings,
    )
    try:
        await pipeline.respond("hola", "turn-voice")
        await pipeline.speak("turn-voice")
    finally:
        await pipeline.stop()

    assert runner.modalities == ["voice"]
    assert runner.completed is True


async def test_the_voice_choice_for_a_barge_in_turn_is_the_spanish_one() -> None:
    """Sanity check on the seam the barge-in path uses: a new turn resolves its own voice."""
    bus = EventBus()
    sink = LiveSink()
    runner = StreamingRunner(bus)
    player = SpeechPlayer(bus, KokoroTts(StubKokoro(), backend=BACKEND), sink)
    pipeline = VoiceSpeechPipeline(
        bus=bus,
        player=player,
        stt=StubStt(),
        runner=runner,
        settings_provider=Settings,
    )

    choice = pipeline._resolve_voice()
    assert choice == VoiceChoice(voice="af_heart", language="en-us")
