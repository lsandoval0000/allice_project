"""Latency instrumentation (node 5.2): the stopwatch, the rolling window, and the wiring.

Three layers are proven here:

* :class:`~allice_core.voice.latency.TurnStopwatch` and
  :class:`~allice_core.voice.latency.LatencyRecorder` are **pure**: an injected clock, hand-driven
  marks, exact numbers. No model, no device, no microphone, no sleeping.
* :class:`~allice_core.voice.loop.FrameProcessor` stamps the real end-of-utterance anchor on the
  wall clock, from a scripted VAD stream (:class:`VadGate` is the shipped rule) — so ``eou_ms`` is
  a measurement of the 700 ms silence wait, not a constant copied from the config.
* The **wiring** runs the real loop, the real speak pipeline and the real player, with only the
  three hardware/model seams faked (Kokoro, the output sink, the chat model). Each turn must emit
  exactly one ``backend.latency`` event whose payload is the record the window then summarises,
  and the four exit paths (ok / failed / cancelled / barged-in) must each report their status.

Wall-clock values in the wiring tests are not asserted beyond ordering: ``asyncio`` scheduling is
not deterministic. Exact-number assertions live in the pure tests, where they belong.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Callable, Sequence

import numpy as np
import pytest

from allice_core.agent import ChatMessage
from allice_core.config import Settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_LATENCY,
    REPLY_DELTA,
    REPLY_DONE,
    TRANSCRIPT_FINAL,
    Event,
    LatencyStatus,
    ReplyDelta,
    ReplyDone,
)
from allice_core.voice.audio import FRAME_MS, FRAME_SAMPLES, Float32Array
from allice_core.voice.latency import (
    LATENCY_METRICS,
    LATENCY_WINDOW,
    LatencyRecorder,
    LatencyStats,
    MetricStats,
    TurnStopwatch,
    percentile,
)
from allice_core.voice.loop import FrameProcessor, VoiceEvent, VoiceLoop
from allice_core.voice.speech import VoiceSpeechPipeline
from allice_core.voice.stt import Transcription
from allice_core.voice.tts import KokoroTts, SpeechPlayer, TtsBackend
from allice_core.voice.vad import VadGate, VadSignal

RATE = 24_000
BACKEND = TtsBackend(model="82m", voices=1, providers=("CPUExecutionProvider",))

#: The five marks the sub-plan names, plus the two that split the TTS time.
NAMED_MARKS = ("eou_ms", "stt_ms", "llm_first_ms", "tts_first_ms", "total_ms")


class FakeClock:
    """A monotonic clock the test sets by hand (seconds)."""

    def __init__(self, now: float = 1_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def set(self, now: float) -> None:
        self.now = now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# --------------------------------------------------------------------------- pure: stopwatch


def test_the_stopwatch_measures_every_mark_from_the_injected_clock() -> None:
    """One turn, hand-placed on the clock: every mark is ``end - start``, to 0.1 ms."""
    clock = FakeClock(1_000.0)
    watch = TurnStopwatch(
        "turn-1",
        clock=clock,
        voiced_at=1_000.000,
        decided_at=1_000.704,
    )

    clock.set(1_001.700)
    watch.mark("stt_done")
    clock.set(1_001.705)
    watch.mark("final")
    clock.set(1_001.900)
    watch.mark("llm_first")
    clock.set(1_003.200)
    watch.mark("tts_synth")
    clock.set(1_003.320)
    watch.mark("tts_first")

    record = watch.resolve(status="ok")

    assert record.eou_ms == 704.0
    assert record.stt_ms == 996.0
    assert record.llm_first_ms == 195.0
    assert record.tts_first_ms == 1_615.0
    assert record.tts_synth_ms == 1_300.0
    assert record.playback_start_ms == 120.0
    # total is anchored on the last voiced frame, not on the EOU decision or the turn start.
    assert record.total_ms == 3_320.0
    assert record.status == "ok"
    assert record.detail is None
    assert record.recorded_at.endswith("Z") or "+00:00" in record.recorded_at


def test_total_ms_starts_at_the_last_voiced_frame_not_at_the_turn() -> None:
    clock = FakeClock()
    watch = TurnStopwatch("t", clock=clock, voiced_at=clock.now, decided_at=clock.now + 0.704)
    clock.advance(1.0)
    watch.mark("tts_first")

    record = watch.resolve(status="ok")

    assert record.eou_ms == 704.0
    assert record.total_ms == 1_000.0, "the EOU wait is inside the total, by definition"


def test_without_vad_stamps_the_turn_start_is_the_anchor() -> None:
    """A hand-driven turn (no frame processor) still gets a total, from its own start."""
    clock = FakeClock()
    watch = TurnStopwatch("t", clock=clock)
    clock.advance(0.5)
    watch.mark("tts_first")

    record = watch.resolve(status="ok")

    assert record.eou_ms is None
    assert record.total_ms == 500.0


def test_a_turn_that_never_reached_audio_has_no_tts_or_total_marks() -> None:
    clock = FakeClock()
    watch = TurnStopwatch("t", clock=clock, voiced_at=clock.now, decided_at=clock.now)
    clock.advance(0.9)
    watch.mark("stt_done")

    record = watch.resolve(status="failed", detail="no speech recognised")

    assert record.stt_ms == 900.0
    assert (record.llm_first_ms, record.tts_first_ms, record.total_ms) == (None, None, None)
    assert (record.tts_synth_ms, record.playback_start_ms) == (None, None)
    assert record.detail == "no speech recognised"


def test_the_first_stamp_of_a_mark_wins() -> None:
    clock = FakeClock()
    watch = TurnStopwatch("t", clock=clock, voiced_at=clock.now, decided_at=clock.now)
    clock.set(1_001.0)
    watch.mark("final")
    clock.set(1_005.0)
    watch.mark("final")
    clock.set(1_006.0)
    watch.mark("tts_first")

    record = watch.resolve(status="ok")

    assert record.tts_first_ms == 5_000.0, "a repeated mark must not move the boundary"


def test_the_payload_carries_the_five_named_marks_and_the_status() -> None:
    clock = FakeClock()
    watch = TurnStopwatch("turn-9", clock=clock, voiced_at=clock.now, decided_at=clock.now + 0.7)
    clock.advance(0.3)
    watch.mark("stt_done")
    clock.advance(0.1)
    watch.mark("final")
    clock.advance(0.2)
    watch.mark("llm_first")
    clock.advance(0.4)
    watch.mark("tts_synth")
    clock.advance(0.05)
    watch.mark("tts_first")

    payload = watch.resolve(status="ok").payload()

    assert set(payload) == {
        "turnId",
        "status",
        "recordedAt",
        "eou_ms",
        "stt_ms",
        "llm_first_ms",
        "tts_first_ms",
        "total_ms",
        "tts_synth_ms",
        "playback_start_ms",
        "detail",
    }
    assert payload["turnId"] == "turn-9"
    fields: dict[str, object] = dict(payload)
    for name in NAMED_MARKS:
        assert isinstance(fields[name], float), name


def test_describe_names_every_mark_for_the_log_line() -> None:
    clock = FakeClock()
    watch = TurnStopwatch("t", clock=clock, voiced_at=clock.now, decided_at=clock.now + 0.704)
    clock.advance(1.0)
    watch.mark("stt_done")
    watch.mark("tts_first")

    line = watch.resolve(status="ok").describe()

    for name in LATENCY_METRICS:
        assert name in line
    assert "status=ok" in line


# --------------------------------------------------------------------------- pure: percentiles


def test_percentile_is_nearest_rank() -> None:
    assert percentile([], 0.5) is None
    assert percentile([42.0], 0.95) == 42.0
    assert percentile([400.0, 100.0, 300.0, 200.0], 0.50) == 200.0
    assert percentile([400.0, 100.0, 300.0, 200.0], 0.95) == 400.0
    assert percentile([5.0, 1.0, 3.0], 0.5) == 3.0
    # p95 of ten turns is the slowest of the ten: what a budget talks about.
    assert percentile([float(value) for value in range(1, 11)], 0.95) == 10.0
    with pytest.raises(ValueError):
        percentile([1.0], 1.5)


def test_metric_stats_summarise_or_stay_empty() -> None:
    assert MetricStats.of([]) == MetricStats()

    stats = MetricStats.of([900.0, 950.0, 1_000.0])

    assert (stats.count, stats.p50, stats.p95) == (3, 950.0, 1_000.0)
    assert (stats.minimum, stats.maximum) == (900.0, 1_000.0)


# --------------------------------------------------------------------------- pure: the window


def _record(
    recorder: LatencyRecorder,
    clock: FakeClock,
    turn_id: str,
    *,
    total_ms: float = 100.0,
    status: LatencyStatus = "ok",
) -> None:
    """Record one turn whose ``total_ms`` is exactly ``total_ms`` (0.1 ms resolution)."""
    recorder.begin(turn_id, voiced_at=clock.now, decided_at=clock.now)
    clock.advance(0.010)
    recorder.mark(turn_id, "stt_done")
    clock.advance(0.010)
    recorder.mark(turn_id, "final")
    clock.advance(0.010)
    recorder.mark(turn_id, "llm_first")
    clock.advance(0.010)
    recorder.mark(turn_id, "tts_synth")
    clock.advance((total_ms - 40.0) / 1_000.0)
    recorder.mark(turn_id, "tts_first")
    recorder.finish(turn_id, status=status)


def test_the_window_is_a_bounded_ring_of_the_newest_turns() -> None:
    clock = FakeClock()
    recorder = LatencyRecorder(window=3, clock=clock)

    for index in range(5):
        _record(recorder, clock, f"t{index}")

    stats = recorder.stats(limit=10)

    assert stats.window == 3
    assert stats.recorded == 3, "the ring drops the oldest turn instead of growing"
    assert [turn.turn_id for turn in stats.turns] == ["t4", "t3", "t2"]


def test_the_turns_list_is_capped_by_the_limit_and_newest_first() -> None:
    clock = FakeClock()
    recorder = LatencyRecorder(clock=clock)
    for index in range(4):
        _record(recorder, clock, f"t{index}")

    stats = recorder.stats(limit=2)

    assert [turn.turn_id for turn in stats.turns] == ["t3", "t2"]
    assert stats.recorded == 4, "the cap applies to the returned records, not to the window"


def test_only_ok_turns_reach_the_percentiles_but_every_turn_is_kept() -> None:
    clock = FakeClock()
    recorder = LatencyRecorder(clock=clock)

    _record(recorder, clock, "fast", total_ms=900.0)
    _record(recorder, clock, "slow", total_ms=950.0)
    _record(recorder, clock, "failed", total_ms=9_000.0, status="failed")
    _record(recorder, clock, "cancelled", total_ms=50.0, status="cancelled")
    _record(recorder, clock, "barged-in", total_ms=60.0, status="barged-in")

    stats = recorder.stats()

    assert stats.recorded == 5
    assert stats.count == 2, "failed/cancelled/barged-in turns must not pollute the series"
    assert stats.metrics["total_ms"].p50 == 900.0
    assert stats.metrics["total_ms"].p95 == 950.0
    assert stats.statuses == {"ok": 2, "failed": 1, "cancelled": 1, "barged-in": 1}
    assert [turn.status for turn in stats.turns] == [
        "barged-in",
        "cancelled",
        "failed",
        "ok",
        "ok",
    ]
    assert [turn.turn_id for turn in stats.turns] == [
        "barged-in",
        "cancelled",
        "failed",
        "slow",
        "fast",
    ]


def test_a_metric_without_values_is_skipped_not_counted_as_zero() -> None:
    """A silent turn (no synthesis) is an ``ok`` turn with no ``tts_first_ms``."""
    clock = FakeClock()
    recorder = LatencyRecorder(clock=clock)
    recorder.begin("silent", voiced_at=clock.now, decided_at=clock.now + 0.1)
    clock.advance(0.5)
    recorder.mark("silent", "stt_done")
    recorder.finish("silent", status="ok")

    stats = recorder.stats()

    assert stats.count == 1
    assert stats.metrics["stt_ms"].count == 1
    assert stats.metrics["eou_ms"].count == 1
    assert stats.metrics["total_ms"] == MetricStats()
    assert stats.metrics["tts_first_ms"] == MetricStats()


def test_a_mark_after_the_turn_closed_is_ignored() -> None:
    clock = FakeClock()
    recorder = LatencyRecorder(clock=clock)
    recorder.begin("t", voiced_at=clock.now, decided_at=clock.now)
    recorder.finish("t", status="ok")

    clock.advance(1.0)
    recorder.mark("t", "tts_first")  # a late device callback, or a preview

    stats = recorder.stats()
    assert stats.recorded == 1
    assert stats.turns[0].tts_first_ms is None
    assert recorder.open_turns == 0


def test_an_empty_recorder_reports_a_well_formed_series() -> None:
    stats = LatencyRecorder().stats()

    assert (stats.count, stats.recorded, stats.window) == (0, 0, LATENCY_WINDOW)
    assert stats.turns == ()
    assert stats.updated_at is None
    assert stats.statuses == {}
    assert set(stats.metrics) == set(LATENCY_METRICS)
    assert all(metric == MetricStats() for metric in stats.metrics.values())


def test_empty_keeps_the_metric_keys_so_a_surface_never_special_cases_it() -> None:
    stats = LatencyStats.empty(detail="voice is disabled in this process")

    assert stats.detail == "voice is disabled in this process"
    assert stats.window == 0
    assert set(stats.metrics) == set(LATENCY_METRICS)


def test_finish_all_closes_what_shutdown_interrupts() -> None:
    clock = FakeClock()
    recorder = LatencyRecorder(clock=clock)
    recorder.begin("a", voiced_at=clock.now, decided_at=clock.now)
    recorder.begin("b", voiced_at=clock.now, decided_at=clock.now)

    records = recorder.finish_all(status="cancelled", detail="voice stopped")

    assert {record.turn_id for record in records} == {"a", "b"}
    assert all(record.status == "cancelled" for record in records)
    assert recorder.open_turns == 0


def test_a_zero_window_is_refused() -> None:
    with pytest.raises(ValueError):
        LatencyRecorder(window=0)


def test_marks_from_several_threads_stay_on_their_own_turn() -> None:
    """The player stamps from PortAudio's callback thread; the loop reads from the event loop."""
    recorder = LatencyRecorder(window=64, clock=time.monotonic)

    def worker(index: int) -> None:
        for turn in range(4):
            turn_id = f"{index}-{turn}"
            recorder.begin(turn_id)
            recorder.mark(turn_id, "stt_done")
            recorder.mark(turn_id, "tts_first")
            recorder.finish(turn_id, status="ok")

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    stats = recorder.stats(limit=64)

    assert stats.recorded == 32
    assert stats.count == 32
    assert all(turn.total_ms is not None for turn in stats.turns)
    assert all(turn.stt_ms is not None for turn in stats.turns)
    assert recorder.open_turns == 0


