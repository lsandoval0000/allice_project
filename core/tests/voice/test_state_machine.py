"""The state machine and the frame processor, driven by injected events and scripted VADs.

No audio device, no model and no wall clock: the reducer is pure, and the processor's clock is
derived from the samples it consumes, so every assertion here is exact.

Entry is one of three triggers — the shell's manual trigger (hotkey / tray / API), or VAD speech
in open-mic mode. Nodes 2.2.2 and 2.2.5 are proven here at the reducer level; the post-speech
echo tail (which needs a clock) lives in ``test_loop.py``.
"""

from __future__ import annotations

import numpy as np
import pytest

from allice_core.voice.audio import FRAME_MS, FRAME_SAMPLES, Float32Array
from allice_core.voice.loop import (
    ECHO_BARGE_IN_THRESHOLD,
    FrameProcessor,
    VoiceEvent,
    VoiceEventKind,
    VoiceStateMachine,
)
from allice_core.voice.vad import VadGate, VadSignal


def test_full_cycle_idle_to_listening_to_thinking_to_speaking_to_idle() -> None:
    """Node 2.3: the accepted transition graph, driven one event at a time."""
    machine = VoiceStateMachine()
    assert machine.state == "idle"

    trigger = machine.handle(VoiceEvent(kind="manual_listen", timestamp_ms=100.0))
    assert (trigger.state, trigger.actions, trigger.changed) == ("listening", (), True)

    utterance = np.zeros(FRAME_SAMPLES * 10, dtype=np.float32)
    eou = machine.handle(VoiceEvent(kind="end_of_utterance", timestamp_ms=900.0, audio=utterance))
    assert (eou.state, eou.actions) == ("thinking", ("run_turn",))

    done = machine.handle(VoiceEvent(kind="think_done"))
    assert (done.state, done.actions) == ("speaking", ("speak",))

    spoken = machine.handle(VoiceEvent(kind="speak_done"))
    assert (spoken.state, spoken.actions) == ("idle", ())


def test_a_repeated_trigger_while_listening_is_ignored() -> None:
    machine = VoiceStateMachine()
    machine.handle(VoiceEvent(kind="manual_listen"))

    repeated = machine.handle(VoiceEvent(kind="manual_listen"))

    assert repeated.state == "listening"
    assert repeated.changed is False
    assert repeated.actions == ()


def test_speech_alone_never_starts_a_turn_in_push_to_talk_mode() -> None:
    """Node 2.2.5: with ``pushToTalk = true`` only the shell's trigger opens a turn."""
    machine = VoiceStateMachine(open_mic=False)

    for _ in range(3):
        transition = machine.handle(VoiceEvent(kind="speech_start", score=0.99))

    assert machine.open_mic is False
    assert transition.state == "idle"
    assert transition.changed is False


def test_open_mic_speech_starts_a_turn() -> None:
    """Node 2.2.5: with ``pushToTalk = false`` the VAD itself is the trigger."""
    machine = VoiceStateMachine(open_mic=True)

    transition = machine.handle(VoiceEvent(kind="speech_start", score=0.91))

    assert (transition.state, transition.changed) == ("listening", True)


def test_the_mode_switch_takes_effect_without_a_restart() -> None:
    machine = VoiceStateMachine()

    machine.set_open_mic(True)
    opened = machine.handle(VoiceEvent(kind="speech_start", score=0.9))
    assert opened.state == "listening"

    machine.set_open_mic(False)
    machine.handle(VoiceEvent(kind="cancel"))
    ignored = machine.handle(VoiceEvent(kind="speech_start", score=0.9))
    assert ignored.state == "idle"


def test_an_utterance_that_never_started_does_not_think() -> None:
    machine = VoiceStateMachine()
    idle_only: tuple[VoiceEventKind, ...] = (
        "speech_start",
        "speech_end",
        "end_of_utterance",
        "think_done",
        "speak_done",
    )

    for kind in idle_only:
        transition = machine.handle(VoiceEvent(kind=kind))
        assert transition.state == "idle"


def test_vad_markers_inside_listening_do_not_end_the_turn() -> None:
    machine = VoiceStateMachine()
    machine.handle(VoiceEvent(kind="manual_listen"))
    markers: tuple[VoiceEventKind, ...] = ("speech_start", "speech_end", "speech_start")

    for kind in markers:
        transition = machine.handle(VoiceEvent(kind=kind, score=0.95))
        assert transition.state == "listening"
        assert transition.actions == ()


def test_a_failed_turn_returns_to_idle_instead_of_getting_stuck() -> None:
    machine = VoiceStateMachine()
    machine.handle(VoiceEvent(kind="manual_listen"))
    machine.handle(VoiceEvent(kind="end_of_utterance"))

    failed = machine.handle(VoiceEvent(kind="think_failed"))

    assert (failed.state, failed.changed) == ("idle", True)


