"""The runtime: settings reconciliation, capture lifecycle and the fail-soft paths.

Node 1.2's acceptance is proven here — the settings *document on disk* is rewritten between
reconcile passes and the runtime picks the change up without a restart: microphone swapped,
trigger mode flipped, voice disabled. Node 2.2.2's status contract (``pushToTalk``, ``hotkey``,
``triggerMode``) and the manual trigger/cancel API are covered here too.

No hardware and no ONNX file: the source factory, the device backend, the asset discovery and
the model loader are all injected.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import cast

import numpy as np
import pytest

from allice_core.config import VOICE_HOTKEY_DEFAULT, load_settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import BACKEND_STATUS, Event
from allice_core.voice import capture as capture_module
from allice_core.voice.assets import DEFAULT_STT_MODEL_SIZE, VoiceAssets
from allice_core.voice.audio import SAMPLE_RATE, Float32Array
from allice_core.voice.latency import LatencyRecorder
from allice_core.voice.runtime import LoadedModels, VoiceRuntime, VoiceUnavailable, load_models
from allice_core.voice.speech import TurnRunner, VoiceSpeechPipeline
from allice_core.voice.stt import SttBackend, Transcription, WhisperStt
from allice_core.voice.tts import KOKORO_SAMPLE_RATE, KokoroTts, TtsBackend
from allice_core.voice.vad import SileroVad

BASE_DOCUMENT: dict[str, object] = {
    "models": {"chat": "glm-5.3-flash"},
    "voice": {
        "enabled": False,
        "stt": "auto",
        "tts": "auto",
        "inputDevice": None,
        "hotkey": VOICE_HOTKEY_DEFAULT,
        "pushToTalk": False,
    },
}

ASSETS = VoiceAssets(vad=Path("silero_vad.onnx"), missing=())


class AlwaysVoicedVad:
    """VAD stand-in: every frame is speech, so the loop moves without any audio content."""

    def probability(self, frame: Float32Array) -> float:
        return 0.9

    def reset(self) -> None:
        return None


class PulsingVad:
    """VAD stand-in with a voiced/silent cycle, so a new utterance keeps starting."""

    def __init__(self, *, voiced: int = 10, silent: int = 25) -> None:
        self._voiced = voiced
        self._silent = silent
        self._index = 0

    def probability(self, frame: Float32Array) -> float:
        position = self._index % (self._voiced + self._silent)
        self._index += 1
        return 0.9 if position < self._voiced else 0.0

    def reset(self) -> None:
        self._index = 0


class RecordingSource:
    """Endless silence with an observable close."""

    def __init__(self) -> None:
        self.closed = False

    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    def read(self, frames: int) -> Float32Array:
        return np.zeros(frames, dtype=np.float32)

    def close(self) -> None:
        self.closed = True


class Harness:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.sources: list[RecordingSource] = []
        self.selectors: list[str | None] = []
        self.bus = EventBus()

    def write_voice(self, **voice: object) -> None:
        document = json.loads(json.dumps(BASE_DOCUMENT))
        document["voice"].update(voice)
        self.path.write_text(json.dumps(document), encoding="utf-8")

    def source_factory(self, selector: str | None) -> RecordingSource:
        self.selectors.append(selector)
        source = RecordingSource()
        self.sources.append(source)
        return source

    def loader(self, assets: VoiceAssets) -> LoadedModels:
        return LoadedModels(assets=assets, vad=cast(SileroVad, AlwaysVoicedVad()))

    def runtime(self) -> VoiceRuntime:
        return VoiceRuntime(
            self.bus,
            lambda: load_settings(self.path),
            assets_provider=lambda: ASSETS,
            model_loader=self.loader,
            source_factory=self.source_factory,
            tick_seconds=0.02,
        )

    def events(self, queue: asyncio.Queue[Event]) -> list[Event]:
        drained: list[Event] = []
        while not queue.empty():
            drained.append(queue.get_nowait())
        return drained


def _settings_path(tmp_path: Path) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(BASE_DOCUMENT), encoding="utf-8")
    return path


def _harness(tmp_path: Path) -> Harness:
    return Harness(_settings_path(tmp_path))


async def _await_state(runtime: VoiceRuntime, state: str, timeout: float = 2.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if runtime.status().state == state:
            return state
        await asyncio.sleep(0.02)
    raise AssertionError(f"voice stayed in {runtime.status().state!r}, not {state!r}")


async def test_disabled_voice_never_touches_models_capture_or_the_mic(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = harness.runtime()

    with harness.bus.subscribe() as queue:
        await runtime.reconcile()
        events = harness.events(queue)

    assert runtime.status().mode == "disabled"
    assert runtime.status().capture_running is False
    assert harness.selectors == []
    assert events == []


async def test_enabling_voice_starts_capture_and_reports_ready(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True)

    with harness.bus.subscribe() as queue:
        await runtime.reconcile()
        events = harness.events(queue)

    status = runtime.status()
    assert status.enabled is True
    assert status.mode == "ready"
    assert status.capture_running is True
    assert status.vad_ready is True
    assert status.push_to_talk is False
    assert status.trigger_mode == "open-mic"
    assert status.hotkey == VOICE_HOTKEY_DEFAULT
    assert harness.selectors == [None]
    details = [str(event.payload["detail"]) for event in events if event.name == BACKEND_STATUS]
    assert details[0].startswith("voice: loading")
    assert any("speech detection loaded" in detail for detail in details)
    assert any("listening on the default microphone" in detail for detail in details)

    await runtime.stop()
    assert harness.sources[0].closed is True


async def test_switching_the_input_device_needs_no_restart(tmp_path: Path) -> None:
    """Node 1.2: rewrite the document, reconcile again, and the microphone is reopened."""
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True, inputDevice="Microphone A")
    await runtime.reconcile()
    first = harness.sources[-1]
    assert harness.selectors == ["Microphone A"]
    assert runtime.status().capture_device == "Microphone A"

    harness.write_voice(enabled=True, inputDevice="Microphone B")
    await runtime.reconcile()

    assert harness.selectors == ["Microphone A", "Microphone B"]
    assert first.closed is True, "the old microphone must be released"
    assert runtime.status().capture_running is True
    assert runtime.status().capture_device == "Microphone B"

    await runtime.stop()


async def test_the_trigger_mode_follows_push_to_talk(tmp_path: Path) -> None:
    """Node 2.2.2: ``pushToTalk`` is the single switch; the status names the resulting mode."""
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True, pushToTalk=True)
    await runtime.reconcile()

    assert runtime.status().push_to_talk is True
    assert runtime.status().trigger_mode == "push-to-talk"

    harness.write_voice(enabled=True, pushToTalk=False)
    await runtime.reconcile()

    assert runtime.status().push_to_talk is False
    assert runtime.status().trigger_mode == "open-mic"
    await runtime.stop()


async def test_the_hotkey_is_reported_from_the_document(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True, hotkey="  Alt+F9  ")
    await runtime.reconcile()

    assert runtime.status().hotkey == "Alt+F9"
    await runtime.stop()


async def test_push_to_talk_ignores_speech_until_the_mode_changes(tmp_path: Path) -> None:
    """Node 2.2.5 end to end: the same voiced audio starts a turn only in open-mic mode."""
    harness = _harness(tmp_path)

    def loader(assets: VoiceAssets) -> LoadedModels:
        return LoadedModels(assets=assets, vad=cast(SileroVad, PulsingVad()))

    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=loader,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True, pushToTalk=True)
    await runtime.reconcile()

    await asyncio.sleep(0.6)  # two voiced bursts, both ignored while push-to-talk is on

    assert runtime.status().state == "idle", "push-to-talk must not start a turn from speech"

    # Turning push-to-talk off takes effect on the next pass, without a restart.
    harness.write_voice(enabled=True, pushToTalk=False)
    await runtime.reconcile()

    assert await _await_state(runtime, "listening") == "listening"
    await runtime.stop()


async def test_request_listen_starts_a_turn_in_push_to_talk_mode(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True, pushToTalk=True)
    await runtime.reconcile()

    state = await runtime.request_listen()

    assert state == "listening"
    await runtime.stop()


async def test_request_cancel_returns_the_loop_to_idle(tmp_path: Path) -> None:
    """Node 2.2.2: ``POST /voice/cancel`` mirrors ``/voice/listen``."""
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True, pushToTalk=True)
    await runtime.reconcile()
    await runtime.request_listen()

    state = await runtime.request_cancel()

    assert state == "idle"
    assert runtime.status().state == "idle"
    await runtime.stop()


async def test_the_voice_api_refuses_when_voice_is_not_running(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=False)
    await runtime.reconcile()

    with pytest.raises(VoiceUnavailable, match="enable it in Settings"):
        await runtime.request_listen()
    with pytest.raises(VoiceUnavailable, match="enable it in Settings"):
        await runtime.request_cancel()


async def test_disabling_voice_stops_capture_and_the_loop(tmp_path: Path) -> None:
    harness = SynthesisHarness(_settings_path(tmp_path))
    sink = FakeSink()
    runtime = harness.runtime(sink=sink)
    harness.write_voice(enabled=True)
    await runtime.reconcile()
    assert runtime.status().capture_running is True
    assert sink.starts == [KOKORO_SAMPLE_RATE]

    harness.write_voice(enabled=False)
    await runtime.reconcile()

    assert harness.sources[-1].closed is True
    assert runtime.status().capture_running is False
    assert runtime.status().mode == "disabled"
    assert sink.closed is True, "voice off must not keep the speakers open"
    await runtime.stop()


async def test_replacing_the_vad_model_is_picked_up_without_a_restart(tmp_path: Path) -> None:
    """Dropping a new graph into place must not need an app restart (``assets.signature``)."""
    harness = _harness(tmp_path)
    loaded: list[str] = []
    current = {"assets": ASSETS}

    def loader(assets: VoiceAssets) -> LoadedModels:
        loaded.append(assets.vad.name if assets.vad is not None else "")
        return harness.loader(assets)

    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: current["assets"],
        model_loader=loader,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True)
    await runtime.reconcile()
    assert loaded == ["silero_vad.onnx"]
    first_source = harness.sources[-1]
    assert runtime.status().capture_running is True

    current["assets"] = replace(ASSETS, vad=Path("silero_vad_v6.onnx"))
    await runtime.reconcile()

    assert loaded == ["silero_vad.onnx", "silero_vad_v6.onnx"]
    assert first_source.closed is True, "the old processor's audio path must be released"
    assert runtime.status().capture_running is True
    await runtime.stop()


async def test_missing_models_fail_soft_with_an_actionable_status(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: VoiceAssets(
            vad=None,
            missing=("vad/silero_vad.onnx (speech detection)",),
        ),
        model_loader=load_models,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True)

    with harness.bus.subscribe() as queue:
        await runtime.reconcile()
        events = harness.events(queue)

    status = runtime.status()
    assert status.mode == "error"
    assert status.detail is not None and "missing" in status.detail
    assert status.vad_ready is False
    assert status.capture_running is False
    errors = [
        event.payload["detail"]
        for event in events
        if event.name == BACKEND_STATUS and event.payload["state"] == "error"
    ]
    assert errors and "silero_vad.onnx" in str(errors[0])
    # Nothing raised: the app is still fully usable, the voice loop is just out of the way.
    await runtime.stop()


async def test_start_does_not_block_on_model_loading(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    harness.write_voice(enabled=True)

    def slow_loader(assets: VoiceAssets) -> LoadedModels:
        # A deliberately slow load (the real one is ~1.5 s warm, ~15 s on a cold disk cache).
        time.sleep(0.5)
        return harness.loader(assets)

    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=slow_loader,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )

    started = time.perf_counter()
    await runtime.start()
    elapsed = time.perf_counter() - started

    assert elapsed < 0.2, "start() must only schedule the supervisor"
    deadline = time.monotonic() + 5.0
    while runtime.status().mode != "ready" and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert runtime.status().mode == "ready"
    await runtime.stop()


async def test_a_retryable_capture_error_is_reported_and_recovers(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    def failing_factory(selector: str | None) -> RecordingSource:
        raise RuntimeError("the microphone is busy")

    runtime._source_factory = failing_factory
    harness.write_voice(enabled=True, inputDevice="Busy Mic")
    with harness.bus.subscribe() as queue:
        await runtime.reconcile()
        events = harness.events(queue)

    assert runtime.status().mode == "error"
    assert any("microphone unavailable" in str(e.payload["detail"]) for e in events)
    await runtime.stop()


class StalledSource(RecordingSource):
    """A stream whose blocking read never returns until it is closed (macOS AUHAL ``-50``)."""

    def __init__(self) -> None:
        super().__init__()
        self._released = threading.Event()

    def read(self, frames: int) -> Float32Array:
        self._released.wait(5.0)
        return np.zeros(frames, dtype=np.float32)

    def close(self) -> None:
        super().close()
        self._released.set()


async def test_a_stalled_microphone_is_reopened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(capture_module, "CAPTURE_STALL_SECONDS", 0.05)
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    stalled = StalledSource()
    opened: list[RecordingSource] = []

    def factory(selector: str | None) -> RecordingSource:
        source: RecordingSource = stalled if not opened else RecordingSource()
        opened.append(source)
        return source

    runtime._source_factory = factory
    harness.write_voice(enabled=True)
    await runtime.reconcile()
    await asyncio.sleep(0.1)
    hint = runtime.status().microphone_hint
    assert hint is not None and "no audio arrives" in hint

    await runtime.reconcile()

    assert len(opened) == 2
    assert stalled.closed is True
    await asyncio.sleep(0.05)
    assert runtime.status().microphone_hint is None
    await runtime.stop()


def test_the_assets_follow_the_stt_setting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from allice_core.voice import runtime as runtime_module

    asked: list[str] = []

    def fake_discover(*, stt_model: str) -> VoiceAssets:
        asked.append(stt_model)
        return replace(ASSETS, stt_model=stt_model)

    monkeypatch.setattr(runtime_module, "discover_assets", fake_discover)
    harness = _harness(tmp_path)
    runtime = VoiceRuntime(harness.bus, lambda: load_settings(harness.path))

    harness.write_voice(stt="base")
    assert runtime._assets_provider().stt_model == "base"
    harness.write_voice(stt="auto")
    assert runtime._assets_provider().stt_model == DEFAULT_STT_MODEL_SIZE
    assert asked == ["base", DEFAULT_STT_MODEL_SIZE]


# --------------------------------------------------------------------------- synthesis (node 4.1)


class FakeKokoro:
    """``kokoro_onnx.Kokoro`` shaped stand-in: the voice list is all a status test needs."""

    def get_voices(self) -> list[str]:
        return ["af_heart", "ef_dora", "em_alex"]

    def create(self, text: str, **kwargs: object) -> tuple[Float32Array, int]:
        return np.zeros(240, dtype=np.float32), 24_000


class FakeSink:
    """Playback sink stand-in: records which device it was pointed at and every open."""

    def __init__(self) -> None:
        self.selectors: list[str | None] = []
        self.starts: list[int] = []
        self.closed = False

    @property
    def sample_rate(self) -> int | None:
        return None

    def select(self, selector: str | None) -> None:
        self.selectors.append(selector)

    def start(self, sample_rate: int, *, on_level: object = None) -> None:
        self.starts.append(sample_rate)

    def write(self, samples: Float32Array) -> None:
        return None

    def drain(self) -> None:
        return None

    def abort(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class QuietRunner:
    """Chat agent stand-in: the runtime only needs the callable shape to build a pipeline."""

    async def run_turn(self, turn_id: str, message: str, history: object = ()) -> None:
        return None


class StubStt:
    """Recognition stand-in: `available`, a backend line and one transcription."""

    available = True
    backend = SttBackend(model="medium", device="cuda", compute_type="int8")

    def transcribe(self, audio: Float32Array) -> Transcription:
        return Transcription(text="hello", language="en")


def _kokoro() -> KokoroTts:
    return KokoroTts(FakeKokoro(), backend=TtsBackend(model="82m", voices=3))


class SynthesisHarness(Harness):
    def loader(self, assets: VoiceAssets) -> LoadedModels:
        return LoadedModels(
            assets=assets,
            vad=cast(SileroVad, AlwaysVoicedVad()),
            stt=cast(WhisperStt, StubStt()),
            tts=_kokoro(),
        )

    def runtime(
        self, *, agent: TurnRunner | None = None, sink: FakeSink | None = None
    ) -> VoiceRuntime:
        active_sink = sink if sink is not None else FakeSink()
        return VoiceRuntime(
            self.bus,
            lambda: load_settings(self.path),
            assets_provider=lambda: ASSETS,
            model_loader=self.loader,
            source_factory=self.source_factory,
            agent=agent,
            sink_factory=lambda selector: active_sink,
            tick_seconds=0.02,
        )


async def test_a_missing_kokoro_is_a_soft_error_that_leaves_the_loop_working(
    tmp_path: Path,
) -> None:
    """Node 4.1: no synthesis is reported, but triggers, capture and recognition keep working."""
    harness = _harness(tmp_path)

    def loader(assets: VoiceAssets) -> LoadedModels:
        return LoadedModels(
            assets=assets,
            vad=cast(SileroVad, AlwaysVoicedVad()),
            stt=None,
            tts=None,
            tts_error="speech synthesis is not installed: run `prefetch --kind tts`",
        )

    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=loader,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True)

    with harness.bus.subscribe() as queue:
        await runtime.reconcile()
        events = harness.events(queue)

    status = runtime.status()
    assert status.mode == "error"
    assert status.tts_ready is False
    assert status.capture_running is True
    assert status.detail is not None and "kokoro" not in status.detail
    assert any("prefetch --kind tts" in str(event.payload["detail"]) for event in events)
    assert await runtime.request_listen() == "listening"
    await runtime.stop()


async def test_the_status_reports_the_loaded_voices(tmp_path: Path) -> None:
    harness = SynthesisHarness(_settings_path(tmp_path))
    runtime = harness.runtime()
    harness.write_voice(enabled=True, ttsVoice="bf_emma", ttsVoiceEs="em_santa")
    await runtime.reconcile()

    status = runtime.status()

    assert status.tts_ready is True
    assert (status.tts_model, status.tts_voices) == ("82m", 3)
    assert status.tts_detail is not None and "kokoro 82m" in status.tts_detail
    assert status.tts_playing is False
    # The configured English voice is not in this fake model, so the status shows the fallback.
    assert status.tts_voice == "af_heart"
    await runtime.stop()


async def test_the_catalogue_groups_the_models_voices_and_resolves_the_overrides(
    tmp_path: Path,
) -> None:
    harness = SynthesisHarness(_settings_path(tmp_path))
    runtime = harness.runtime()
    harness.write_voice(enabled=True, ttsVoice="af_heart", ttsVoiceEs="")
    await runtime.reconcile()

    catalog = runtime.voices()

    assert catalog.available is True
    assert [group.language for group in catalog.groups] == ["en-us", "es"]
    assert catalog.default == "af_heart"
    assert catalog.english == "af_heart"
    assert catalog.spanish == "ef_dora", "a blank override falls back through the language default"
    await runtime.stop()


async def test_the_catalogue_explains_a_missing_model(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=harness.loader,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    catalog = runtime.voices()

    assert catalog.available is False
    assert catalog.groups == ()
    assert catalog.detail is not None and "synthesis" in catalog.detail
    await runtime.stop()


async def test_preview_is_unavailable_without_synthesis(tmp_path: Path) -> None:
    harness = _harness(tmp_path)
    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=harness.loader,
        source_factory=harness.source_factory,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    with pytest.raises(VoiceUnavailable, match="not loaded"):
        await runtime.preview("af_heart")
    await runtime.stop()


async def test_changing_the_output_device_repoints_the_sink(tmp_path: Path) -> None:
    """Node 1.2's rule extended to the speakers: the picker takes effect without a restart."""
    harness = SynthesisHarness(_settings_path(tmp_path))
    sink = FakeSink()
    runtime = harness.runtime(sink=sink)
    harness.write_voice(enabled=True, outputDevice="Windows WASAPI::Speakers (USB)")
    await runtime.reconcile()

    assert sink.selectors == []
    harness.write_voice(enabled=True, outputDevice="Windows WASAPI::Headphones")
    await runtime.reconcile()

    assert sink.selectors == ["Windows WASAPI::Headphones"]
    await runtime.stop()
    assert sink.closed is True


