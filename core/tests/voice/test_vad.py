"""Silero VAD: the timing contract (pure gate) and the real model on real fixtures.

The gate tests pin the numbers from the sub-plan down to the millisecond; the model tests prove
the wrapper actually runs the shipped graph and that the gate's decisions hold on audio rather
than on synthetic probabilities.
"""

from __future__ import annotations

import numpy as np
import pytest

from allice_core.voice.audio import FRAME_MS, frames_from
from allice_core.voice.vad import (
    DEADBAND_WEIGHT,
    EOU_SILENCE_MS,
    MAX_UTTERANCE_MS,
    MIN_SPEECH_MS,
    SPEECH_END_SILENCE_MS,
    SileroVad,
    VadGate,
    VadSignal,
)


def _feed(gate: VadGate, probabilities: list[float], *, start_ms: float = 0.0) -> list[VadSignal]:
    signals: list[VadSignal] = []
    for index, probability in enumerate(probabilities, start=1):
        signals.extend(gate.process(probability, timestamp_ms=start_ms + index * FRAME_MS))
    return signals


def test_silence_produces_no_events() -> None:
    gate = VadGate()

    assert _feed(gate, [0.0] * 100) == []


def test_noise_below_the_start_threshold_never_opens_an_utterance() -> None:
    gate = VadGate()

    assert _feed(gate, [0.45] * 200) == []
    assert gate.in_speech is False


def test_speech_start_needs_three_voiced_frames() -> None:
    gate = VadGate()

    assert _feed(gate, [0.9, 0.9]) == []
    signals = _feed(gate, [0.9], start_ms=2 * FRAME_MS)

    assert [signal.kind for signal in signals] == ["speech_start"]
    assert signals[0].timestamp_ms == pytest.approx(MIN_SPEECH_MS)


def test_speech_end_is_within_300ms_of_the_last_voiced_frame() -> None:
    gate = VadGate()
    voiced = 20

    signals = _feed(gate, [0.9] * voiced + [0.0] * 60)
    end = next(signal for signal in signals if signal.kind == "speech_end")

    assert end.last_voiced_ms is not None
    assert end.last_voiced_ms == pytest.approx(voiced * FRAME_MS)
    stop_latency = end.timestamp_ms - end.last_voiced_ms
    assert stop_latency <= 300.0
    assert stop_latency == pytest.approx(SPEECH_END_SILENCE_MS)


def test_end_of_utterance_waits_for_700ms_of_silence() -> None:
    gate = VadGate()

    signals = _feed(gate, [0.9] * 20 + [0.0] * 60)

    eou = next(signal for signal in signals if signal.kind == "end_of_utterance")
    assert eou.timestamp_ms - (eou.last_voiced_ms or 0.0) >= EOU_SILENCE_MS
    assert gate.in_speech is False


def test_a_mid_sentence_pause_does_not_hide_the_second_half() -> None:
    """A pause under 700 ms only closes the voiced run, not the utterance."""
    gate = VadGate()

    first = _feed(gate, [0.9] * 15 + [0.0] * 10)  # 320 ms of silence: not an EOU
    assert [signal.kind for signal in first].count("end_of_utterance") == 0
    assert gate.in_speech is True

    second = _feed(gate, [0.9] * 15 + [0.0] * 30, start_ms=25 * FRAME_MS)
    kinds = [signal.kind for signal in second]
    assert kinds.count("speech_start") == 0  # still the same utterance
    assert "end_of_utterance" in kinds


