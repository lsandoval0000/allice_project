"""The voice HTTP surface: devices, status, voices, preview, the manual trigger and cancel.

The runtime is injected, so these tests exercise the app wiring (route → Pydantic model → JSON)
without any audio, and without running a supervisor task: ``httpx``'s ASGI transport does not
execute the lifespan.
"""

from __future__ import annotations

from typing import cast

import pytest
from httpx import ASGITransport, AsyncClient

from allice_core.app import create_app
from allice_core.config import VOICE_HOTKEY_DEFAULT, Settings
from allice_core.voice.capture import AudioDevice, DeviceList
from allice_core.voice.latency import (
    LATENCY_METRICS,
    LATENCY_WINDOW,
    LatencyRecorder,
    LatencyStats,
)
from allice_core.voice.runtime import (
    VoiceCatalog,
    VoiceRuntime,
    VoiceStatus,
    VoiceUnavailable,
)
from allice_core.voice.tts import VoiceChoice, VoiceGroup


class Clock:
    """A monotonic clock the test advances by hand."""

    def __init__(self) -> None:
        self.now = 2_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _record_turn(recorder: LatencyRecorder, clock: Clock, turn_id: str, total_ms: float) -> None:
    """One ``ok`` turn on the injected clock whose ``total_ms`` is exactly ``total_ms``."""
    recorder.begin(turn_id, voiced_at=clock.now, decided_at=clock.now)
    for mark in ("stt_done", "final", "llm_first", "tts_synth"):
        clock.advance(0.010)
        recorder.mark(turn_id, mark)
    clock.advance((total_ms - 40.0) / 1_000.0)
    recorder.mark(turn_id, "tts_first")
    recorder.finish(turn_id, status="ok")


class FakeRuntime:
    """Duck-typed stand-in for :class:`VoiceRuntime` (only the seven voice routes matter here)."""

    def __init__(self) -> None:
        self.listen_calls = 0
        self.cancel_calls = 0
        self.fail_listen = False
        self.fail_cancel = False
        self.fail_voices = False
        self.fail_preview = False
        self.previews: list[str | None] = []
        self.latency_recorder = LatencyRecorder()

    def devices(self) -> DeviceList:
        microphone = AudioDevice(
            id="Windows WASAPI::Microphone (USB)",
            name="Microphone (USB)",
            host_api="Windows WASAPI",
            max_input_channels=1,
            max_output_channels=0,
            default_sample_rate=48_000.0,
            is_default=True,
        )
        speakers = AudioDevice(
            id="Windows WASAPI::Speakers (USB)",
            name="Speakers (USB)",
            host_api="Windows WASAPI",
            max_input_channels=0,
            max_output_channels=2,
            default_sample_rate=48_000.0,
            is_default=True,
        )
        return DeviceList(
            inputs=(microphone,),
            outputs=(speakers,),
            default_input=microphone.id,
            default_output=speakers.id,
            available=True,
            detail=None,
        )

    def status(self) -> VoiceStatus:
        return VoiceStatus(
            enabled=True,
            mode="ready",
            state="idle",
            detail=None,
            push_to_talk=True,
            hotkey="Ctrl+Shift+Space",
            trigger_mode="push-to-talk",
            vad_ready=True,
            stt_ready=True,
            stt_model="medium",
            stt_device="cuda",
            stt_compute_type="int8",
            capture_running=True,
            capture_device=None,
            captured_frames=42,
            dropped_frames=0,
            assets_complete=True,
            tts_ready=True,
            tts_model="82m",
            tts_voices=54,
            tts_voice="af_heart",
            tts_detail="kokoro 82m (54 voices, CPUExecutionProvider)",
            tts_playing=False,
        )

    async def request_listen(self) -> str:
        self.listen_calls += 1
        if self.fail_listen:
            raise VoiceUnavailable("voice is not running; enable it in Settings first")
        return "listening"

    async def request_cancel(self) -> str:
        self.cancel_calls += 1
        if self.fail_cancel:
            raise VoiceUnavailable("voice is not running; enable it in Settings first")
        return "idle"

    def voices(self) -> VoiceCatalog:
        if self.fail_voices:
            return VoiceCatalog(
                available=False,
                groups=(),
                default="af_heart",
                english="af_heart",
                spanish="ef_dora",
                detail="speech synthesis is not loaded",
            )
        return VoiceCatalog(
            available=True,
            groups=(
                VoiceGroup(language="en-us", label="English (American)", voices=("af_heart",)),
                VoiceGroup(language="es", label="Spanish", voices=("ef_dora", "em_alex")),
            ),
            default="af_heart",
            english="af_heart",
            spanish="ef_dora",
        )

    async def preview(self, voice: str | None = None) -> VoiceChoice:
        self.previews.append(voice)
        if self.fail_preview:
            raise VoiceUnavailable("speech synthesis is not loaded")
        return VoiceChoice(voice=voice or "ef_dora", language="es", note="fell back")

    def latency(self, limit: int = 20) -> LatencyStats:
        return self.latency_recorder.stats(limit=limit)