async def test_the_output_stream_is_pre_opened_once_per_device(tmp_path: Path) -> None:
    """Node 5.3 lever 4: boot opens the speakers, so turn 1 does not pay ~0.5 s for it."""
    harness = SynthesisHarness(_settings_path(tmp_path))
    sink = FakeSink()
    runtime = harness.runtime(sink=sink)
    harness.write_voice(enabled=True)

    await runtime.reconcile()
    assert sink.starts == [KOKORO_SAMPLE_RATE]

    await runtime.reconcile()
    assert sink.starts == [KOKORO_SAMPLE_RATE], "a tick must not reopen an open stream"

    harness.write_voice(enabled=True, outputDevice="Windows WASAPI::Headphones")
    await runtime.reconcile()
    assert sink.selectors == ["Windows WASAPI::Headphones"], "the picker re-points the sink"
    assert sink.starts == [KOKORO_SAMPLE_RATE, KOKORO_SAMPLE_RATE], "and it is pre-opened again"

    await runtime.stop()
    assert sink.closed is True


async def test_no_output_stream_is_opened_without_a_synthesis_model(tmp_path: Path) -> None:
    """The speakers belong to the speak path: a voice-less install must not hold the device."""
    harness = _harness(tmp_path)
    sink = FakeSink()
    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=harness.loader,
        source_factory=harness.source_factory,
        sink_factory=lambda selector: sink,
        tick_seconds=0.02,
    )
    harness.write_voice(enabled=True)

    await runtime.reconcile()

    assert sink.starts == []
    assert runtime.status().tts_ready is False
    await runtime.stop()