# --------------------------------------------------------------------------- the EOU stamp


class ScriptedVad:
    """A :class:`VadStream` over the shipped gate: probabilities in, signals out, no model."""

    def __init__(self, probabilities: Sequence[float]) -> None:
        self._gate = VadGate()
        self._probabilities = tuple(probabilities)
        self._index = 0

    @property
    def gate(self) -> VadGate:
        return self._gate

    @property
    def ready(self) -> bool:
        return True

    def reset(self) -> None:
        self._gate.reset()
        self._index = 0

    def push(
        self, frame: Float32Array, *, timestamp_ms: float
    ) -> tuple[float, tuple[VadSignal, ...]]:
        probability = self._probabilities[min(self._index, len(self._probabilities) - 1)]
        self._index += 1
        return probability, self._gate.process(probability, timestamp_ms=timestamp_ms)


def test_the_frame_processor_stamps_the_end_of_utterance_on_the_wall_clock() -> None:
    """``eou_ms`` is the 700 ms silence wait as it elapsed, not the configured constant."""
    clock = FakeClock()
    voiced = [0.9] * 6
    silence = [0.0] * 40
    processor = FrameProcessor(
        vad=ScriptedVad(voiced + silence),
        clock=clock,
    )

    events: list[VoiceEvent] = []
    for _ in range(len(voiced) + len(silence)):
        clock.advance(FRAME_MS / 1_000.0)
        events.extend(processor.process(np.zeros(FRAME_SAMPLES, dtype=np.float32)))

    end = next(event for event in events if event.kind == "end_of_utterance")
    assert end.voiced_at is not None
    assert end.created_at is not None
    assert end.audio is not None and end.audio.size > 0
    assert end.voiced_at == pytest.approx(1_000.0 + 6 * FRAME_MS / 1_000.0)
    # 700 ms of silence needs 22 frames of 32 ms, so the decision lands 704 ms after the last
    # voiced frame — the quantisation is real and is what the record must show.
    assert round((end.created_at - end.voiced_at) * 1_000.0) == 704


