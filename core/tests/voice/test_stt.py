"""faster-whisper wiring: the load ladder, the transcribe policy and the partial rule.

Nothing here needs a GPU, a microphone or a downloaded model. The model is a fake behind the
``ModelFactory`` seam, the audio is either synthetic or a WAV fixture, and the VAD is either a
scripted probability list or the real shipped Silero graph (CPU). The real model runs in the
``gpu``-marked tests at the bottom, which the default gate deselects.

The partial tests are the interesting half: faster-whisper has no streaming API, so "partials"
are a *decision* (when is the growing utterance worth a model pass?) plus a *driver* that keeps
only the newest snapshot. Both halves are pinned here — the decision on the audio clock, the
publication on the bus.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import pytest

from allice_core.config import load_settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TRANSCRIPT_FINAL, TRANSCRIPT_PARTIAL, Event
from allice_core.voice.assets import STT_DIRNAME, VoiceAssets, discover_assets
from allice_core.voice.audio import (
    FRAME_SAMPLES,
    SAMPLE_RATE,
    Float32Array,
    frames_from,
    read_wav,
)
from allice_core.voice.loop import (
    FrameProcessor,
    UnavailableSpeechPipeline,
    VoiceEvent,
    VoiceLoop,
)
from allice_core.voice.prefetch import main as prefetch_main
from allice_core.voice.prefetch import prefetch
from allice_core.voice.runtime import LoadedModels, VoiceRuntime, load_models
from allice_core.voice.stt import (
    BEAM_SIZE,
    COMPUTE_TYPE_LADDER,
    MIN_AUDIO_MS,
    PARTIAL_MAX_HZ,
    PARTIAL_PAUSE_MS,
    PREFETCH_COMMAND,
    PartialGate,
    SttBackend,
    SttModelError,
    SttSpeechPipeline,
    WhisperStt,
    load_whisper,
)
from allice_core.voice.vad import (
    EOU_SILENCE_MS,
    SileroVad,
    StreamingVad,
    VadGate,
    VadSignal,
)

FIXTURES = Path(__file__).parent / "fixtures"

LONG_UTTERANCE = "utterance_pauses_en.wav"


# --------------------------------------------------------------------------- fakes


class FakeSegment:
    """The one attribute :class:`WhisperStt` reads from a faster-whisper segment."""

    def __init__(self, text: str) -> None:
        self.text = text


class FakeInfo:
    """The one attribute pair :class:`WhisperStt` reads from the transcribe info object."""

    def __init__(self, language: str, probability: float) -> None:
        self.language = language
        self.language_probability = probability


class FakeModel:
    """A ``WhisperModel`` stand-in: records the calls, returns scripted segments."""

    def __init__(
        self,
        *,
        text: str = "hola mundo",
        language: str = "es",
        fail_first: int = 0,
        fail_first_detail: str = "the kernel is not available on this device",
    ) -> None:
        self.text = text
        self.language = language
        self.fail_first = fail_first
        self.fail_first_detail = fail_first_detail
        self.audios: list[int] = []
        self.kwargs: list[dict[str, object]] = []
        self._calls = 0

    def transcribe(
        self, audio: Float32Array, **kwargs: object
    ) -> tuple[list[FakeSegment], FakeInfo]:
        self._calls += 1
        self.audios.append(int(audio.size))
        self.kwargs.append(dict(kwargs))
        if self._calls <= self.fail_first:
            # Constructing the model can succeed while the first encode fails; the message decides
            # whether the ladder walks down (`the kernel …`) or stops (a missing CUDA library).
            raise RuntimeError(self.fail_first_detail)
        return [FakeSegment(f" {self.text} ")], FakeInfo(self.language, 0.99)


class FakeFactory:
    """A ``ModelFactory`` that fails the compute types a test asks it to fail."""

    def __init__(
        self,
        *,
        fail: frozenset[tuple[str, str]] = frozenset(),
        text: str = "hola mundo",
        fail_first_inference: frozenset[tuple[str, str]] = frozenset(),
        fail_first_detail: str = "the kernel is not available on this device",
        missing_library: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        self.fail = fail
        self.text = text
        self.fail_first_inference = fail_first_inference
        self.fail_first_detail = fail_first_detail
        self.missing_library = missing_library
        self.calls: list[tuple[str, str]] = []
        self.models: list[FakeModel] = []

    def __call__(self, path: str, *, device: str, compute_type: str) -> FakeModel:
        self.calls.append((device, compute_type))
        if (device, compute_type) in self.missing_library:
            # The measured message from the CPU-shape build: the DLL is not on the machine.
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        if (device, compute_type) in self.fail:
            raise RuntimeError(f"{device}/{compute_type} is not supported here")
        model = FakeModel(
            text=self.text,
            fail_first=1 if (device, compute_type) in self.fail_first_inference else 0,
            fail_first_detail=self.fail_first_detail,
        )
        self.models.append(model)
        return model


class ScriptedVad:
    """A VAD whose probabilities come from a list (the seam the processor is built around)."""

    def __init__(self, probabilities: list[float]) -> None:
        self.gate = VadGate()
        self._probabilities = probabilities
        self._index = 0

    @property
    def ready(self) -> bool:
        return True

    def reset(self) -> None:
        self.gate.reset()
        self._index = 0

    def push(
        self, frame: Float32Array, *, timestamp_ms: float
    ) -> tuple[float, tuple[VadSignal, ...]]:
        probability = (
            self._probabilities[self._index] if self._index < len(self._probabilities) else 0.0
        )
        self._index += 1
        return probability, self.gate.process(probability, timestamp_ms=timestamp_ms)


class PartialPipeline:
    """A pipeline that answers partials with the size of the audio it was given."""

    available = True

    def __init__(self, *, delay: float = 0.0) -> None:
        self.delay = delay
        self.partial_audio: list[int] = []
        self.final_audio: list[int] = []

    async def transcribe(self, audio: Float32Array) -> str | None:
        self.final_audio.append(int(audio.size))
        return "texto final"

    async def transcribe_partial(self, audio: Float32Array) -> str | None:
        self.partial_audio.append(int(audio.size))
        if self.delay:
            await asyncio.sleep(self.delay)
        return f"parcial {audio.size}"

    async def respond(self, text: str, turn_id: str) -> None:
        return None

    async def speak(self, turn_id: str) -> None:
        return None

    async def stop_speaking(self) -> None:
        return None


def _frame(value: float = 0.0) -> Float32Array:
    return np.full(FRAME_SAMPLES, value, dtype=np.float32)


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def _weights(directory: Path) -> Path:
    """Create the file set a load requires, without any real weights."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in ("model.bin", "config.json", "tokenizer.json", "vocabulary.txt"):
        (directory / name).write_bytes(b"stub")
    return directory