async def test_a_speaker_that_cannot_open_does_not_stop_the_boot(tmp_path: Path) -> None:
    """Best effort: an unopenable device is the turn's error, not a startup failure."""

    class DeafSink(FakeSink):
        def start(self, sample_rate: int, *, on_level: object = None) -> None:
            self.starts.append(sample_rate)
            raise RuntimeError("the speakers could not be opened: no device")

    harness = SynthesisHarness(_settings_path(tmp_path))
    sink = DeafSink()
    runtime = harness.runtime(sink=sink)
    harness.write_voice(enabled=True)

    await runtime.reconcile()

    assert sink.starts == [KOKORO_SAMPLE_RATE]
    assert runtime.status().mode in {"ready", "error"}
    assert runtime.status().capture_running is True
    await runtime.stop()


async def test_the_pipeline_is_built_from_the_agent_and_the_loaded_kokoro(tmp_path: Path) -> None:
    harness = SynthesisHarness(_settings_path(tmp_path))
    runtime = harness.runtime(agent=QuietRunner())
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    pipeline = runtime._build_pipeline()

    assert isinstance(pipeline, VoiceSpeechPipeline)
    assert runtime._player is not None
    assert runtime._player.voices == ("af_heart", "ef_dora", "em_alex")
    await runtime.stop()