def test_the_frame_processor_does_not_stamp_a_mid_utterance_pause() -> None:
    clock = FakeClock()
    processor = FrameProcessor(vad=ScriptedVad([0.9] * 6 + [0.0] * 10), clock=clock)

    events: list[VoiceEvent] = []
    for _ in range(16):
        clock.advance(FRAME_MS / 1_000.0)
        events.extend(processor.process(np.zeros(FRAME_SAMPLES, dtype=np.float32)))

    assert [event.kind for event in events].count("end_of_utterance") == 0
    assert all(event.created_at is None for event in events)


# --------------------------------------------------------------------------- wiring


class StubStt:
    """Recognition stand-in (the fake model seam)."""

    def __init__(self, text: str | None = "what time is it") -> None:
        self.text = text

    @property
    def available(self) -> bool:
        return True

    def transcribe(self, audio: Float32Array) -> Transcription:
        return Transcription(text=self.text or "", language="en")


class StreamingRunner:
    """Publishes one sentence and finishes: the shortest honest chat turn."""

    def __init__(self, bus: EventBus, text: str = "It is nine in the morning. ") -> None:
        self._bus = bus
        self._text = text

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
        *,
        modality: str = "chat",
    ) -> None:
        await asyncio.sleep(0.01)
        await self._bus.publish(REPLY_DELTA, ReplyDelta(turnId=turn_id, text=self._text))
        await asyncio.sleep(0.01)
        await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))


