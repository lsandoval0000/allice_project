"""Audio primitives shared by capture, VAD, STT and (later) TTS.

Everything in the voice loop works on one shape: **mono, 16 kHz, float32 samples in
``[-1.0, 1.0]``**, sliced into fixed :data:`FRAME_SAMPLES` frames (32 ms, the frame size Silero
VAD expects). Conversion from the hardware types happens once, at the capture seam, so no
downstream component has to care where the audio came from — a microphone, a WAV fixture and a
synthetic test signal are indistinguishable from here on.

The ring buffer is the hand-off between the two threads of the loop: the capture thread only
ever *pushes*, the processing thread only ever *takes*. It is bounded, so a stalled consumer
loses the oldest audio instead of growing without limit, and every dropped frame is counted
(``dropped_frames``) because a silently truncated utterance is a bug worth seeing.
"""

from __future__ import annotations

import threading
import wave
from collections import deque
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Final

import numpy as np
from numpy.typing import NDArray

__all__ = [
    "DEFAULT_BUFFER_FRAMES",
    "FRAME_MS",
    "FRAME_SAMPLES",
    "FRAME_SECONDS",
    "SAMPLE_RATE",
    "Float32Array",
    "FrameBuffer",
    "as_mono_float32",
    "frames_from",
    "read_wav",
    "rms",
    "to_int16",
]

#: Sample rate the whole voice pipeline (and every model in it) is built for.
SAMPLE_RATE: Final = 16_000

#: Samples per analysis frame: 512 / 16 kHz = 32 ms, the Silero VAD v4/v5 window.
FRAME_SAMPLES: Final = 512

FRAME_SECONDS: Final = FRAME_SAMPLES / SAMPLE_RATE

FRAME_MS: Final = FRAME_SECONDS * 1_000.0

#: ~8 s of audio at 32 ms per frame; enough slack to absorb a scheduling hiccup.
DEFAULT_BUFFER_FRAMES: Final = 256

#: The one array type used for audio throughout the package.
Float32Array = NDArray[np.float32]


def as_mono_float32(samples: Sequence[float] | NDArray[np.generic]) -> Float32Array:
    """Convert PCM or planar audio to mono float32 in ``[-1.0, 1.0]``.

    Integers are scaled by the full range of their dtype (``int16`` by 32768), floats are
    passed through unclipped, and a ``(frames, channels)`` array is averaged down to mono.
    The result is always a fresh, contiguous array so it can outlive the caller's buffer.
    """
    array = np.asarray(samples)
    if array.ndim == 2:
        if array.shape[1] == 0:
            raise ValueError("audio array has no channels")
        array = array.astype(np.float32).mean(axis=1)
    elif array.ndim != 1:
        raise ValueError(f"audio must be 1-D or (frames, channels); got shape {array.shape}")

    if array.size == 0:
        return np.zeros(0, dtype=np.float32)
    if np.issubdtype(array.dtype, np.integer):
        limits = np.iinfo(array.dtype)
        scale = float(max(abs(int(limits.min)), int(limits.max)))
        return np.ascontiguousarray(array.astype(np.float32) / scale, dtype=np.float32)
    if np.issubdtype(array.dtype, np.floating):
        return np.ascontiguousarray(array.astype(np.float32), dtype=np.float32)
    raise ValueError(f"unsupported audio dtype {array.dtype}")


def frames_from(
    samples: Sequence[float] | NDArray[np.generic],
    *,
    frame_samples: int = FRAME_SAMPLES,
) -> Iterator[Float32Array]:
    """Slice a signal into exact, non-overlapping frames; a short tail is dropped."""
    mono = as_mono_float32(samples)
    for start in range(0, mono.size - frame_samples + 1, frame_samples):
        yield mono[start : start + frame_samples]


def rms(samples: Sequence[float] | NDArray[np.generic]) -> float:
    """Root-mean-square amplitude; the cheap loudness number TTS metering also uses."""
    mono = as_mono_float32(samples)
    if mono.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(mono, dtype=np.float32))))


def to_int16(samples: Sequence[float] | NDArray[np.generic]) -> NDArray[np.int16]:
    """Quantise float audio for models and devices that expect 16-bit PCM."""
    mono = np.clip(as_mono_float32(samples), -1.0, 1.0)
    return np.round(mono * 32767.0).astype(np.int16)