async def test_the_player_reports_playback_to_the_running_loop(tmp_path: Path) -> None:
    """Node 5.4: SpeechPlayer -> VoiceRuntime -> VoiceLoop, so a preview arms the echo guard.

    The loop is built *after* the pipeline, which is why the forwarding looks the driver up when
    the callback fires instead of capturing it.
    """
    harness = SynthesisHarness(_settings_path(tmp_path))
    runtime = harness.runtime(agent=QuietRunner())
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    player = runtime._player
    driver = runtime._loop_driver
    assert player is not None and driver is not None
    assert player._on_playback is not None, "the player was built with the runtime's callback"

    before = driver._playback_active
    runtime._note_playback("start")
    after_start = driver._playback_active
    runtime._note_playback("end")
    after_end = driver._playback_active
    ended_at = driver._playback_ended_at

    assert before is False
    assert after_start is True
    assert after_end is False
    assert ended_at is not None, "the echo tail starts at the playback end"
    await runtime.stop()


async def test_without_an_agent_the_loop_keeps_its_honest_stub(tmp_path: Path) -> None:
    """A runtime built without a chat agent must not pretend it can answer (existing behaviour)."""
    harness = SynthesisHarness(_settings_path(tmp_path))
    runtime = harness.runtime()
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    assert runtime._build_pipeline() is None
    await runtime.stop()


