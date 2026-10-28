"""Device enumeration and the capture thread, both driven through the hardware seams.

The point of these tests is that the *same* code path that runs against a microphone also runs
against a WAV file: :class:`MicCapture` only knows :class:`FrameSource`, so a fixture proves the
thread delivers 16 kHz mono float32 frames into the bounded ring buffer without PortAudio.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from allice_core.voice.audio import FRAME_SAMPLES, SAMPLE_RATE, FrameBuffer, read_wav
from allice_core.voice.capture import (
    CAPTURE_STALL_SECONDS,
    DIGITAL_SILENCE_SECONDS,
    AudioUnavailable,
    DeviceNotFound,
    DeviceRecord,
    MicCapture,
    WavFileSource,
    device_id,
    enumerate_devices,
    resolve_input_index,
    split_frames,
)
from allice_core.voice.runtime import microphone_silence_hint

FIXTURES = Path(__file__).parent / "fixtures"


class FakeBackend:
    """A literal device table: no driver, no hardware, stable ids."""

    def __init__(
        self,
        records: Sequence[DeviceRecord],
        *,
        default_input: int | None = None,
        default_output: int | None = None,
    ) -> None:
        self._records = list(records)
        self._default_input = default_input
        self._default_output = default_output

    def list_devices(self) -> Sequence[DeviceRecord]:
        return self._records

    def default_input_index(self) -> int | None:
        return self._default_input

    def default_output_index(self) -> int | None:
        return self._default_output


class UnavailableBackend(FakeBackend):
    def list_devices(self) -> Sequence[DeviceRecord]:
        raise AudioUnavailable("PortAudio is not installed")


def _records() -> list[DeviceRecord]:
    return [
        DeviceRecord(0, "Microphone (USB)", "Windows WASAPI", 1, 0, 48_000.0),
        DeviceRecord(1, "Speakers (USB)", "Windows WASAPI", 0, 2, 48_000.0),
        DeviceRecord(2, "Microphone (Webcam)", "MME", 1, 0, 44_100.0),
    ]


def test_devices_are_listed_with_names_defaults_and_stable_ids() -> None:
    devices = enumerate_devices(FakeBackend(_records(), default_input=2, default_output=1))

    assert devices.available is True
    assert devices.detail is None
    assert [device.name for device in devices.inputs] == ["Microphone (USB)", "Microphone (Webcam)"]
    assert [device.name for device in devices.outputs] == ["Speakers (USB)"]
    assert devices.inputs[0].id == "Windows WASAPI::Microphone (USB)"
    assert devices.default_input == "MME::Microphone (Webcam)"
    assert devices.default_output == "Windows WASAPI::Speakers (USB)"
    assert devices.inputs[0].host_api == "Windows WASAPI"
    assert devices.inputs[0].max_input_channels == 1


def test_a_broken_audio_backend_is_reported_not_raised() -> None:
    devices = enumerate_devices(UnavailableBackend([]))

    assert devices.available is False
    assert devices.inputs == ()
    assert devices.detail is not None and "PortAudio" in devices.detail


def test_resolution_prefers_id_then_name_then_default() -> None:
    backend = FakeBackend(_records(), default_input=0)

    assert resolve_input_index(backend, None) == 0
    assert resolve_input_index(backend, "") == 0
    assert resolve_input_index(backend, device_id(_records()[2])) == 2
    assert resolve_input_index(backend, "webcam") == 2
    assert resolve_input_index(backend, "Windows WASAPI::Microphone (USB)") == 0


def test_an_unknown_selector_is_an_error_not_a_silent_fallback() -> None:
    with pytest.raises(DeviceNotFound, match="not available"):
        resolve_input_index(FakeBackend(_records(), default_input=0), "Old USB Mic")


def test_capture_thread_fills_the_ring_buffer_from_a_wav_fixture() -> None:
    """Node 1.1: the fixture travels the whole capture path — source → thread → buffer."""
    samples, _ = read_wav(FIXTURES / "speech_en.wav")
    source = WavFileSource(FIXTURES / "speech_en.wav")
    buffer = FrameBuffer(capacity_frames=1024)
    capture = MicCapture(source=source, buffer=buffer, device="test::fixture", realtime=False)
    expected = samples.size // FRAME_SAMPLES

    capture.start()
    deadline = time.monotonic() + 5.0
    while capture.frames_captured < expected and time.monotonic() < deadline:
        time.sleep(0.005)
    capture.stop()

    assert capture.error is None
    assert capture.frames_captured == expected
    assert buffer.available_frames == expected
    drained = buffer.take()
    assert drained.dtype == np.float32
    assert drained.size == expected * FRAME_SAMPLES
    assert buffer.dropped_frames == 0
    # Every frame is the documented 32 ms block, and the audio is the fixture, not silence.
    assert np.abs(drained).max() > 0.05


def test_capture_reports_an_error_from_the_source() -> None:
    errors: list[str] = []

    class ExplodingSource:
        sample_rate = SAMPLE_RATE

        def read(self, frames: int) -> np.ndarray | None:
            raise AudioUnavailable("the microphone was unplugged")

        def close(self) -> None:
            return None

    capture = MicCapture(
        source=ExplodingSource(),
        buffer=FrameBuffer(capacity_frames=4),
        realtime=False,
        on_error=errors.append,
    )

    capture.start()
    deadline = time.monotonic() + 5.0
    while capture.error is None and time.monotonic() < deadline:
        time.sleep(0.005)
    capture.stop()

    assert capture.error is not None and "unplugged" in capture.error
    assert errors == [capture.error]


def test_capture_rejects_a_source_with_the_wrong_rate() -> None:
    class WrongRate:
        sample_rate = 44_100

        def read(self, frames: int) -> np.ndarray | None:
            return None

        def close(self) -> None:
            return None

    with pytest.raises(ValueError, match="16000 Hz"):
        MicCapture(source=WrongRate(), buffer=FrameBuffer())


def test_split_frames_restores_frame_boundaries() -> None:
    block = np.arange(FRAME_SAMPLES * 3, dtype=np.float32)

    frames = split_frames(block)

    assert len(frames) == 3
    assert frames[2][0] == 2 * FRAME_SAMPLES


class _ScriptedSource:
    """Plays ``frames`` once, then ends the stream."""

    sample_rate = SAMPLE_RATE

    def __init__(self, frames: list[np.ndarray]) -> None:
        self._frames = list(frames)

    def read(self, frames: int) -> np.ndarray | None:
        return self._frames.pop(0) if self._frames else None

    def close(self) -> None:
        return None


def _capture_all(frames: list[np.ndarray]) -> MicCapture:
    capture = MicCapture(
        source=_ScriptedSource(frames),
        buffer=FrameBuffer(capacity_frames=len(frames) + 1),
        realtime=False,
    )
    capture.start()
    deadline = time.monotonic() + 5.0
    while capture.running and time.monotonic() < deadline:
        time.sleep(0.005)
    return capture


def _frames_for(seconds: float) -> int:
    return int(seconds * SAMPLE_RATE / FRAME_SAMPLES) + 1


def test_two_seconds_of_exact_zeros_count_as_a_blocked_microphone() -> None:
    zeros = [np.zeros(FRAME_SAMPLES, dtype=np.float32)] * _frames_for(DIGITAL_SILENCE_SECONDS)
    assert _capture_all(zeros).digital_silence is True


def test_a_real_noise_floor_is_never_digital_silence() -> None:
    rng = np.random.default_rng(7)
    quiet = [
        (rng.standard_normal(FRAME_SAMPLES) * 1e-4).astype(np.float32)
        for _ in range(_frames_for(DIGITAL_SILENCE_SECONDS) * 2)
    ]
    assert _capture_all(quiet).digital_silence is False


def test_one_audible_frame_resets_the_silence_run() -> None:
    zero = np.zeros(FRAME_SAMPLES, dtype=np.float32)
    run = _frames_for(DIGITAL_SILENCE_SECONDS) - 3
    blip = np.full(FRAME_SAMPLES, 0.01, dtype=np.float32)
    assert _capture_all([zero] * run + [blip] + [zero] * run).digital_silence is False


def test_the_silence_hint_names_the_macos_privacy_pane_only_on_macos() -> None:
    assert "Privacy & Security → Microphone" in microphone_silence_hint("darwin")
    assert "macOS" not in microphone_silence_hint("win32")


class _BlockedSource:
    """A stream whose blocking read never returns: what a withheld macOS microphone does."""

    sample_rate = SAMPLE_RATE

    def __init__(self) -> None:
        self.release = threading.Event()

    def read(self, frames: int) -> np.ndarray | None:
        self.release.wait(5.0)
        return None

    def close(self) -> None:
        self.release.set()


def test_a_capture_that_receives_no_frames_counts_as_stalled() -> None:
    now = [100.0]
    source = _BlockedSource()
    capture = MicCapture(source=source, buffer=FrameBuffer(capacity_frames=4), clock=lambda: now[0])
    capture.start()
    try:
        before = capture.stalled
        now[0] += CAPTURE_STALL_SECONDS
        after = capture.stalled
        assert (before, after) == (False, True)
        assert capture.frames_captured == 0
    finally:
        capture.stop()
    assert capture.stalled is False


def test_a_flowing_capture_is_never_stalled() -> None:
    frames = [np.full(FRAME_SAMPLES, 0.01, dtype=np.float32)] * 5
    capture = _capture_all(frames)
    assert capture.frames_captured == 5
    assert capture.stalled is False


def test_the_stall_hint_says_no_audio_arrives() -> None:
    hint = microphone_silence_hint("darwin", stalled=True)
    assert hint.startswith("voice: no audio arrives from the microphone")
    assert "Privacy & Security → Microphone" in hint
