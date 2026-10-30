"""The async driver: bus events, the transcript seam, cancellation and the trigger modes.

The loop is exercised with an injected :class:`~allice_core.voice.loop.SpeechPipeline`; there is
no STT or TTS in this sub-plan, so the fake is where those stages will later plug in. The clock
is injected too, which is what makes the post-speech echo tail deterministic (node 2.2.5).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import numpy as np

from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    TRANSCRIPT_FINAL,
    VOICE_STATE,
    Event,
)
from allice_core.voice.audio import FRAME_SAMPLES, Float32Array
from allice_core.voice.loop import (
    BARGE_IN_MIN_VOICED_MS,
    ECHO_BARGE_IN_THRESHOLD,
    ECHO_TAIL_MS,
    UnavailableSpeechPipeline,
    VoiceEvent,
    VoiceLoop,
    VoiceStateMachine,
)


class FakePipeline:
    """Records what the loop asked for; ``block_speech`` keeps SPEAK open for barge-in.

    ``partial_delay`` makes a provisional transcription slow, which is how the coalescing test
    gets a second snapshot to arrive while the first is still in the model.
    """

    available = True

    def __init__(
        self,
        *,
        text: str | None = "hola",
        block_speech: bool = False,
        partial_delay: float = 0.0,
    ) -> None:
        self.text = text
        self.block_speech = block_speech
        self.partial_delay = partial_delay
        self.audio_seen: list[int] = []
        self.partial_audio: list[int] = []
        self.responded: list[tuple[str, str]] = []
        self.spoken: list[str] = []
        self.stopped = 0

    async def transcribe(self, audio: Float32Array) -> str | None:
        self.audio_seen.append(int(audio.size))
        return self.text

    async def transcribe_partial(self, audio: Float32Array) -> str | None:
        self.partial_audio.append(int(audio.size))
        if self.partial_delay:
            await asyncio.sleep(self.partial_delay)
        return f"parcial {audio.size}"

    async def respond(self, text: str, turn_id: str) -> None:
        self.responded.append((text, turn_id))

    async def speak(self, turn_id: str) -> None:
        self.spoken.append(turn_id)
        if self.block_speech:
            await asyncio.Event().wait()

    async def stop_speaking(self) -> None:
        self.stopped += 1


class FakeClock:
    """A monotonic clock the test advances by hand."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def _await_state(loop: VoiceLoop, state: str, timeout: float = 3.0) -> str:
    """Wait for the driver to reach ``state``; failing loudly beats hanging the suite."""
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if loop.state == state:
            return state
        await asyncio.sleep(0.005)
    raise AssertionError(f"the voice loop stayed in {loop.state!r} instead of reaching {state!r}")


def _speaking_loop(
    bus: EventBus,
    pipeline: FakePipeline,
    *,
    open_mic: bool,
    clock: Callable[[], float],
) -> VoiceLoop:
    """A loop whose machine is already in ``speaking`` (no turn task to wait for)."""
    machine = VoiceStateMachine(open_mic=open_mic)
    for event in (
        VoiceEvent(kind="manual_listen"),
        VoiceEvent(kind="end_of_utterance"),
        VoiceEvent(kind="think_done"),
    ):
        machine.handle(event)
    assert machine.state == "speaking"
    return VoiceLoop(bus, pipeline=pipeline, machine=machine, open_mic=open_mic, clock=clock)


async def test_a_full_turn_publishes_transcript_final_and_the_state_sequence() -> None:
    bus = EventBus()
    pipeline = FakePipeline()
    loop = VoiceLoop(bus, pipeline=pipeline)
    utterance = np.zeros(FRAME_SAMPLES * 5, dtype=np.float32)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=utterance))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    names = [event.name for event in events]
    transcript = next(event for event in events if event.name == TRANSCRIPT_FINAL)
    assert transcript.payload["text"] == "hola"
    assert pipeline.audio_seen == [utterance.size]
    assert pipeline.responded == [("hola", str(transcript.payload["turnId"]))]
    assert pipeline.spoken == [str(transcript.payload["turnId"])]

    states = [event.payload["state"] for event in events if event.name == VOICE_STATE]
    assert states == ["listening", "thinking", "speaking", "idle"]
    assert names.count(TRANSCRIPT_FINAL) == 1
    final_state: str = loop.state
    assert final_state == "idle"