# --------------------------------------------------------------------------- partial rule


def test_the_partial_gate_waits_for_six_hundred_milliseconds_of_pause() -> None:
    gate = PartialGate()

    assert gate.observe(timestamp_ms=1_000.0, silence_ms=0.0) is False
    assert gate.observe(timestamp_ms=1_032.0, silence_ms=32.0) is False
    assert gate.observe(timestamp_ms=1_568.0, silence_ms=568.0) is False
    assert gate.observe(timestamp_ms=1_600.0, silence_ms=PARTIAL_PAUSE_MS) is True
    # Once per pause: the same silence must not produce a partial on every following frame.
    assert gate.observe(timestamp_ms=1_632.0, silence_ms=632.0) is False


def test_the_partial_gate_rearms_when_speech_resumes() -> None:
    gate = PartialGate()

    assert gate.observe(timestamp_ms=1_600.0, silence_ms=600.0) is True
    assert gate.observe(timestamp_ms=1_632.0, silence_ms=0.0) is False  # speech again
    assert gate.observe(timestamp_ms=2_400.0, silence_ms=600.0) is True


def test_the_partial_gate_never_publishes_faster_than_three_hertz() -> None:
    gate = PartialGate()

    assert gate.observe(timestamp_ms=632.0, silence_ms=600.0) is True
    assert gate.observe(timestamp_ms=632.0, silence_ms=0.0) is False  # speech: rearm
    # 32 ms later a second pause reaches the threshold — far too soon to publish again. That
    # pause is dropped rather than deferred: the next one carries fresher audio anyway.
    assert gate.observe(timestamp_ms=664.0, silence_ms=600.0) is False
    assert gate.observe(timestamp_ms=964.0, silence_ms=0.0) is False  # speech: rearm
    assert gate.observe(timestamp_ms=1_000.0, silence_ms=600.0) is True  # 368 ms later: fine


def test_the_partial_threshold_must_stay_below_the_end_of_utterance() -> None:
    with pytest.raises(ValueError, match="end-of-utterance"):
        PartialGate(pause_ms=EOU_SILENCE_MS)
    with pytest.raises(ValueError, match="pause_ms"):
        PartialGate(pause_ms=0.0)
    with pytest.raises(ValueError, match="max_hz"):
        PartialGate(max_hz=0.0)