def test_the_hysteresis_band_counts_toward_the_eou_silence() -> None:
    """Node 5.4: a frame in the 0.35-0.5 band is a reverb tail — it must not pause the clock.

    It counts at :data:`DEADBAND_WEIGHT` (half), so a room tail now closes the utterance in ~2x
    the threshold of wall time instead of holding it open indefinitely; the threshold itself is
    untouched (:data:`EOU_SILENCE_MS` stays 700 — retuning it is an R-006 option, not this fix).
    """
    gate = VadGate()
    _feed(gate, [0.9] * 20)
    last_voiced = 20 * FRAME_MS

    # 0.4 sits above the stop threshold (0.35) and below the start threshold (0.5): not voiced,
    # but not quiet either.
    first = _feed(gate, [0.4] * 10, start_ms=last_voiced)
    assert first == [], "10 x 32 ms at half weight is 160 ms: neither end fires yet"
    assert gate.in_speech is True
    assert gate.silence_ms == pytest.approx(10 * FRAME_MS * DEADBAND_WEIGHT)

    rest = _feed(gate, [0.4] * 60, start_ms=30 * FRAME_MS)

    assert [signal.kind for signal in rest] == ["speech_end", "end_of_utterance"]
    assert rest[0].timestamp_ms - last_voiced == pytest.approx(
        SPEECH_END_SILENCE_MS / DEADBAND_WEIGHT
    )
    assert rest[1].timestamp_ms - last_voiced == pytest.approx(1408.0)  # 44 frames x 32 ms
    assert rest[1].timestamp_ms - (rest[1].last_voiced_ms or 0.0) >= EOU_SILENCE_MS
    assert gate.in_speech is False


def test_a_long_utterance_is_capped_at_ten_seconds() -> None:
    gate = VadGate()

    signals = _feed(gate, [0.9] * (int(MAX_UTTERANCE_MS / FRAME_MS) + 5))

    overflow = [signal for signal in signals if signal.kind == "utterance_overflow"]
    assert len(overflow) == 1
    assert overflow[0].timestamp_ms >= MAX_UTTERANCE_MS
    # The gate resets and immediately starts a fresh utterance from the still-voiced frames:
    # a stuck-open microphone cannot pin the gate in one endless utterance.
    after = signals[signals.index(overflow[0]) :]
    assert any(signal.kind == "speech_start" for signal in after)


def test_reset_forgets_the_open_utterance() -> None:
    gate = VadGate()
    _feed(gate, [0.9] * 20)

    gate.reset()

    assert gate.in_speech is False
    assert gate.last_voiced_ms is None


def test_gate_validates_its_configuration() -> None:
    with pytest.raises(ValueError):
        VadGate(start_threshold=0.3, stop_threshold=0.6)
    with pytest.raises(ValueError):
        VadGate(end_silence_ms=800, eou_silence_ms=700)


def test_real_model_says_nothing_on_silence(
    silero: SileroVad, clips: dict[str, np.ndarray]
) -> None:
    gate = VadGate()
    signals: list[VadSignal] = []

    for index, frame in enumerate(frames_from(clips["silence_1s.wav"]), start=1):
        probability = silero.probability(frame)
        signals.extend(gate.process(probability, timestamp_ms=index * FRAME_MS))

    assert signals == []


def test_real_model_finds_the_speech_in_a_recorded_utterance(
    silero: SileroVad, clips: dict[str, np.ndarray]
) -> None:
    gate = VadGate()
    signals: list[VadSignal] = []
    probabilities: list[float] = []

    for index, frame in enumerate(frames_from(clips["speech_en.wav"]), start=1):
        probability = silero.probability(frame)
        probabilities.append(probability)
        signals.extend(gate.process(probability, timestamp_ms=index * FRAME_MS))

    starts = [signal for signal in signals if signal.kind == "speech_start"]
    ends = [signal for signal in signals if signal.kind == "speech_end"]
    assert len(starts) == 1
    assert max(probabilities) > 0.9  # real speech, not a near-threshold accident
    assert ends, "the model must also report the end of the voiced run"
    for end in ends:
        assert end.last_voiced_ms is not None
        assert end.timestamp_ms - end.last_voiced_ms <= 300.0

    eou = [signal for signal in signals if signal.kind == "end_of_utterance"]
    assert eou, "the clip ends with silence, so the utterance must close"
    assert eou[-1].timestamp_ms - (eou[-1].last_voiced_ms or 0.0) >= EOU_SILENCE_MS


def test_real_model_ignores_stationary_noise(
    silero: SileroVad, clips: dict[str, np.ndarray]
) -> None:
    gate = VadGate()
    signals: list[VadSignal] = []

    for index, frame in enumerate(frames_from(clips["noise_10s.wav"][: 5 * 16_000]), start=1):
        signals.extend(gate.process(silero.probability(frame), timestamp_ms=index * FRAME_MS))

    assert [signal.kind for signal in signals if signal.kind != "speech_end"] == []