def _client(app_voice: FakeRuntime | None) -> AsyncClient:
    app = create_app(
        settings_provider=Settings,
        voice=cast(VoiceRuntime | None, app_voice),
        enable_voice=app_voice is not None,
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


async def test_audio_devices_returns_names_and_defaults() -> None:
    async with _client(FakeRuntime()) as client:
        response = await client.get("/audio/devices")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is True
    assert [device["name"] for device in body["inputs"]] == ["Microphone (USB)"]
    assert [device["name"] for device in body["outputs"]] == ["Speakers (USB)"]
    assert body["inputs"][0] == {
        "id": "Windows WASAPI::Microphone (USB)",
        "name": "Microphone (USB)",
        "hostApi": "Windows WASAPI",
        "maxInputChannels": 1,
        "maxOutputChannels": 0,
        "defaultSampleRate": 48_000.0,
        "isDefault": True,
    }
    assert body["defaultInput"] == "Windows WASAPI::Microphone (USB)"
    assert body["defaultOutput"] == "Windows WASAPI::Speakers (USB)"


async def test_audio_devices_without_voice_says_so_instead_of_failing() -> None:
    async with _client(None) as client:
        response = await client.get("/audio/devices")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is False
    assert body["inputs"] == []
    assert body["detail"] == "voice is disabled in this process"


async def test_voice_status_reports_the_trigger_contract() -> None:
    """Node 2.2.2: ``pushToTalk``, ``hotkey`` and ``triggerMode``, plus node 3.1's STT fields."""
    async with _client(FakeRuntime()) as client:
        response = await client.get("/voice/status")

    body = response.json()
    assert response.status_code == 200
    # The whole key set, so a removed field cannot creep back in unnoticed.
    assert set(body) == {
        "enabled",
        "mode",
        "state",
        "detail",
        "pushToTalk",
        "hotkey",
        "triggerMode",
        "vadReady",
        "sttReady",
        "sttModel",
        "sttDevice",
        "sttComputeType",
        "captureRunning",
        "captureDevice",
        "microphoneHint",
        "sttDefault",
        "sttDownloaded",
        "capturedFrames",
        "droppedFrames",
        "assetsComplete",
        "ttsReady",
        "ttsModel",
        "ttsVoices",
        "ttsVoice",
        "ttsDetail",
        "ttsPlaying",
    }
    assert body["enabled"] is True
    assert body["mode"] == "ready"
    assert body["state"] == "idle"
    assert body["pushToTalk"] is True
    assert body["hotkey"] == "Ctrl+Shift+Space"
    assert body["triggerMode"] == "push-to-talk"
    assert body["vadReady"] is True
    assert body["sttReady"] is True
    assert body["sttModel"] == "medium"
    assert body["sttDevice"] == "cuda"
    assert body["sttComputeType"] == "int8"
    assert body["captureRunning"] is True
    assert body["capturedFrames"] == 42
    assert body["ttsReady"] is True
    assert body["ttsVoice"] == "af_heart"
    assert body["ttsVoices"] == 54
    assert body["ttsPlaying"] is False


async def test_voice_status_without_voice_still_reports_the_contract() -> None:
    async with _client(None) as client:
        response = await client.get("/voice/status")

    body = response.json()
    assert response.status_code == 200
    assert body["enabled"] is False
    assert body["mode"] == "disabled"
    assert body["triggerMode"] == "open-mic"
    assert body["hotkey"] == ""
    assert body["sttReady"] is False
    assert body["sttDevice"] is None
    assert body["detail"] == "voice is disabled in this process"


def test_the_default_hotkey_is_the_documented_one() -> None:
    assert Settings().voice.hotkey == VOICE_HOTKEY_DEFAULT == "Ctrl+Shift+Space"


async def test_push_to_talk_reaches_the_loop() -> None:
    runtime = FakeRuntime()
    async with _client(runtime) as client:
        response = await client.post("/voice/listen")

    assert response.status_code == 200
    assert response.json() == {"state": "listening"}
    assert runtime.listen_calls == 1


async def test_cancel_reaches_the_loop_and_returns_idle() -> None:
    runtime = FakeRuntime()
    async with _client(runtime) as client:
        response = await client.post("/voice/cancel")

    assert response.status_code == 200
    assert response.json() == {"state": "idle"}
    assert runtime.cancel_calls == 1


async def test_push_to_talk_is_a_conflict_when_voice_is_not_running() -> None:
    runtime = FakeRuntime()
    runtime.fail_listen = True
    async with _client(runtime) as client:
        response = await client.post("/voice/listen")

    assert response.status_code == 409
    assert "enable it in Settings" in response.json()["detail"]


async def test_cancel_is_a_conflict_when_voice_is_not_running() -> None:
    runtime = FakeRuntime()
    runtime.fail_cancel = True
    async with _client(runtime) as client:
        response = await client.post("/voice/cancel")

    assert response.status_code == 409
    assert "enable it in Settings" in response.json()["detail"]


@pytest.mark.parametrize("path", ["/voice/listen", "/voice/cancel"])
async def test_both_triggers_answer_409_when_voice_is_disabled(path: str) -> None:
    async with _client(None) as client:
        response = await client.post(path)

    assert response.status_code == 409
    assert response.json()["detail"] == "voice is disabled in this process"


async def test_health_still_answers_with_voice_wired_in() -> None:
    async with _client(FakeRuntime()) as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json()["ok"] is True


async def test_the_voice_catalogue_lists_the_models_own_voices_by_language() -> None:
    """Node 4.1: the picker's options come from ``kokoro.get_voices()``, grouped by language."""
    async with _client(FakeRuntime()) as client:
        response = await client.get("/voice/voices")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is True
    assert body["default"] == "af_heart"
    assert body["english"] == "af_heart"
    assert body["spanish"] == "ef_dora"
    assert [group["label"] for group in body["groups"]] == ["English (American)", "Spanish"]
    assert body["groups"][1]["voices"] == ["ef_dora", "em_alex"]
    assert body["groups"][1]["language"] == "es"


async def test_the_catalogue_explains_itself_when_kokoro_is_missing() -> None:
    runtime = FakeRuntime()
    runtime.fail_voices = True
    async with _client(runtime) as client:
        response = await client.get("/voice/voices")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is False
    assert body["groups"] == []
    assert "not loaded" in body["detail"]


async def test_the_catalogue_is_empty_when_voice_is_disabled() -> None:
    async with _client(None) as client:
        response = await client.get("/voice/voices")

    assert response.status_code == 200
    assert response.json()["detail"] == "voice is disabled in this process"


async def test_preview_speaks_the_requested_voice_and_reports_the_choice() -> None:
    runtime = FakeRuntime()
    async with _client(runtime) as client:
        response = await client.post("/voice/preview", json={"voice": "em_alex"})

    body = response.json()
    assert response.status_code == 200
    assert body == {"voice": "em_alex", "language": "es", "note": "fell back"}
    assert runtime.previews == ["em_alex"]


async def test_preview_defaults_to_the_configured_voice() -> None:
    runtime = FakeRuntime()
    async with _client(runtime) as client:
        response = await client.post("/voice/preview", json={})

    assert response.status_code == 200
    assert runtime.previews == [None]
    assert response.json()["voice"] == "ef_dora"


@pytest.mark.parametrize(
    "payload", [{}, {"voice": "ef_dora"}], ids=["without-a-voice", "with-a-voice"]
)
async def test_preview_is_a_conflict_without_synthesis(payload: dict[str, str]) -> None:
    runtime = FakeRuntime()
    runtime.fail_preview = True
    async with _client(runtime) as client:
        response = await client.post("/voice/preview", json=payload)

    assert response.status_code == 409
    assert "not loaded" in response.json()["detail"]


async def test_preview_rejects_an_over_long_voice_id() -> None:
    """The body is validated before it reaches the model (a 500-character id is not a voice)."""
    async with _client(FakeRuntime()) as client:
        response = await client.post("/voice/preview", json={"voice": "x" * 65})

    assert response.status_code == 422


# --------------------------------------------------------------------------- latency (node 5.2)


async def test_voice_latency_returns_the_rolling_series_as_json() -> None:
    runtime = FakeRuntime()
    clock = Clock()
    recorder = LatencyRecorder(clock=clock)
    runtime.latency_recorder = recorder
    _record_turn(recorder, clock, "t1", 900.0)
    _record_turn(recorder, clock, "t2", 950.0)
    _record_turn(recorder, clock, "t3", 1_000.0)
    recorder.begin("t4", voiced_at=clock.now, decided_at=clock.now)
    recorder.finish("t4", status="failed", detail="no speech recognised")

    async with _client(runtime) as client:
        response = await client.get("/voice/latency")

    body = response.json()

    assert response.status_code == 200
    assert set(body) == {
        "count",
        "recorded",
        "window",
        "updatedAt",
        "status",
        "metrics",
        "turns",
        "detail",
    }
    assert body["count"] == 3, "only ok turns feed the percentiles"
    assert body["recorded"] == 4
    assert body["window"] == LATENCY_WINDOW
    assert body["status"] == {"ok": 3, "failed": 1}
    assert set(body["metrics"]) == set(LATENCY_METRICS)
    assert body["metrics"]["total_ms"]["p50"] == 950.0
    assert body["metrics"]["total_ms"]["p95"] == 1_000.0
    assert body["metrics"]["total_ms"]["count"] == 3
    assert body["metrics"]["total_ms"]["min"] == 900.0
    assert body["metrics"]["total_ms"]["max"] == 1_000.0
    assert body["metrics"]["eou_ms"]["count"] == 3, "percentiles only use the ok turns"
    assert body["turns"][0]["turnId"] == "t4", "newest first"
    assert body["turns"][0]["status"] == "failed"
    assert body["turns"][1]["total_ms"] == 1_000.0
    assert set(body["turns"][1]) == {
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


async def test_voice_latency_caps_the_turn_list_with_limit() -> None:
    runtime = FakeRuntime()
    clock = Clock()
    recorder = LatencyRecorder(clock=clock)
    runtime.latency_recorder = recorder
    for index in range(3):
        _record_turn(recorder, clock, f"t{index}", 800.0 + index)

    async with _client(runtime) as client:
        response = await client.get("/voice/latency", params={"limit": 1})

    body = response.json()
    assert [turn["turnId"] for turn in body["turns"]] == ["t2"]
    assert body["recorded"] == 3
    assert body["metrics"]["total_ms"]["count"] == 3


@pytest.mark.parametrize("limit", [0, -1, LATENCY_WINDOW + 1])
async def test_voice_latency_rejects_a_limit_outside_the_window(limit: int) -> None:
    async with _client(FakeRuntime()) as client:
        response = await client.get("/voice/latency", params={"limit": limit})

    assert response.status_code == 422


async def test_voice_latency_without_any_turn_is_a_well_formed_empty_series() -> None:
    async with _client(FakeRuntime()) as client:
        response = await client.get("/voice/latency")

    body = response.json()
    assert response.status_code == 200
    assert (body["count"], body["recorded"], body["turns"]) == (0, 0, [])
    assert body["updatedAt"] is None
    assert body["status"] == {}
    assert set(body["metrics"]) == set(LATENCY_METRICS)
    assert all(metric["count"] == 0 for metric in body["metrics"].values())
    assert all(metric["p50"] is None for metric in body["metrics"].values())


async def test_voice_latency_says_why_it_is_empty_when_voice_is_disabled() -> None:
    async with _client(None) as client:
        response = await client.get("/voice/latency")

    body = response.json()
    assert response.status_code == 200
    assert body["detail"] == "voice is disabled in this process"
    assert body["recorded"] == 0