def test_overflow_also_starts_the_turn() -> None:
    machine = VoiceStateMachine()
    machine.handle(VoiceEvent(kind="manual_listen"))

    overflow = machine.handle(VoiceEvent(kind="utterance_overflow"))

    assert (overflow.state, overflow.actions) == ("thinking", ("run_turn",))


def test_speaking_while_the_user_talks_back_is_a_barge_in() -> None:
    machine = VoiceStateMachine()
    setup: tuple[VoiceEventKind, ...] = ("manual_listen", "end_of_utterance", "think_done")
    for kind in setup:
        machine.handle(VoiceEvent(kind=kind))
    assert machine.state == "speaking"

    barge_in = machine.handle(VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD))

    assert (barge_in.state, barge_in.actions) == ("listening", ("cancel_turn",))


def test_a_barge_in_below_the_echo_threshold_is_ignored() -> None:
    """Allice's own voice through the speakers scores lower than a person at the microphone."""
    machine = VoiceStateMachine()
    for kind in ("manual_listen", "end_of_utterance", "think_done"):
        machine.handle(VoiceEvent(kind=kind))

    quiet = machine.handle(VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD - 0.01))

    assert quiet.state == "speaking"
    assert quiet.actions == ()
    assert quiet.changed is False


@pytest.mark.parametrize("score", [0.0, 0.5, 0.79])
def test_any_score_under_the_threshold_leaves_playback_alone(score: float) -> None:
    machine = VoiceStateMachine()
    for kind in ("manual_listen", "end_of_utterance", "think_done"):
        machine.handle(VoiceEvent(kind=kind))

    assert machine.handle(VoiceEvent(kind="speech_start", score=score)).state == "speaking"


def test_cancel_returns_to_idle_from_every_state() -> None:
    scenarios: tuple[tuple[VoiceEventKind, ...], ...] = (
        (),
        ("manual_listen",),
        ("manual_listen", "end_of_utterance"),
        ("manual_listen", "end_of_utterance", "think_done"),
        ("speech_start",),
    )
    for setup in scenarios:
        machine = VoiceStateMachine(open_mic=True)
        for kind in setup:
            machine.handle(VoiceEvent(kind=kind, score=0.95))

        cancelled = machine.handle(VoiceEvent(kind="cancel"))

        assert (cancelled.state, cancelled.actions) == ("idle", ("cancel_turn",))


def test_manual_listen_starts_the_same_path_in_both_modes() -> None:
    for open_mic in (False, True):
        machine = VoiceStateMachine(open_mic=open_mic)

        transition = machine.handle(VoiceEvent(kind="manual_listen"))

        assert (transition.state, transition.changed) == ("listening", True)


class ScriptedVad:
    """A VAD whose probabilities come from a list — the seam the processor is designed around."""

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


def _frame() -> Float32Array:
    return np.zeros(FRAME_SAMPLES, dtype=np.float32)


def test_processor_emits_start_end_and_eou_with_the_utterance_audio() -> None:
    vad = ScriptedVad([0.0] * 10 + [0.9] * 20 + [0.0] * 40)
    processor = FrameProcessor(vad=vad)

    events: list[VoiceEvent] = []
    for _ in range(70):
        events.extend(processor.process(_frame()))

    kinds = [event.kind for event in events]
    assert kinds.count("speech_start") == 1
    assert kinds.count("speech_end") == 1
    assert kinds.count("end_of_utterance") == 1

    eou = next(event for event in events if event.kind == "end_of_utterance")
    assert eou.audio is not None
    # The pre-roll window is 10 frames (320 ms). Speech starts on the third voiced frame, so
    # the seed holds frames 4..13 and frames 14..30 follow it: 27 frames. The 22 trailing
    # silence frames the EOU timer waited out are trimmed back to the last voiced frame.
    assert eou.audio.size == 27 * FRAME_SAMPLES
    assert processor.utterance_active is False


def test_speech_start_carries_the_vad_probability() -> None:
    """The score is what lets the loop tell the user's voice from its own playback."""
    processor = FrameProcessor(vad=ScriptedVad([0.0, 0.92, 0.92, 0.92]))

    events = [event for _ in range(4) for event in processor.process(_frame())]

    start = next(event for event in events if event.kind == "speech_start")
    assert start.score == pytest.approx(0.92)


def test_processor_resets_its_audio_clock() -> None:
    processor = FrameProcessor(vad=ScriptedVad([0.0] * 5))
    for _ in range(5):
        processor.process(_frame())

    processor.reset()

    assert processor.now_ms == 0.0


def test_processor_reports_a_single_start_per_utterance() -> None:
    processor = FrameProcessor(vad=ScriptedVad([0.9] * 20))

    events: list[VoiceEvent] = []
    for _ in range(20):
        events.extend(processor.process(_frame()))

    assert [event.kind for event in events] == ["speech_start"]
    assert processor.now_ms == pytest.approx(20 * FRAME_MS)