def read_wav(path: Path | str) -> tuple[Float32Array, int]:
    """Read a WAV file as mono float32 plus its sample rate.

    Used by the fixture loader and by :class:`~allice_core.voice.capture.WavFileSource`; it is a
    plain ``wave`` reader (PCM 8/16/24/32-bit) with no resampling, so a fixture that is not
    16 kHz is rejected by the pipeline instead of being silently misread.
    """
    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        sample_rate = handle.getframerate()
        width = handle.getsampwidth()
        raw = handle.readframes(handle.getnframes())

    samples: NDArray[np.generic]
    if width == 1:
        samples = np.frombuffer(raw, dtype=np.uint8).astype(np.int16) - 128
    elif width == 2:
        samples = np.frombuffer(raw, dtype="<i2")
    elif width == 3:
        packed = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        samples = (packed[:, 0] | (packed[:, 1] << 8) | (packed[:, 2] << 16)) << 8
        samples = (samples >> 8).astype(np.int32)
    elif width == 4:
        samples = np.frombuffer(raw, dtype="<i4")
    else:
        raise ValueError(f"unsupported WAV sample width: {width} bytes")

    if channels > 1:
        return as_mono_float32(samples.reshape(-1, channels)), sample_rate
    return as_mono_float32(samples), sample_rate


class FrameBuffer:
    """Bounded, thread-safe queue of fixed-size mono frames.

    The capture thread calls :meth:`push`; the processing thread calls :meth:`take`. Both are
    O(1) amortised and neither blocks the other for longer than a lock acquisition, so a slow
    VAD pass can never stall the audio callback.
    """

    def __init__(
        self,
        *,
        capacity_frames: int = DEFAULT_BUFFER_FRAMES,
        frame_samples: int = FRAME_SAMPLES,
    ) -> None:
        if capacity_frames <= 0:
            raise ValueError("capacity_frames must be positive")
        if frame_samples <= 0:
            raise ValueError("frame_samples must be positive")
        self._frames: deque[Float32Array] = deque()
        self._capacity = capacity_frames
        self._frame_samples = frame_samples
        self._lock = threading.Lock()
        self._dropped = 0

    @property
    def capacity_frames(self) -> int:
        """How many frames fit before the oldest is evicted."""
        return self._capacity

    @property
    def frame_samples(self) -> int:
        """Samples per frame this buffer enforces."""
        return self._frame_samples

    @property
    def frame_seconds(self) -> float:
        """Duration of one buffered frame."""
        return self._frame_samples / SAMPLE_RATE

    @property
    def available_frames(self) -> int:
        """Frames currently buffered."""
        with self._lock:
            return len(self._frames)

    @property
    def dropped_frames(self) -> int:
        """Frames evicted because the consumer fell behind."""
        with self._lock:
            return self._dropped

    def push(self, frame: Sequence[float] | NDArray[np.generic]) -> None:
        """Append one frame, evicting the oldest when full."""
        samples = as_mono_float32(frame)
        if samples.size != self._frame_samples:
            raise ValueError(
                f"frame must contain {self._frame_samples} samples, got {samples.size}"
            )
        with self._lock:
            if len(self._frames) >= self._capacity:
                self._frames.popleft()
                self._dropped += 1
            self._frames.append(samples)

    def take(self, max_frames: int | None = None) -> Float32Array:
        """Drain up to ``max_frames`` frames and return them concatenated.

        Returns an empty array when nothing is buffered, so callers can loop without a
        sentinel: audio may legitimately be absent while the microphone is warming up.
        """
        if max_frames is not None and max_frames <= 0:
            raise ValueError("max_frames must be positive or None")
        with self._lock:
            if not self._frames:
                return np.zeros(0, dtype=np.float32)
            count = len(self._frames) if max_frames is None else min(max_frames, len(self._frames))
            chunks = [self._frames.popleft() for _ in range(count)]
        return np.concatenate(chunks)

    def clear(self) -> None:
        """Drop everything buffered (used when an utterance is abandoned)."""
        with self._lock:
            self._frames.clear()

    def reset_counters(self) -> None:
        """Zero the drop counter (keeps diagnostics per session rather than forever)."""
        with self._lock:
            self._dropped = 0