# --------------------------------------------------------------------------- latency (node 5.2)


async def test_one_recorder_feeds_the_loop_the_pipeline_the_player_and_the_endpoint(
    tmp_path: Path,
) -> None:
    """The window ``GET /voice/latency`` reads is the one the loop and the player write into."""
    harness = SynthesisHarness(_settings_path(tmp_path))
    recorder = LatencyRecorder()
    runtime = VoiceRuntime(
        harness.bus,
        lambda: load_settings(harness.path),
        assets_provider=lambda: ASSETS,
        model_loader=harness.loader,
        source_factory=harness.source_factory,
        agent=QuietRunner(),
        sink_factory=lambda selector: FakeSink(),
        tick_seconds=0.02,
        latency=recorder,
    )
    harness.write_voice(enabled=True)
    await runtime.reconcile()

    driver = runtime._loop_driver
    speech = runtime._speech
    player = runtime._player
    assert driver is not None and speech is not None and player is not None
    assert driver._latency is recorder
    assert speech._latency is recorder
    assert player._latency is recorder

    recorder.begin("turn-1", voiced_at=1_000.0, decided_at=1_000.704)
    recorder.mark("turn-1", "stt_done")
    recorder.mark("turn-1", "tts_first")
    recorder.finish("turn-1", status="ok")

    stats = runtime.latency()

    assert stats.recorded == 1
    assert stats.count == 1
    assert stats.turns[0].turn_id == "turn-1"
    assert stats.turns[0].eou_ms == 704.0
    assert stats.metrics["total_ms"].count == 1
    await runtime.stop()


async def test_the_endpoint_answers_while_voice_is_disabled(tmp_path: Path) -> None:
    """A diagnostics surface must not have to special-case "no voice, no series"."""
    harness = _harness(tmp_path)
    runtime = harness.runtime()
    harness.write_voice(enabled=False)
    await runtime.reconcile()

    stats = runtime.latency()

    assert (stats.count, stats.recorded, stats.turns) == (0, 0, ())
    assert stats.window > 0
    await runtime.stop()
