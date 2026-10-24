"""Audio primitives: conversion, framing, the bounded ring buffer and WAV loading."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from allice_core.voice.audio import (
    FRAME_SAMPLES,
    SAMPLE_RATE,
    FrameBuffer,
    as_mono_float32,
    frames_from,
    read_wav,
    rms,
    to_int16,
)
from allice_core.voice.capture import WavFileSource

FIXTURES = Path(__file__).parent / "fixtures"


def test_int16_is_scaled_to_unit_range() -> None:
    samples = as_mono_float32(np.array([0, 16384, -32768, 32767], dtype=np.int16))

    assert samples.dtype == np.float32
    assert samples[0] == 0.0
    assert samples[1] == pytest.approx(0.5, abs=1e-6)
    assert samples[2] == pytest.approx(-1.0)
    assert samples[3] == pytest.approx(32767 / 32768, abs=1e-6)


def test_stereo_is_averaged_to_mono() -> None:
    stereo = np.array([[1.0, 3.0], [-1.0, 1.0]], dtype=np.float32)

    mono = as_mono_float32(stereo)

    assert mono.tolist() == pytest.approx([2.0, 0.0])


def test_float_audio_is_copied_not_aliased() -> None:
    source = np.zeros(FRAME_SAMPLES, dtype=np.float32)

    mono = as_mono_float32(source)
    source[0] = 0.5

    assert mono[0] == 0.0


def test_unsupported_shapes_are_rejected() -> None:
    with pytest.raises(ValueError):
        as_mono_float32(np.zeros((2, 2, 2), dtype=np.float32))


def test_frames_are_exact_and_drop_the_tail() -> None:
    samples = np.arange(FRAME_SAMPLES * 2 + 100, dtype=np.float32)

    frames = list(frames_from(samples))

    assert len(frames) == 2
    assert all(frame.size == FRAME_SAMPLES for frame in frames)
    assert frames[1][0] == FRAME_SAMPLES


def test_ring_buffer_preserves_order_and_reports_emptiness() -> None:
    buffer = FrameBuffer(capacity_frames=8)

    assert buffer.take().size == 0
    for index in range(3):
        buffer.push(np.full(FRAME_SAMPLES, index, dtype=np.float32))
    drained = buffer.take()

    assert drained.size == 3 * FRAME_SAMPLES
    assert drained[0] == 0.0
    assert drained[FRAME_SAMPLES] == 1.0
    assert drained[2 * FRAME_SAMPLES] == 2.0
    assert buffer.available_frames == 0
    assert buffer.capacity_frames == 8


def test_ring_buffer_is_bounded_and_counts_drops() -> None:
    buffer = FrameBuffer(capacity_frames=4)

    for index in range(10):
        buffer.push(np.full(FRAME_SAMPLES, index, dtype=np.float32))

    assert buffer.available_frames == 4
    assert buffer.dropped_frames == 6
    drained = buffer.take()
    # The oldest audio was evicted: frames 6..9 survived.
    assert drained[0] == 6.0
    assert drained[3 * FRAME_SAMPLES] == 9.0


def test_ring_buffer_rejects_a_wrong_sized_frame() -> None:
    buffer = FrameBuffer(capacity_frames=2)

    with pytest.raises(ValueError, match="512 samples"):
        buffer.push(np.zeros(100, dtype=np.float32))


def test_take_limits_the_batch() -> None:
    buffer = FrameBuffer(capacity_frames=10)
    for index in range(5):
        buffer.push(np.full(FRAME_SAMPLES, index, dtype=np.float32))

    first = buffer.take(max_frames=2)

    assert first.size == 2 * FRAME_SAMPLES
    assert buffer.available_frames == 3


def test_read_wav_returns_the_documented_format(clips: dict[str, np.ndarray]) -> None:
    samples = clips["speech_en.wav"]

    assert samples.dtype == np.float32
    assert samples.size == pytest.approx(3.9 * SAMPLE_RATE, abs=SAMPLE_RATE // 10)
    assert np.abs(samples).max() <= 1.0


def test_read_wav_reads_the_rate_from_the_header() -> None:
    samples, rate = read_wav(FIXTURES / "silence_1s.wav")

    assert rate == SAMPLE_RATE
    assert samples.size == SAMPLE_RATE
    assert not samples.any()


def test_wav_source_replays_exactly_then_ends() -> None:
    source = WavFileSource(FIXTURES / "silence_1s.wav")
    blocks = []
    while (block := source.read(FRAME_SAMPLES)) is not None:
        blocks.append(block)

    assert len(blocks) == SAMPLE_RATE // FRAME_SAMPLES
    assert all(block.size == FRAME_SAMPLES and block.dtype == np.float32 for block in blocks)
    source.close()
    assert source.read(FRAME_SAMPLES) is None


def test_wav_source_can_loop_for_long_backgrounds() -> None:
    source = WavFileSource(FIXTURES / "silence_1s.wav", loop=True)
    for _ in range(SAMPLE_RATE // FRAME_SAMPLES + 2):
        assert source.read(FRAME_SAMPLES) is not None


def test_wav_source_rejects_a_non_16khz_file(tmp_path: Path) -> None:
    path = tmp_path / "odd.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8_000)
        handle.writeframes(b"\x00\x00" * 800)

    with pytest.raises(ValueError, match="16000 Hz"):
        WavFileSource(path)


def test_rms_and_int16_conversion() -> None:
    assert rms(np.zeros(FRAME_SAMPLES, dtype=np.float32)) == 0.0
    assert rms(np.full(FRAME_SAMPLES, 0.5, dtype=np.float32)) == pytest.approx(0.5)

    pcm = to_int16(np.array([-1.0, 0.0, 1.0, 2.0], dtype=np.float32))

    assert pcm.dtype == np.int16
    assert pcm.tolist() == [-32767, 0, 32767, 32767]
