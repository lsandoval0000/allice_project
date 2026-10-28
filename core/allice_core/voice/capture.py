"""Microphone capture, device enumeration, and the two seams that keep hardware out of tests.

Hardware access is confined to :class:`SoundDeviceSource` (an input stream) and
:class:`SoundDeviceBackend` (device enumeration). Everything else — the capture thread, the ring
buffer, pacing, error surfacing — talks to the :class:`FrameSource` / :class:`DeviceBackend`
protocols, so the whole path can be driven by a WAV file in pytest without PortAudio ever being
touched.

Device identity is the string ``"<host api>::<device name>"`` rather than PortAudio's integer
index, because the index is not stable across reboots or driver updates and it is what gets
persisted in ``settings.json`` (``voice.inputDevice``). Resolution happens at open time:
exact id first, then a case-insensitive name match, then the system default.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

import numpy as np
from numpy.typing import NDArray

from allice_core.voice.audio import (
    FRAME_SAMPLES,
    SAMPLE_RATE,
    Float32Array,
    FrameBuffer,
    as_mono_float32,
    read_wav,
)

__all__ = [
    "AudioDevice",
    "AudioUnavailable",
    "DeviceBackend",
    "DeviceList",
    "DeviceNotFound",
    "FrameSource",
    "MicCapture",
    "SoundDeviceBackend",
    "SoundDeviceSource",
    "SourceFactory",
    "WavFileSource",
    "default_source_factory",
    "device_id",
    "enumerate_devices",
    "import_sounddevice",
    "resolve_input_index",
    "resolve_output_index",
]

#: How long :meth:`MicCapture.stop` waits for the audio thread before giving up on it.
STOP_TIMEOUT_SECONDS: Final = 2.0

#: How long a running capture may deliver nothing but exact zeros before it counts as blocked.
#: A real microphone always carries some noise floor; *digital* silence is what macOS hands an
#: app that was denied microphone access (TCC), and what a muted/disabled device gives elsewhere.
DIGITAL_SILENCE_SECONDS: Final = 2.0

#: How long a running capture may go without a single frame before it counts as stalled. On
#: macOS a process whose microphone permission is pending or withheld can get *no* callbacks at
#: all — the blocking read never returns — which looks like a healthy "listening" otherwise.
CAPTURE_STALL_SECONDS: Final = 3.0

#: Idle sleep for the capture thread while it has nothing to do.
IDLE_SLEEP_SECONDS: Final = 0.005


class AudioUnavailable(RuntimeError):
    """No audio backend: the library, the PortAudio DLL or the device is missing."""


class DeviceNotFound(RuntimeError):
    """The configured device selector does not match any device any more."""


@dataclass(frozen=True, slots=True)
class DeviceRecord:
    """One PortAudio device, normalised away from the sounddevice dict."""

    index: int
    name: str
    host_api: str
    max_input_channels: int
    max_output_channels: int
    default_sample_rate: float


@dataclass(frozen=True, slots=True)
class AudioDevice:
    """A device as the frontend sees it (``GET /audio/devices``)."""

    id: str
    name: str
    host_api: str
    max_input_channels: int
    max_output_channels: int
    default_sample_rate: float
    is_default: bool


@dataclass(frozen=True, slots=True)
class DeviceList:
    """The enumerable audio devices, or an explanation of why there are none."""

    inputs: tuple[AudioDevice, ...]
    outputs: tuple[AudioDevice, ...]
    default_input: str | None
    default_output: str | None
    available: bool
    detail: str | None


def device_id(record: DeviceRecord) -> str:
    """Stable, human-readable selector persisted in ``voice.inputDevice``."""
    return f"{record.host_api}::{record.name}"


class DeviceBackend(Protocol):
    """Enumeration seam; tests implement this with a literal list of devices."""

    def list_devices(self) -> Sequence[DeviceRecord]:
        """Every device the backend reports, in PortAudio order."""
        ...

    def default_input_index(self) -> int | None:
        """Index of the system default input, when there is one."""
        ...

    def default_output_index(self) -> int | None:
        """Index of the system default output, when there is one."""
        ...


class SoundDeviceBackend(DeviceBackend):
    """Enumeration through ``sounddevice`` (PortAudio WASAPI/MME/DirectSound on Windows)."""

    def __init__(self) -> None:
        self._sd = import_sounddevice()

    def list_devices(self) -> Sequence[DeviceRecord]:
        sounddevice = self._sd
        try:
            raw = sounddevice.query_devices()
            host_apis = sounddevice.query_hostapis()
        except Exception as exc:  # PortAudio raises OSError/PortAudioError here
            raise AudioUnavailable(f"the audio device list could not be read: {exc}") from exc

        records: list[DeviceRecord] = []
        for entry in raw:
            host_api_index = int(entry.get("hostapi", -1))
            host_api = (
                str(host_apis[host_api_index]["name"])
                if 0 <= host_api_index < len(host_apis)
                else "unknown"
            )
            records.append(
                DeviceRecord(
                    index=int(entry["index"]),
                    name=str(entry["name"]).strip() or f"device {entry['index']}",
                    host_api=host_api,
                    max_input_channels=int(entry.get("max_input_channels", 0)),
                    max_output_channels=int(entry.get("max_output_channels", 0)),
                    default_sample_rate=float(entry.get("default_samplerate", 0.0)),
                )
            )
        return records

    def default_input_index(self) -> int | None:
        return _valid_index(self._sd.default.device[0])

    def default_output_index(self) -> int | None:
        return _valid_index(self._sd.default.device[1])


def import_sounddevice() -> Any:
    """Import PortAudio lazily; a broken install must degrade, not crash the sidecar."""
    try:
        # Deliberately lazy: importing PortAudio can fail on a machine with a broken install.
        import sounddevice
    except (ImportError, OSError) as exc:
        raise AudioUnavailable(f"sounddevice/PortAudio is unavailable ({exc})") from exc
    return sounddevice


def _valid_index(value: object) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None


def enumerate_devices(backend: DeviceBackend | None = None) -> DeviceList:
    """List input and output devices, degrading to an explained empty list.

    Demonstrates the API contract for the Settings pickers: ids are stable strings, the defaults
    are named separately, and a machine without an audio backend gets ``available=False`` with a
    message instead of an exception.
    """
    try:
        active: DeviceBackend = backend if backend is not None else SoundDeviceBackend()
        records = active.list_devices()
        default_in = active.default_input_index()
        default_out = active.default_output_index()
    except AudioUnavailable as exc:
        return DeviceList(
            inputs=(),
            outputs=(),
            default_input=None,
            default_output=None,
            available=False,
            detail=str(exc),
        )

    inputs: list[AudioDevice] = []
    outputs: list[AudioDevice] = []
    for record in records:
        if record.max_input_channels > 0:
            inputs.append(_as_device(record, is_default=record.index == default_in))
        if record.max_output_channels > 0:
            outputs.append(_as_device(record, is_default=record.index == default_out))

    return DeviceList(
        inputs=tuple(inputs),
        outputs=tuple(outputs),
        default_input=next((device.id for device in inputs if device.is_default), None),
        default_output=next((device.id for device in outputs if device.is_default), None),
        available=bool(inputs),
        detail=None if inputs else "no audio input device was reported by the system",
    )


def _as_device(record: DeviceRecord, *, is_default: bool) -> AudioDevice:
    return AudioDevice(
        id=device_id(record),
        name=record.name,
        host_api=record.host_api,
        max_input_channels=record.max_input_channels,
        max_output_channels=record.max_output_channels,
        default_sample_rate=record.default_sample_rate,
        is_default=is_default,
    )


def resolve_input_index(backend: DeviceBackend, selector: str | None) -> int | None:
    """Turn a persisted selector into a PortAudio input index.

    ``None``/empty means "the system default at this moment" (deliberately re-resolved on every
    open, so plugging in a headset is picked up on the next start). A selector that no longer
    matches raises :class:`DeviceNotFound`; silently recording from the wrong microphone would be
    worse than reporting it.
    """
    return _resolve_index(
        backend,
        selector,
        outputs=False,
        default=backend.default_input_index,
        noun="input",
    )


def resolve_output_index(backend: DeviceBackend | None, selector: str | None) -> int | None:
    """Turn ``voice.outputDevice`` into a PortAudio output index.

    Same contract as :func:`resolve_input_index` (``None`` = the current system default, a stale
    selector raises :class:`DeviceNotFound`) so the TTS path cannot silently play into a device
    the user unpicked. ``backend=None`` resolves through PortAudio, which is what the runtime
    does; a test injects the fake.
    """
    active = backend if backend is not None else SoundDeviceBackend()
    return _resolve_index(
        active,
        selector,
        outputs=True,
        default=active.default_output_index,
        noun="output",
    )


def _resolve_index(
    backend: DeviceBackend,
    selector: str | None,
    *,
    outputs: bool,
    default: Callable[[], int | None],
    noun: str,
) -> int | None:
    """Shared selector resolution: exact id, then case-insensitive name, else the default."""
    if selector is None or not selector.strip():
        return default()

    wanted = selector.strip()
    records = [
        record
        for record in backend.list_devices()
        if (record.max_output_channels if outputs else record.max_input_channels) > 0
    ]
    for record in records:
        if device_id(record) == wanted:
            return record.index
    lowered = wanted.lower()
    for record in records:
        if lowered in record.name.lower() or lowered in device_id(record).lower():
            return record.index
    raise DeviceNotFound(f"{noun} device {wanted!r} is not available")


class FrameSource(Protocol):
    """A pull-based source of fixed-size mono frames."""

    @property
    def sample_rate(self) -> int:
        """Rate of the frames this source produces; must be 16 kHz."""
        ...

    def read(self, frames: int) -> Float32Array | None:
        """Return the next ``frames`` samples, or ``None`` when the source is exhausted."""
        ...

    def close(self) -> None:
        """Release the underlying resource. Must be idempotent."""
        ...


class SoundDeviceSource:
    """A 16 kHz mono float32 input stream, read in blocking 32 ms blocks.

    The stream is opened in the constructor so a bad device fails where the caller can report
    it, before the capture thread starts.
    """

    def __init__(
        self,
        *,
        device_index: int | None = None,
        block_frames: int = FRAME_SAMPLES,
    ) -> None:
        self._sd = import_sounddevice()
        self._block_frames = block_frames
        self._stream: Any | None
        try:
            self._stream = self._sd.InputStream(
                samplerate=SAMPLE_RATE,
                blocksize=block_frames,
                channels=1,
                dtype="float32",
                device=device_index,
                latency="low",
            )
            self._stream.start()
        except Exception as exc:
            self._stream = None
            raise AudioUnavailable(f"the microphone could not be opened: {exc}") from exc

    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    def read(self, frames: int) -> Float32Array | None:
        stream = self._stream
        if stream is None:
            return None
        try:
            # The overflow flag is informational: the ring buffer's drop counter is the
            # authoritative diagnostic for a stalled consumer.
            block, _overflowed = stream.read(frames)
        except Exception as exc:
            raise AudioUnavailable(f"reading from the microphone failed: {exc}") from exc
        return as_mono_float32(block)

    def close(self) -> None:
        stream = self._stream
        if stream is None:
            return
        self._stream = None
        try:
            stream.stop()
        finally:
            stream.close()


class WavFileSource:
    """Replays a WAV file through the same frame contract as a microphone.

    This is the fixture path used by the tests (and usable for demos): the samples are 16 kHz
    float32, sliced into 32 ms frames, and :class:`MicCapture` treats them exactly like streamed
    microphone audio. ``loop=True`` repeats the clip, which is how the five-minute background
    fixture is assembled without shipping a 9 MB WAV.
    """

    def __init__(self, path: Path | str, *, loop: bool = False, block_frames: int = FRAME_SAMPLES):
        samples, rate = read_wav(path)
        if rate != SAMPLE_RATE:
            raise ValueError(f"{path} is {rate} Hz; the voice loop requires {SAMPLE_RATE} Hz")
        self._samples = samples
        self._loop = loop
        self._block_frames = block_frames
        self._position = 0
        self._closed = False

    @property
    def sample_rate(self) -> int:
        return SAMPLE_RATE

    def read(self, frames: int) -> Float32Array | None:
        if self._closed:
            return None
        if self._position + frames > self._samples.size:
            if not self._loop:
                return None
            self._position = 0
        block = self._samples[self._position : self._position + frames]
        if block.size < frames:
            return None
        self._position += frames
        return np.array(block, dtype=np.float32, copy=True)

    def close(self) -> None:
        self._closed = True


#: Builds a real capture source for a device selector; injected in tests.
SourceFactory = Callable[[str | None], FrameSource]


def default_source_factory(selector: str | None) -> FrameSource:
    """Open the configured microphone (system default when ``selector`` is ``None``)."""
    backend = SoundDeviceBackend()
    index = resolve_input_index(backend, selector)
    return SoundDeviceSource(device_index=index)


class MicCapture:
    """Owns the audio thread: source → frame buffer, with real-time pacing.

    The thread never does analysis. It only moves samples, so a slow VAD pass shows up as a full
    buffer (and a ``dropped_frames`` count) instead of as an audio dropout.
    """

    def __init__(
        self,
        *,
        source: FrameSource,
        buffer: FrameBuffer,
        device: str | None = None,
        realtime: bool = True,
        on_error: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if source.sample_rate != SAMPLE_RATE:
            raise ValueError(f"source is {source.sample_rate} Hz; expected {SAMPLE_RATE} Hz")
        self._source = source
        self._buffer = buffer
        self._device = device
        self._realtime = realtime
        self._on_error = on_error
        self._clock = clock
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._error: str | None = None
        self._frames_captured = 0
        self._zero_frames = 0
        self._last_frame_at = clock()

    @property
    def device(self) -> str | None:
        """Selector this capture was opened for (``None`` = system default)."""
        return self._device

    @property
    def running(self) -> bool:
        """True while the audio thread is alive."""
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def error(self) -> str | None:
        """Why capture stopped, when it stopped because of a failure."""
        return self._error

    @property
    def digital_silence(self) -> bool:
        """True after :data:`DIGITAL_SILENCE_SECONDS` of exact zeros: access blocked or muted."""
        return self._zero_frames * self._buffer.frame_seconds >= DIGITAL_SILENCE_SECONDS

    @property
    def stalled(self) -> bool:
        """True while running with no frame for :data:`CAPTURE_STALL_SECONDS`: no audio arrives."""
        return self.running and self._clock() - self._last_frame_at >= CAPTURE_STALL_SECONDS

    @property
    def frames_captured(self) -> int:
        """Frames pushed into the buffer by this capture session."""
        return self._frames_captured

    def start(self) -> None:
        """Start capturing. Idempotent."""
        if self.running:
            return
        self._stop.clear()
        self._error = None
        self._zero_frames = 0
        self._last_frame_at = self._clock()
        self._thread = threading.Thread(target=self._run, name="allice-audio-capture", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = STOP_TIMEOUT_SECONDS) -> None:
        """Stop capturing and close the source. Safe to call twice."""
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
            self._thread = None
        self._source.close()

    def _run(self) -> None:
        started = self._clock()
        try:
            while not self._stop.is_set():
                frame = self._source.read(self._buffer.frame_samples)
                if frame is None:
                    return
                self._buffer.push(frame)
                self._frames_captured += 1
                self._last_frame_at = self._clock()
                self._zero_frames = 0 if np.any(frame) else self._zero_frames + 1
                if self._realtime:
                    target = started + self._frames_captured * self._buffer.frame_seconds
                    delay = target - self._clock()
                    if delay > 0:
                        self._stop.wait(delay)
                else:
                    time.sleep(0)  # yield so a stop() call is observed promptly
        except Exception as exc:
            self._error = str(exc) or type(exc).__name__
            if self._on_error is not None:
                self._on_error(self._error)


def split_frames(
    samples: NDArray[np.generic], *, frame_samples: int = FRAME_SAMPLES
) -> list[Float32Array]:
    """Split a drained block back into frames (``FrameBuffer.take`` concatenates them)."""
    mono = as_mono_float32(samples)
    return [
        mono[start : start + frame_samples]
        for start in range(0, mono.size - frame_samples + 1, frame_samples)
    ]