def test_the_processor_emits_a_pause_event_with_the_audio_heard_so_far() -> None:
    # 10 silent frames, 20 voiced, then enough silence to cross both thresholds.
    processor = FrameProcessor(vad=ScriptedVad([0.0] * 10 + [0.9] * 20 + [0.0] * 40))

    events: list[VoiceEvent] = []
    for _ in range(70):
        events.extend(processor.process(_frame()))

    pauses = [event for event in events if event.kind == "speech_pause"]
    assert len(pauses) == 1
    pause = pauses[0]
    assert pause.audio is not None
    # The pre-roll window is 10 frames; it slid three frames while the gate waited for the
    # third voiced frame to call ``speech_start``, so the buffer is frames 4..49 of the run:
    # everything heard since (and just before) the start of the utterance, not a sliding window.
    assert pause.audio.size == 46 * FRAME_SAMPLES
    assert [event.kind for event in events].index("speech_pause") < [
        event.kind for event in events
    ].index("end_of_utterance")


def test_a_pause_shorter_than_the_threshold_emits_nothing() -> None:
    # 480 ms of silence is a sentence pause, not a phrase boundary: no partial, no close.
    processor = FrameProcessor(vad=ScriptedVad([0.0] + [0.9] * 20 + [0.0] * 15 + [0.9] * 10))

    events = [event for _ in range(46) for event in processor.process(_frame())]

    kinds = [event.kind for event in events]
    assert "speech_pause" not in kinds
    assert "end_of_utterance" not in kinds
    assert processor.utterance_active is True


def test_the_real_vad_produces_three_partials_on_the_long_fixture(assets: VoiceAssets) -> None:
    """The fixture is real speech with ~600-700 ms pauses; the shipped graph must see them."""
    assert assets.vad is not None
    clip = read_wav(FIXTURES / LONG_UTTERANCE)[0]
    processor = FrameProcessor(vad=StreamingVad(SileroVad(assets.vad)))

    events: list[VoiceEvent] = []
    for frame in frames_from(clip, frame_samples=FRAME_SAMPLES):
        events.extend(processor.process(frame))
    # Flush the trailing silence that closes the utterance.
    for _ in range(30):
        events.extend(processor.process(_frame()))

    pauses = [event for event in events if event.kind == "speech_pause"]
    eou = [event for event in events if event.kind == "end_of_utterance"]
    assert len(pauses) == 3, [event.timestamp_ms for event in pauses]
    assert len(eou) == 1
    # Every partial comes before the close, carries a strictly growing buffer, and is spaced far
    # enough apart to stay under the 3 Hz ceiling.
    assert pauses[-1].timestamp_ms < eou[0].timestamp_ms
    sizes = [event.audio.size if event.audio is not None else 0 for event in pauses]
    assert sizes == sorted(sizes) and len(set(sizes)) == 3
    gaps = [
        later.timestamp_ms - earlier.timestamp_ms for earlier, later in itertools.pairwise(pauses)
    ]
    assert min(gaps) >= 1_000.0 / PARTIAL_MAX_HZ


# --------------------------------------------------------------------------- publication


async def _loop_with(
    bus: EventBus, pipeline: PartialPipeline, *, open_mic: bool = False
) -> VoiceLoop:
    loop = VoiceLoop(bus, pipeline=pipeline, open_mic=open_mic)
    await loop.start()
    return loop


async def test_partials_are_published_under_the_utterance_id_and_the_final_closes_them() -> None:
    bus = EventBus()
    pipeline = PartialPipeline()
    loop = await _loop_with(bus, pipeline)

    with bus.subscribe() as queue:
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(1_600, np.float32)))
            await loop.settle()
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(3_200, np.float32)))
            await loop.settle()
            await loop.dispatch(
                VoiceEvent(kind="end_of_utterance", audio=np.zeros(4_800, np.float32))
            )
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    partials = [event for event in events if event.name == TRANSCRIPT_PARTIAL]
    finals = [event for event in events if event.name == TRANSCRIPT_FINAL]
    assert [event.payload["text"] for event in partials] == ["parcial 1600", "parcial 3200"]
    assert len(finals) == 1
    assert finals[0].payload["text"] == "texto final"
    # Same turnId throughout: that is what lets a surface replace instead of append.
    assert {str(event.payload["turnId"]) for event in partials + finals} == {
        str(finals[0].payload["turnId"])
    }
    # Order: partials first, then the final. Anything else would make the UI flicker back.
    names = [event.name for event in events]
    assert names.index(TRANSCRIPT_FINAL) > names.index(TRANSCRIPT_PARTIAL)
    assert pipeline.partial_audio == [1_600, 3_200]
    assert pipeline.final_audio == [4_800]