async def test_an_empty_transcript_falls_back_to_idle_without_a_turn() -> None:
    bus = EventBus()
    pipeline = FakePipeline(text=None)
    loop = VoiceLoop(bus, pipeline=pipeline)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert pipeline.responded == []
    assert [event.name for event in events].count(TRANSCRIPT_FINAL) == 0
    final_state: str = loop.state
    assert final_state == "idle"


async def test_open_mic_mode_turns_speech_into_a_user_message() -> None:
    """Node 2.2.5: with ``pushToTalk = false`` no hotkey and no tray click are needed."""
    bus = EventBus()
    pipeline = FakePipeline()
    loop = VoiceLoop(bus, pipeline=pipeline, open_mic=True)
    utterance = np.zeros(FRAME_SAMPLES * 4, dtype=np.float32)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="speech_start", score=0.93))
            assert loop.state == "listening"
            await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=utterance))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert [text for text, _ in pipeline.responded] == ["hola"]
    assert [event.name for event in events].count(TRANSCRIPT_FINAL) == 1


async def test_push_to_talk_mode_ignores_speech_alone() -> None:
    """The same speech, with ``pushToTalk = true``, must not produce a turn."""
    bus = EventBus()
    pipeline = FakePipeline()
    loop = VoiceLoop(bus, pipeline=pipeline, open_mic=False)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="speech_start", score=0.93))
            await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert loop.state == "idle"
    assert pipeline.audio_seen == []
    assert pipeline.responded == []
    assert [event.payload["state"] for event in events if event.name == VOICE_STATE] == []


async def test_the_mode_can_be_switched_on_a_running_loop() -> None:
    loop = VoiceLoop(EventBus(), pipeline=FakePipeline(), open_mic=False)

    ignored = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.9))
    assert (ignored.state, ignored.changed) == ("idle", False)

    loop.set_open_mic(True)
    assert loop.open_mic is True
    await loop.dispatch(VoiceEvent(kind="speech_start", score=0.9))

    assert loop.state == "listening"


async def test_the_echo_tail_swallows_self_hearing_after_playback() -> None:
    """Node 2.2.5: no self-turn inside ECHO_TAIL_MS after ``speak_done``, then normal again."""
    clock = FakeClock()
    loop = _speaking_loop(EventBus(), FakePipeline(), open_mic=True, clock=clock)

    await loop.dispatch(VoiceEvent(kind="speak_done"))
    assert loop.state == "idle"

    clock.advance(ECHO_TAIL_MS / 1_000.0 - 0.05)
    inside = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
    assert inside.changed is False
    assert loop.state == "idle"

    clock.advance(0.1)
    after = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
    assert after.state == "listening"


async def test_a_preview_playing_swallows_an_open_mic_start() -> None:
    """Node 5.4: ``/voice/preview`` plays while the loop is ``idle`` — the state cannot guard it.

    The player reports its boundaries, so the loop drops the VAD start Allice's own preview caused
    without any ``speak_done`` in the history: the guard no longer depends on the reducer.
    """
    bus = EventBus()
    pipeline = FakePipeline()
    loop = VoiceLoop(bus, pipeline=pipeline, open_mic=True, clock=FakeClock())

    with bus.subscribe() as queue:
        await loop.start()
        try:
            loop.note_playback("start")
            transition = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
            await asyncio.sleep(0.01)
        finally:
            await loop.stop()
        events = _drain(queue)

    assert (transition.state, transition.changed) == ("idle", False)
    assert pipeline.responded == [] and pipeline.audio_seen == []
    assert [event.name for event in events].count(TRANSCRIPT_FINAL) == 0


async def test_the_tail_after_a_preview_drops_echo_then_hears_the_user() -> None:
    clock = FakeClock()
    loop = VoiceLoop(EventBus(), pipeline=FakePipeline(), open_mic=True, clock=clock)

    loop.note_playback("start")
    clock.advance(2.0)  # the sample plays
    loop.note_playback("end")

    clock.advance(ECHO_TAIL_MS / 1_000.0 - 0.05)
    inside = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
    assert inside.changed is False
    assert loop.state == "idle"

    clock.advance(0.1)
    after = await loop.dispatch(VoiceEvent(kind="speech_start", score=0.99))
    assert after.state == "listening", "the tail is bounded: a user speaking after it is heard"