class GatedRunner(StreamingRunner):
    """Publishes a sentence, then holds the turn open so a cancel/barge-in has something to cut."""

    def __init__(self, bus: EventBus) -> None:
        super().__init__(bus)
        self.release = asyncio.Event()
        self.cancelled = False

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
        *,
        modality: str = "chat",
    ) -> None:
        try:
            await self._bus.publish(
                REPLY_DELTA, ReplyDelta(turnId=turn_id, text="It is nine in the morning. ")
            )
            await self.release.wait()
            await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class StubKokoro:
    """Kokoro stand-in: one 200 ms chunk per sentence."""

    def get_voices(self) -> list[str]:
        return ["af_heart"]

    def create(self, text: str, **kwargs: object) -> tuple[Float32Array, int]:
        return np.zeros(240, dtype=np.float32), RATE

    def create_stream(
        self,
        text: str,
        *,
        voice: str = "af_heart",
        lang: str = "en-us",
        is_phonemes: bool = False,
        **_ignored: object,
    ) -> AsyncIterator[tuple[Float32Array, int]]:
        async def stream() -> AsyncIterator[tuple[Float32Array, int]]:
            yield np.full(RATE // 5, 0.25, dtype=np.float32), RATE

        return stream()


class LevelSink:
    """An output device that reports a played block when it is written (like the callback does)."""

    def __init__(self) -> None:
        self._on_level: Callable[[float], None] | None = None
        self.written = 0
        self.aborts = 0

    @property
    def sample_rate(self) -> int | None:
        return RATE

    def select(self, selector: str | None) -> None:
        return None

    def start(self, sample_rate: int, *, on_level: Callable[[float], None] | None = None) -> None:
        self._on_level = on_level

    def write(self, samples: Float32Array) -> None:
        self.written += 1
        if self._on_level is not None:
            self._on_level(0.25)

    def drain(self) -> None:
        return None

    def abort(self) -> None:
        self.aborts += 1

    def close(self) -> None:
        return None


class BlockingSink(LevelSink):
    """A device whose ``drain`` blocks until playback is aborted — a turn that is still playing."""

    def __init__(self) -> None:
        super().__init__()
        self._stopped = threading.Event()

    def drain(self) -> None:
        self._stopped.wait(5.0)

    def abort(self) -> None:
        super().abort()
        self._stopped.set()


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def _build_loop(
    bus: EventBus,
    recorder: LatencyRecorder,
    *,
    stt: StubStt | None = None,
    runner: StreamingRunner | None = None,
    sink: LevelSink | None = None,
) -> tuple[VoiceLoop, LevelSink, StreamingRunner]:
    device = sink if sink is not None else LevelSink()
    chat = runner if runner is not None else StreamingRunner(bus)
    player = SpeechPlayer(
        bus,
        KokoroTts(StubKokoro(), backend=BACKEND),
        device,
        latency=recorder,
    )
    pipeline = VoiceSpeechPipeline(
        bus=bus,
        player=player,
        stt=stt if stt is not None else StubStt(),
        runner=chat,
        settings_provider=Settings,
        latency=recorder,
    )
    return VoiceLoop(bus, pipeline=pipeline, latency=recorder), device, chat


async def _await(predicate: Callable[[], bool], label: str, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"timed out waiting for {label}")


async def test_a_full_turn_publishes_one_latency_event_with_every_mark() -> None:
    bus = EventBus()
    recorder = LatencyRecorder()
    loop, _sink, _runner = _build_loop(bus, recorder)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            now = time.monotonic()
            await loop.dispatch(
                VoiceEvent(
                    kind="end_of_utterance",
                    audio=np.zeros(8_000, dtype=np.float32),
                    created_at=now,
                    voiced_at=now - 0.704,
                )
            )
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    latencies = [event for event in events if event.name == BACKEND_LATENCY]
    assert len(latencies) == 1, "exactly one backend.latency per turn"
    published: dict[str, object] = dict(latencies[0].payload)
    final = next(event for event in events if event.name == TRANSCRIPT_FINAL)
    record = recorder.stats().turns[0]

    # The event carries exactly the record the window summarised.
    assert published == dict(record.payload())
    assert published["turnId"] == final.payload["turnId"]
    assert published["status"] == "ok"
    assert record.eou_ms == 704.0
    assert record.stt_ms is not None
    assert record.llm_first_ms is not None
    assert record.tts_first_ms is not None
    assert record.total_ms is not None
    assert record.tts_synth_ms is not None
    assert record.playback_start_ms is not None
    assert (
        min(
            record.stt_ms,
            record.llm_first_ms,
            record.tts_first_ms,
            record.tts_synth_ms,
            record.playback_start_ms,
        )
        >= 0.0
    )
    assert record.total_ms >= record.tts_first_ms
    assert record.total_ms >= 704.0

    stats = recorder.stats()
    assert (stats.count, stats.recorded) == (1, 1)
    assert stats.turns[0].turn_id == record.turn_id
    assert stats.metrics["total_ms"].p50 == record.total_ms
    assert recorder.open_turns == 0


async def test_a_turn_with_nothing_recognised_is_recorded_as_failed() -> None:
    bus = EventBus()
    recorder = LatencyRecorder()
    loop, _sink, _runner = _build_loop(bus, recorder, stt=StubStt(text=None))

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    payload = next(event for event in events if event.name == BACKEND_LATENCY).payload

    assert payload["status"] == "failed"
    assert payload["detail"] == "no speech recognised"
    assert payload["eou_ms"] is None, "a hand-dispatched EOU carries no VAD stamps"
    assert payload["stt_ms"] is not None
    assert (payload["llm_first_ms"], payload["tts_first_ms"], payload["total_ms"]) == (
        None,
        None,
        None,
    )
    assert recorder.stats().count == 0, "a failed turn must not pollute the percentiles"
    assert recorder.stats().statuses == {"failed": 1}


async def test_cancel_from_the_shell_is_recorded_as_cancelled_and_excluded() -> None:
    bus = EventBus()
    recorder = LatencyRecorder()
    loop, sink, _runner = _build_loop(bus, recorder, runner=GatedRunner(bus), sink=BlockingSink())

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(
                VoiceEvent(kind="end_of_utterance", audio=np.zeros(8_000, dtype=np.float32))
            )
            await _await(lambda: loop.state == "speaking" and sink.written > 0, "playback")
            await loop.dispatch(VoiceEvent(kind="cancel"))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    record = recorder.stats().turns[0]

    assert [event.name for event in events].count(BACKEND_LATENCY) == 1
    assert record.status == "cancelled"
    assert record.detail is not None and "cancelled" in record.detail
    assert record.tts_first_ms is not None, "audio did start; the record must show how far"
    assert record.total_ms is not None

    stats = recorder.stats()
    assert stats.statuses == {"cancelled": 1}
    assert stats.count == 0


async def test_a_barge_in_is_recorded_with_its_own_status() -> None:
    bus = EventBus()
    recorder = LatencyRecorder()
    loop, sink, _runner = _build_loop(bus, recorder, runner=GatedRunner(bus), sink=BlockingSink())

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(
                VoiceEvent(kind="end_of_utterance", audio=np.zeros(8_000, dtype=np.float32))
            )
            await _await(lambda: loop.state == "speaking" and sink.written > 0, "playback")
            await loop.dispatch(VoiceEvent(kind="speech_start", score=0.93))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    payload = next(event for event in events if event.name == BACKEND_LATENCY).payload

    assert payload["status"] == "barged-in"
    assert payload["detail"] == "barge-in at vad 0.93"
    assert payload["tts_first_ms"] is not None

    stats = recorder.stats()
    assert stats.statuses == {"barged-in": 1}
    assert stats.count == 0
    assert stats.metrics["total_ms"] == MetricStats()


async def test_the_loop_stop_reports_a_turn_it_interrupted() -> None:
    """Shutdown must not lose the turn in flight: it is recorded as cancelled."""
    bus = EventBus()
    recorder = LatencyRecorder()
    loop, sink, _runner = _build_loop(bus, recorder, runner=GatedRunner(bus), sink=BlockingSink())

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(
                VoiceEvent(kind="end_of_utterance", audio=np.zeros(8_000, dtype=np.float32))
            )
            await _await(lambda: loop.state == "speaking" and sink.written > 0, "playback")
        finally:
            await loop.stop()
        events = _drain(queue)

    payloads = [event.payload for event in events if event.name == BACKEND_LATENCY]

    assert len(payloads) == 1
    assert payloads[0]["status"] == "cancelled"
    assert payloads[0]["detail"] == "voice stopped"
    assert recorder.stats().recorded == 1


async def test_the_latency_event_and_the_window_agree() -> None:
    """Two turns: each published record is the one the rolling window summarises."""
    bus = EventBus()
    recorder = LatencyRecorder()
    loop, _sink, _runner = _build_loop(bus, recorder)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            for _ in range(2):
                await loop.dispatch(VoiceEvent(kind="manual_listen"))
                now = time.monotonic()
                await loop.dispatch(
                    VoiceEvent(
                        kind="end_of_utterance",
                        audio=np.zeros(8_000, dtype=np.float32),
                        created_at=now,
                        voiced_at=now - 0.704,
                    )
                )
                await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    published = [event.payload for event in events if event.name == BACKEND_LATENCY]
    stats = recorder.stats()

    assert len(published) == 2
    assert [turn.turn_id for turn in stats.turns] == [
        str(item["turnId"]) for item in reversed(published)
    ]
    assert stats.count == 2
    assert stats.metrics["eou_ms"].p50 == 704.0
    assert stats.metrics["total_ms"].p95 is not None