async def test_a_partial_still_running_when_the_utterance_closes_is_dropped() -> None:
    bus = EventBus()
    pipeline = PartialPipeline(delay=0.2)
    loop = await _loop_with(bus, pipeline)

    with bus.subscribe() as queue:
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(1_600, np.float32)))
            await asyncio.sleep(0.02)  # the model is working on it
            await loop.dispatch(
                VoiceEvent(kind="end_of_utterance", audio=np.zeros(4_800, np.float32))
            )
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    names = [event.name for event in events]
    assert names.count(TRANSCRIPT_PARTIAL) == 0, "a late partial must not land after the close"
    assert names.count(TRANSCRIPT_FINAL) == 1


async def test_only_the_newest_snapshot_survives_a_slow_model_pass() -> None:
    bus = EventBus()
    pipeline = PartialPipeline(delay=0.05)
    loop = await _loop_with(bus, pipeline)

    with bus.subscribe() as queue:
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(800, np.float32)))
            await asyncio.sleep(0.01)  # the first pass is now inside the model
            for size in (1_600, 2_400):
                await loop.dispatch(
                    VoiceEvent(kind="speech_pause", audio=np.zeros(size, np.float32))
                )
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    # The first pass is already in the model; the two that arrived meanwhile coalesce to the
    # newest. Never a queue of overlapping windows.
    assert [event.payload["text"] for event in events if event.name == TRANSCRIPT_PARTIAL] == [
        "parcial 800",
        "parcial 2400",
    ]
    assert pipeline.partial_audio == [800, 2_400]


async def test_a_pause_outside_listening_publishes_nothing() -> None:
    bus = EventBus()
    pipeline = PartialPipeline()
    loop = await _loop_with(bus, pipeline)

    with bus.subscribe() as queue:
        try:
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(800, np.float32)))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert pipeline.partial_audio == []
    assert [event.name for event in events].count(TRANSCRIPT_PARTIAL) == 0


async def test_without_recognition_a_pause_is_ignored_silently() -> None:
    """No model: partials must not turn into an error banner per pause."""
    bus = EventBus()
    loop = VoiceLoop(bus, pipeline=UnavailableSpeechPipeline())

    with bus.subscribe() as queue:
        try:
            await loop.start()
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(800, np.float32)))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert [event.name for event in events].count(TRANSCRIPT_PARTIAL) == 0


async def test_a_repeated_partial_with_the_same_text_is_published_once() -> None:
    bus = EventBus()
    pipeline = PartialPipeline()
    loop = await _loop_with(bus, pipeline)

    with bus.subscribe() as queue:
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(1_600, np.float32)))
            await loop.settle()
            await loop.dispatch(VoiceEvent(kind="speech_pause", audio=np.zeros(1_600, np.float32)))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert [event.name for event in events].count(TRANSCRIPT_PARTIAL) == 1


# --------------------------------------------------------------------------- load ladder


def test_the_ladder_loads_int8_on_cuda_first(tmp_path: Path) -> None:
    factory = FakeFactory()
    stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)

    assert factory.calls == [("cuda", COMPUTE_TYPE_LADDER[0])]
    assert stt.backend.device == "cuda"
    assert stt.backend.compute_type == "int8"
    assert stt.backend.degraded is False
    assert stt.backend.fallback is False
    assert stt.backend.detail == "whisper medium int8 on cuda"


def test_the_ladder_moves_down_to_float16_and_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    factory = FakeFactory(fail=frozenset({("cuda", "int8"), ("cuda", "int8_float16")}))

    with caplog.at_level(logging.WARNING, logger="allice_core.voice.stt"):
        stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)

    assert factory.calls == [("cuda", "int8"), ("cuda", "int8_float16"), ("cuda", "float16")]
    assert stt.backend.compute_type == "float16"
    assert stt.backend.degraded is False
    assert stt.backend.fallback is True
    assert "moved down the fallback ladder" in stt.backend.detail
    assert any("could not run on cuda/int8" in record.message for record in caplog.records)
    assert any("fell back to float16" in record.message for record in caplog.records)


def test_a_first_inference_that_fails_also_moves_the_ladder(tmp_path: Path) -> None:
    """Constructing a model can succeed while the first encode fails for a non-CUDA reason."""
    factory = FakeFactory(
        fail_first_inference=frozenset({("cuda", "int8"), ("cuda", "int8_float16")})
    )

    stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)

    assert factory.calls == [("cuda", "int8"), ("cuda", "int8_float16"), ("cuda", "float16")]
    assert stt.backend.compute_type == "float16"