async def test_reported_playback_does_not_swallow_a_barge_in() -> None:
    """While ``speaking`` the reducer's threshold rule still owns the decision (node 2.2.5).

    Node 8.3(a) adds one thing on top, and only in the driver: the start is held for
    :data:`BARGE_IN_MIN_VOICED_MS` of the injected clock, so the barge-in is the ``speech_end``
    that confirms the utterance outlasted a blip.
    """
    bus = EventBus()
    pipeline = FakePipeline(block_speech=True)
    clock = FakeClock()
    loop = VoiceLoop(bus, pipeline=pipeline, clock=clock)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
        await _await_state(loop, "speaking")
        loop.note_playback("start")

        await loop.dispatch(
            VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD + 0.1)
        )
        clock.advance(0.4)
        transition = await loop.dispatch(VoiceEvent(kind="speech_end"))
        await loop.settle()
        state_after: str = loop.state
    finally:
        await loop.stop()

    assert (transition.state, transition.actions) == ("listening", ("cancel_turn",))
    assert state_after == "listening"


async def test_the_echo_tail_never_blocks_a_manual_trigger() -> None:
    clock = FakeClock()
    loop = _speaking_loop(EventBus(), FakePipeline(), open_mic=True, clock=clock)
    await loop.dispatch(VoiceEvent(kind="speak_done"))

    transition = await loop.dispatch(VoiceEvent(kind="manual_listen"))

    assert (transition.state, transition.changed) == ("listening", True)


async def test_a_barge_in_cancels_playback_and_returns_to_listening() -> None:
    bus = EventBus()
    pipeline = FakePipeline(block_speech=True)
    clock = FakeClock()
    loop = VoiceLoop(bus, pipeline=pipeline, clock=clock)
    transition = None

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
        await _await_state(loop, "speaking")
        assert pipeline.stopped == 0

        await loop.dispatch(
            VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD + 0.1)
        )
        clock.advance(0.4)
        transition = await loop.dispatch(VoiceEvent(kind="speech_end"))
        await loop.settle()
        cancelled = pipeline.stopped
        state_after: str = loop.state
    finally:
        await loop.stop()

    assert transition is not None
    assert (transition.state, transition.actions) == ("listening", ("cancel_turn",))
    assert cancelled == 1
    assert state_after == "listening"


async def test_speech_below_the_echo_threshold_does_not_barge_in() -> None:
    """60 s of Allice's own TTS on speakers must not cut her off: it never scores this high."""
    bus = EventBus()
    pipeline = FakePipeline(block_speech=True)
    loop = VoiceLoop(bus, pipeline=pipeline)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
        await _await_state(loop, "speaking")

        transition = await loop.dispatch(
            VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD - 0.2)
        )
        state_during = loop.state
        stopped = pipeline.stopped
    finally:
        await loop.stop()

    assert transition.changed is False
    assert state_during == "speaking"
    assert stopped == 0  # no barge-in cancellation was triggered


# ------------------------------------------------ node 8.3: the playback boundary is not a turn


async def test_a_blip_of_self_hearing_neither_barges_in_nor_starts_a_turn() -> None:
    """8.3(a): the app's own TTS crosses the threshold for a moment; a person does not.

    The packaged run recorded five ``barge-in at vad 0.80`` turns from her own voice through the
    speakers (worklog 3.3, issue 2). The threshold cannot tell a blip from a word, so the driver
    holds the start until :data:`BARGE_IN_MIN_VOICED_MS` of its own clock has passed, and the
    ``speech_end`` of a shorter blip drops it.
    """
    pipeline = FakePipeline(block_speech=True)
    clock = FakeClock()
    loop = _speaking_loop(EventBus(), pipeline, open_mic=True, clock=clock)
    loop.note_playback("start")  # the playback boundary that makes her voice hearable at all

    held = await loop.dispatch(VoiceEvent(kind="speech_start", score=ECHO_BARGE_IN_THRESHOLD))
    assert (held.state, held.changed) == ("speaking", False), "the start is held, not applied"

    clock.advance(0.100)  # a 100 ms blip at 0.80: the room, not a person
    closed = await loop.dispatch(VoiceEvent(kind="speech_end"))

    assert (closed.state, closed.actions) == ("speaking", ())
    assert loop.state == "speaking"
    assert pipeline.stopped == 0, "the blip must not silence her"