def test_a_missing_cuda_library_stops_the_gpu_ladder_and_uses_the_cpu(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The measured 4.1 hang: a missing DLL is not a reason to try another GPU rung.

    With no ``nvidia`` tree the first encode raises ``Library cublas64_12.dll is not found or
    cannot be loaded``; the *next* rung then hung forever inside ``encode`` (418 s of
    ``mode:"loading"``). So the ladder must stop at the first missing-library failure and go
    straight to ``cpu/int8``, and the degraded detail must say so.
    """
    factory = FakeFactory(
        fail_first_inference=frozenset({("cuda", "int8")}),
        fail_first_detail="Library cublas64_12.dll is not found or cannot be loaded",
    )

    with caplog.at_level(logging.WARNING, logger="allice_core.voice.stt"):
        stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)

    assert factory.calls == [("cuda", "int8"), ("cpu", "int8")], "no second GPU rung is attempted"
    assert stt.backend.device == "cpu"
    assert stt.backend.compute_type == "int8"
    assert stt.backend.degraded is True
    assert stt.backend.detail == "whisper medium int8 on cpu (CPU fallback: degraded)"
    assert any("skipping the remaining GPU rungs" in record.message for record in caplog.records)


def test_a_missing_cuda_library_at_construction_stops_the_ladder_too(tmp_path: Path) -> None:
    """The same rule when the failure comes from the constructor rather than the warmup."""
    factory = FakeFactory(missing_library=frozenset({("cuda", "int8")}))

    stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)

    assert factory.calls == [("cuda", "int8"), ("cpu", "int8")]
    assert stt.backend.device == "cpu"
    assert "CPU fallback: degraded" in stt.backend.detail


def test_a_missing_cuda_library_without_a_cpu_rung_fails_loudly(tmp_path: Path) -> None:
    """The early stop must not swallow the error when the CPU is not allowed either."""
    factory = FakeFactory(missing_library=frozenset({("cuda", "int8")}))

    with pytest.raises(SttModelError, match="cublas64_12"):
        load_whisper(_weights(tmp_path / "medium"), factory=factory, allow_cpu_fallback=False)

    assert factory.calls == [("cuda", "int8")]


def test_the_cpu_is_the_last_resort_and_is_reported_as_degraded(tmp_path: Path) -> None:
    factory = FakeFactory(fail=frozenset({("cuda", compute) for compute in COMPUTE_TYPE_LADDER}))

    stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)

    assert factory.calls[-1] == ("cpu", "int8")
    assert stt.backend.device == "cpu"
    assert stt.backend.degraded is True
    assert "CPU fallback: degraded" in stt.backend.detail


def test_cpu_can_be_refused_so_a_gpu_only_install_fails_loudly(tmp_path: Path) -> None:
    factory = FakeFactory(fail=frozenset({("cuda", compute) for compute in COMPUTE_TYPE_LADDER}))

    with pytest.raises(SttModelError, match="could not start on any device"):
        load_whisper(_weights(tmp_path / "medium"), factory=factory, allow_cpu_fallback=False)


def test_missing_weights_name_the_prefetch_command(tmp_path: Path) -> None:
    with pytest.raises(SttModelError, match="prefetch"):
        load_whisper(tmp_path / "absent", factory=FakeFactory())


def test_incomplete_weights_name_the_missing_file(tmp_path: Path) -> None:
    directory = tmp_path / "medium"
    directory.mkdir()
    (directory / "model.bin").write_bytes(b"stub")

    with pytest.raises(SttModelError, match=r"config\.json"):
        load_whisper(directory, factory=FakeFactory())


def test_the_assets_report_recognition_separately_from_the_vad(tmp_path: Path) -> None:
    vad = tmp_path / "assets" / "vad" / "silero_vad.onnx"
    vad.parent.mkdir(parents=True)
    vad.write_bytes(b"stub")

    without = discover_assets(roots=(tmp_path / "assets",), stt_root=tmp_path / "models")
    assert without.complete is True, "the VAD alone must still load"
    assert without.stt is None
    assert without.stt_present is False

    created = tmp_path / "models" / STT_DIRNAME / "medium"
    created.mkdir(parents=True)
    (created / "model.bin").write_bytes(b"stub")
    with_stt = discover_assets(roots=(tmp_path / "assets",), stt_root=tmp_path / "models")

    assert with_stt.stt == created
    assert with_stt.signature != without.signature, "prefetching must re-trigger the load"


def test_a_missing_model_keeps_the_vad_loop_usable(assets: VoiceAssets) -> None:
    """The soft path: recognition is reported, speech detection and capture keep working."""
    models = load_models(replace(assets, stt=None))

    assert models.vad is not None
    assert models.stt is None
    assert models.stt_error is not None
    assert PREFETCH_COMMAND in models.stt_error


def test_the_prefetch_check_reports_presence_without_the_network(tmp_path: Path) -> None:
    target = tmp_path / "medium"
    # ``--kind stt``: the check must report *this* directory, not whichever models the machine's
    # real data home happens to hold (the suite redirects ALLICE_DATA_DIR at tmp_path).
    check = ["--check", "--kind", "stt", "--dir", str(target)]

    assert prefetch_main(check) == 1
    _weights(target)
    assert prefetch_main(check) == 0


def test_prefetch_is_idempotent_and_does_not_touch_the_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _weights(tmp_path / "medium")

    def explode(*args: object, **kwargs: object) -> None:
        raise AssertionError("the hub must not be contacted for a complete directory")

    monkeypatch.setattr("huggingface_hub.snapshot_download", explode)

    assert prefetch("medium", target) == target


def test_prefetch_asks_the_hub_for_the_flat_ctranslate2_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "medium"
    calls: dict[str, object] = {}

    def fake_download(**kwargs: object) -> str:
        calls.update(kwargs)
        _weights(Path(str(kwargs["local_dir"])))
        return str(kwargs["local_dir"])

    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_download)

    resolved = prefetch("medium", target)

    assert resolved == target
    assert calls["repo_id"] == "Systran/faster-whisper-medium"
    assert calls["local_dir"] == str(target)
    assert (target / "model.bin").is_file()


def test_the_models_signature_is_stable_while_nothing_changes(tmp_path: Path) -> None:
    vad = tmp_path / "assets" / "vad" / "silero_vad.onnx"
    vad.parent.mkdir(parents=True)
    vad.write_bytes(b"stub")
    stt = _weights(tmp_path / "models" / STT_DIRNAME / "medium")

    first = discover_assets(roots=(tmp_path / "assets",), stt_root=tmp_path / "models")
    second = discover_assets(roots=(tmp_path / "assets",), stt_root=tmp_path / "models")

    assert first.signature == second.signature
    assert first.stt == stt


def test_the_assets_signature_follows_an_in_place_repair(tmp_path: Path) -> None:
    """A redownload rewrites the same paths: the signature must notice, or loads never retry."""
    weights = tmp_path / "models" / STT_DIRNAME / "medium"
    weights.mkdir(parents=True)
    (weights / "model.bin").write_bytes(b"old weights")
    # The signature is computed lazily from the paths, so capture it *before* the rewrite.
    before = VoiceAssets(vad=None, missing=(), stt=weights).signature

    (weights / "model.bin").write_bytes(b"new weights, redownloaded")

    after = VoiceAssets(vad=None, missing=(), stt=weights).signature
    assert before != after, "an in-place repair must re-trigger the model load"


# --------------------------------------------------------------------------- transcribe policy


def test_transcribe_uses_the_latency_settings_and_returns_clean_text(tmp_path: Path) -> None:
    factory = FakeFactory()
    stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)
    model = factory.models[0]

    result = stt.transcribe(np.zeros(SAMPLE_RATE * 2, dtype=np.float32))

    assert result.text == "hola mundo"
    assert result.language == "es"
    assert result.language_probability == pytest.approx(0.99)
    assert model.kwargs[-1] == {
        "vad_filter": True,
        "beam_size": BEAM_SIZE,
        "condition_on_previous_text": False,
        "language": None,
    }


def test_greedy_decoding_is_the_shipped_policy() -> None:
    """Node 5.3 lever 2: one beam. A beam-2 regression here is a latency regression, not a tweak."""
    assert BEAM_SIZE == 1


def test_a_short_utterance_never_reaches_the_model(tmp_path: Path) -> None:
    factory = FakeFactory()
    stt = load_whisper(_weights(tmp_path / "medium"), factory=factory)
    model = factory.models[0]
    warmups = len(model.audios)

    result = stt.transcribe(np.zeros(int(SAMPLE_RATE * MIN_AUDIO_MS / 2_000), np.float32))

    assert result.text == ""
    assert len(model.audios) == warmups, "a click is not worth a model pass"


def test_transcribe_is_serialised_across_threads(tmp_path: Path) -> None:
    """A partial and a final can overlap; ctranslate2 sessions are not re-entrant."""
    inside = 0
    peak = 0
    guard = threading.Lock()

    class SlowModel(FakeModel):
        def transcribe(
            self, audio: Float32Array, **kwargs: object
        ) -> tuple[list[FakeSegment], FakeInfo]:
            nonlocal inside, peak
            with guard:
                inside += 1
                peak = max(peak, inside)
            try:
                time.sleep(0.02)
                return [FakeSegment(" ok ")], FakeInfo("en", 0.9)
            finally:
                with guard:
                    inside -= 1

    stt = WhisperStt(
        SlowModel(), backend=SttBackend(model="medium", device="cuda", compute_type="int8")
    )
    threads = [
        threading.Thread(target=stt.transcribe, args=(np.zeros(SAMPLE_RATE, np.float32),))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert peak == 1


async def test_the_stt_pipeline_answers_partials_and_defers_playback(tmp_path: Path) -> None:
    stt = load_whisper(_weights(tmp_path / "medium"), factory=FakeFactory(text="hola"))
    pipeline = SttSpeechPipeline(stt)

    assert pipeline.available is True
    assert await pipeline.transcribe(np.zeros(SAMPLE_RATE, np.float32)) == "hola"
    assert await pipeline.transcribe_partial(np.zeros(SAMPLE_RATE, np.float32)) == "hola"
    # Playback and the chat turn belong to nodes 4.1/4.2: no-ops, not fake behaviour.
    await pipeline.respond("hola", "turn")
    await pipeline.speak("turn")
    await pipeline.stop_speaking()


async def test_an_empty_model_answer_becomes_none_for_the_loop(tmp_path: Path) -> None:
    stt = load_whisper(_weights(tmp_path / "medium"), factory=FakeFactory(text=""))
    pipeline = SttSpeechPipeline(stt)

    # The loop's contract is ``None`` for "nothing was heard", never "".
    assert await pipeline.transcribe(np.zeros(SAMPLE_RATE, np.float32)) is None


# --------------------------------------------------------------------------- real GPU


def _cuda_device_count() -> int:
    try:
        import ctranslate2
    except Exception:  # pragma: no cover - only when the wheel is missing
        return 0
    try:
        return int(ctranslate2.get_cuda_device_count())
    except Exception:  # pragma: no cover - a driver-less container
        return 0


requires_gpu = pytest.mark.skipif(
    _cuda_device_count() < 1, reason="no CUDA device visible to ctranslate2"
)


@pytest.mark.gpu
@requires_gpu
def test_the_real_model_transcribes_the_english_fixture(assets: VoiceAssets) -> None:
    if assets.stt is None:
        pytest.skip(f"whisper weights are not prefetched ({PREFETCH_COMMAND})")

    stt = load_whisper(assets.stt)

    assert stt.backend.device == "cuda"
    assert stt.backend.compute_type == "int8"
    assert stt.backend.degraded is False
    result = stt.transcribe(read_wav(FIXTURES / "speech_en.wav")[0])

    assert "companion" in result.text.lower()
    assert "lives on your computer" in result.text.lower()
    assert result.language == "en"


@pytest.mark.gpu
@requires_gpu
def test_the_real_model_transcribes_the_spanish_fixture_in_spanish(assets: VoiceAssets) -> None:
    if assets.stt is None:
        pytest.skip(f"whisper weights are not prefetched ({PREFETCH_COMMAND})")

    stt = load_whisper(assets.stt)
    result = stt.transcribe(read_wav(FIXTURES / "speech_es.wav")[0])

    assert "prueba de reconocimiento de voz" in result.text.lower()
    assert "español" in result.text.lower()
    assert result.language == "es"


@pytest.mark.gpu
@requires_gpu
def test_the_real_model_transcribes_a_growing_buffer_mid_utterance(assets: VoiceAssets) -> None:
    """The partial path in one line: a truncated buffer still yields usable text."""
    if assets.stt is None:
        pytest.skip(f"whisper weights are not prefetched ({PREFETCH_COMMAND})")

    stt = load_whisper(assets.stt)
    clip = read_wav(FIXTURES / LONG_UTTERANCE)[0]
    growing = clip[: int(SAMPLE_RATE * 2.4)]

    result = stt.transcribe(growing)

    assert "longer test utterance" in result.text.lower()
    assert "red folder" not in result.text.lower(), "the partial must not see the future"


# --------------------------------------------------------------------------- runtime status


class SilentSource:
    """A frame source that produces silence and records its own close (no PortAudio)."""

    def __init__(self) -> None:
        self.closed = False

    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    def read(self, frames: int) -> Float32Array | None:
        return np.zeros(frames, dtype=np.float32)

    def close(self) -> None:
        self.closed = True


class ZeroVad:
    """A VAD stand-in: never voiced, so no turn can start from the fake audio."""

    def probability(self, frame: Float32Array) -> float:
        return 0.0

    def reset(self) -> None:
        return None


async def test_a_missing_model_is_reported_and_the_loop_keeps_running(tmp_path: Path) -> None:
    """The soft path node 3.1 asks for: a status error, not a dead voice pipeline."""
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(
        json.dumps({"voice": {"enabled": True, "pushToTalk": True}}), encoding="utf-8"
    )
    message = f"speech recognition is not installed: run `{PREFETCH_COMMAND}`"
    runtime = VoiceRuntime(
        EventBus(),
        lambda: load_settings(settings_path),
        assets_provider=lambda: VoiceAssets(vad=Path("silero_vad.onnx"), missing=()),
        model_loader=lambda found: LoadedModels(
            assets=found,
            vad=cast(SileroVad, ZeroVad()),
            stt_error=message,
        ),
        source_factory=lambda selector: SilentSource(),
        tick_seconds=0.02,
    )
    try:
        await runtime.reconcile()
        status = runtime.status()
        listening = await runtime.request_listen()
    finally:
        await runtime.stop()

    assert status.mode == "error", "a missing model is reported, never silent"
    assert status.detail is not None and PREFETCH_COMMAND in status.detail
    assert status.stt_ready is False
    assert status.stt_model == "medium"
    assert status.stt_device is None
    assert status.vad_ready is True
    assert status.capture_running is True, "the microphone and the VAD keep working"
    assert status.assets_complete is False
    assert listening == "listening", "triggers still work without recognition"


async def test_a_loaded_model_shows_up_in_the_status_and_the_ready_detail(tmp_path: Path) -> None:
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps({"voice": {"enabled": True}}), encoding="utf-8")
    stt = load_whisper(_weights(tmp_path / "medium"), factory=FakeFactory())
    bus = EventBus()
    runtime = VoiceRuntime(
        bus,
        lambda: load_settings(settings_path),
        assets_provider=lambda: VoiceAssets(
            vad=Path("silero_vad.onnx"),
            missing=(),
            stt=tmp_path / "medium",
            tts=tmp_path / "kokoro",
        ),
        model_loader=lambda found: LoadedModels(
            assets=found, vad=cast(SileroVad, ZeroVad()), stt=stt
        ),
        source_factory=lambda selector: SilentSource(),
        tick_seconds=0.02,
    )
    with bus.subscribe() as queue:
        try:
            await runtime.reconcile()
            status = runtime.status()
        finally:
            await runtime.stop()
        events = _drain(queue)

    assert status.mode == "ready"
    assert status.stt_ready is True
    assert (status.stt_model, status.stt_device, status.stt_compute_type) == (
        "medium",
        "cuda",
        "int8",
    )
    assert status.assets_complete is True
    # The compute type that won is announced, not just stored: it is the first thing to look at
    # when the GPU path degrades on a driver update.
    details = [str(event.payload["detail"]) for event in events if event.name == "backend.status"]
    assert any("whisper medium int8 on cuda" in detail for detail in details)


async def test_a_degraded_backend_says_so_in_the_status_detail(tmp_path: Path) -> None:
    """The CPU clause (SP-8 4.1): the degraded device is readable from ``/voice/status``.

    Without this the only place the fallback appeared was the log and the moment of load: the
    capture's "listening on …" line replaced ``detail`` immediately afterwards, so a person
    looking at the tab could not tell a CPU run from a GPU one.
    """
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(json.dumps({"voice": {"enabled": True}}), encoding="utf-8")
    stt = load_whisper(
        _weights(tmp_path / "medium"),
        factory=FakeFactory(missing_library=frozenset({("cuda", "int8")})),
    )
    runtime = VoiceRuntime(
        EventBus(),
        lambda: load_settings(settings_path),
        assets_provider=lambda: VoiceAssets(
            vad=Path("silero_vad.onnx"),
            missing=(),
            stt=tmp_path / "medium",
        ),
        model_loader=lambda found: LoadedModels(
            assets=found, vad=cast(SileroVad, ZeroVad()), stt=stt
        ),
        source_factory=lambda selector: SilentSource(),
        tick_seconds=0.02,
    )
    try:
        await runtime.reconcile()
        status = runtime.status()
    finally:
        await runtime.stop()

    assert status.mode == "ready"
    assert (status.stt_device, status.stt_compute_type) == ("cpu", "int8")
    assert status.detail is not None
    assert "whisper medium int8 on cpu (CPU fallback: degraded)" in status.detail