async def test_a_held_barge_in_that_outlasts_the_blip_fires_exactly_once() -> None:
    """8.3(a): 400 ms at 0.95 is a person — one barge-in, and a second close adds nothing."""
    pipeline = FakePipeline(block_speech=True)
    clock = FakeClock()
    loop = _speaking_loop(EventBus(), pipeline, open_mic=True, clock=clock)

    await loop.dispatch(VoiceEvent(kind="speech_start", score=0.95))
    clock.advance(0.400)
    committed = await loop.dispatch(VoiceEvent(kind="speech_end"))

    assert (committed.state, committed.actions) == ("listening", ("cancel_turn",))
    assert pipeline.stopped == 1, "exactly one barge-in for one acoustic event"
    assert loop.state == "listening"

    again = await loop.dispatch(VoiceEvent(kind="speech_end"))
    assert again.changed is False
    assert pipeline.stopped == 1


async def test_a_sustained_barge_in_lands_on_the_drivers_clock_not_on_the_vad_close() -> None:
    """SP-3 5(b) survives the deferral: the held start fires at 240 ms, not at the VAD's EOU.

    ``speech_end`` is emitted ``SPEECH_END_SILENCE_MS`` (256 ms) after the last voiced frame and
    the EOU 700 ms after it, so waiting for either would blow the 300 ms barge-in budget the
    sub-plan measures. The driver's own clock is the confirmation; the close only drops blips.
    """
    pipeline = FakePipeline(block_speech=True)
    loop = _speaking_loop(EventBus(), pipeline, open_mic=True, clock=FakeClock())

    started = asyncio.get_running_loop().time()
    await loop.dispatch(VoiceEvent(kind="speech_start", score=0.95))
    await _await_state(loop, "listening", timeout=2.0)
    elapsed = asyncio.get_running_loop().time() - started

    assert loop.state == "listening"
    assert pipeline.stopped == 1
    assert elapsed >= BARGE_IN_MIN_VOICED_MS / 1_000.0 - 0.01
    assert elapsed <= 0.3, f"a held barge-in took {elapsed * 1000:.0f} ms"


async def test_a_held_barge_in_is_dropped_when_the_turn_ends_first() -> None:
    """A confirmation still running when she finishes must not barge in on the next turn."""
    pipeline = FakePipeline()
    loop = _speaking_loop(EventBus(), pipeline, open_mic=True, clock=FakeClock())

    await loop.dispatch(VoiceEvent(kind="speech_start", score=0.95))
    await loop.dispatch(VoiceEvent(kind="speak_done"))
    assert loop.state == "idle"

    await asyncio.sleep(BARGE_IN_MIN_VOICED_MS / 1_000.0 + 0.05)

    assert loop.state == "idle", "the stale candidate must not open a turn of its own"
    assert pipeline.stopped == 0


async def test_a_manual_listen_with_no_voiced_frames_ends_idle_without_a_turn() -> None:
    """8.3(b): ``utterance_overflow`` on an empty utterance is not a turn.

    The tray's *Listening* item opens a turn with no audio of its own; the 10 s overflow then
    closed it and STT answered "no speech recognised" — the shape behind the packaged run's 11
    failed turns (worklog 3.3, issue 3).
    """
    bus = EventBus()
    pipeline = FakePipeline()
    loop = VoiceLoop(bus, pipeline=pipeline)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            transition = await loop.dispatch(
                VoiceEvent(kind="utterance_overflow", audio=np.zeros(0, dtype=np.float32))
            )
            await asyncio.sleep(0.01)
        finally:
            await loop.stop()
        events = _drain(queue)

    assert (transition.state, transition.actions) == ("idle", ())
    assert pipeline.audio_seen == [], "an empty utterance must not reach STT"
    assert pipeline.responded == []
    assert [event.name for event in events].count(TRANSCRIPT_FINAL) == 0
    assert [event.payload["state"] for event in events if event.name == VOICE_STATE] == [
        "listening",
        "idle",
    ]


async def test_a_manual_click_and_the_open_mic_start_of_the_same_answer_run_one_turn() -> None:
    """8.3(b): both triggers of one acoustic event share the utterance that is already open.

    The packaged session transcribed and answered one question twice from one tray click
    (worklog 3.3, issue 3); the reducer already ignores a start inside ``listening``, and the
    driver's new barge-in deferral must not turn that start into a second turn either.
    """
    bus = EventBus()
    pipeline = FakePipeline()
    loop = VoiceLoop(bus, pipeline=pipeline, open_mic=True)
    utterance = np.zeros(FRAME_SAMPLES * 6, dtype=np.float32)

    with bus.subscribe() as queue:
        await loop.start()
        try:
            await loop.dispatch(VoiceEvent(kind="manual_listen"))
            await loop.dispatch(VoiceEvent(kind="speech_start", score=0.95))
            assert loop.state == "listening", "the VAD's start belongs to the open utterance"
            await loop.dispatch(VoiceEvent(kind="speech_end"))
            await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=utterance))
            await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    assert len(pipeline.responded) == 1
    assert [event.name for event in events].count(TRANSCRIPT_FINAL) == 1


def test_the_echo_and_barge_in_constants_are_pinned() -> None:
    """8.3(e): nothing in this branch retunes the numbers the measurement implicates."""
    assert ECHO_TAIL_MS == 250.0
    assert ECHO_BARGE_IN_THRESHOLD == 0.8
    assert BARGE_IN_MIN_VOICED_MS == 240.0


async def test_explicit_cancel_drops_the_turn_and_returns_to_idle() -> None:
    bus = EventBus()
    pipeline = FakePipeline(block_speech=True)
    loop = VoiceLoop(bus, pipeline=pipeline)

    await loop.start()
    try:
        await loop.dispatch(VoiceEvent(kind="manual_listen"))
        await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
        await _await_state(loop, "speaking")

        await loop.dispatch(VoiceEvent(kind="cancel"))
        cancelled = pipeline.stopped
    finally:
        await loop.stop()

    final_state: str = loop.state
    assert final_state == "idle"
    assert cancelled == 1


async def test_cancel_from_idle_is_a_no_op_that_still_reports_idle() -> None:
    loop = VoiceLoop(EventBus(), pipeline=FakePipeline())

    transition = await loop.dispatch(VoiceEvent(kind="cancel"))

    assert (transition.state, transition.changed) == ("idle", False)


async def test_without_stt_the_loop_reports_it_once_and_stays_usable() -> None:
    bus = EventBus()
    loop = VoiceLoop(bus, pipeline=UnavailableSpeechPipeline())

    with bus.subscribe() as queue:
        await loop.start()
        try:
            for _ in range(2):  # two trigger cycles must not spam the banner
                await loop.dispatch(VoiceEvent(kind="manual_listen"))
                await loop.dispatch(VoiceEvent(kind="end_of_utterance", audio=None))
                await loop.settle()
        finally:
            await loop.stop()
        events = _drain(queue)

    errors = [
        event.payload["detail"]
        for event in events
        if event.name == BACKEND_STATUS and event.payload.get("state") == "error"
    ]
    assert errors == [UnavailableSpeechPipeline.UNAVAILABLE_DETAIL]
    assert [event.name for event in events].count(TRANSCRIPT_FINAL) == 0
    final_state: str = loop.state
    assert final_state == "idle"


async def test_stop_cancels_the_driver_and_resets_the_state() -> None:
    loop = VoiceLoop(EventBus(), pipeline=FakePipeline())

    await loop.start()
    loop.submit(VoiceEvent(kind="manual_listen"))
    await asyncio.sleep(0.01)
    assert loop.state == "listening"

    await loop.stop()

    final_state: str = loop.state
    assert final_state == "idle"
    # Submitting after stop is a no-op rather than an exception (the audio thread may still
    # deliver one frame while the microphone is closing).
    loop.submit_threadsafe(VoiceEvent(kind="manual_listen"))
