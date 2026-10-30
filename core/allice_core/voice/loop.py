"""The voice state machine and the driver that gives it side effects.

The state machine itself (:class:`VoiceStateMachine`) is a pure reducer: an internal event in, a
``Transition`` (new state + actions) out. No clock, no I/O, no audio. That is what the tests
drive directly.

:class:`FrameProcessor` turns the audio path into those events: every 32 ms frame goes through
the VAD gate, and the frames between ``speech_start`` and ``end_of_utterance`` are kept as the
utterance that a later STT stage will transcribe. It also owns the **audio clock** (samples
processed, not wall-clock time), so replaying a fixture always produces the same event
timestamps — the reason the 300 ms/700 ms numbers are testable.

:class:`VoiceLoop` is the async driver: it owns the queue, performs the actions
(``run_turn``/``speak``/``cancel_turn``) and publishes ``voice.state``. Turn work runs in its own
task so that barge-in (SP-5) can cancel it while the loop keeps consuming audio events; work
that finishes reports back by *submitting an event*, never by mutating state directly — one
writer, no lock.

``IDLE → LISTEN → THINK → SPEAK → IDLE``. Entry into ``LISTEN`` has three triggers and no wake
word (R-003):

* ``manual_listen`` — the shell's global push-to-talk hotkey, the tray's *Listening* item, or
  ``POST /voice/listen``. Always honoured, in both modes;
* ``speech_start`` in ``idle`` — **open-mic mode only** (``voice.pushToTalk = false``): the VAD
  itself opens the turn, which is the hands-free behaviour the wake word used to provide. With
  push-to-talk on, the same speech produces no turn.

``LISTEN`` ends on the VAD's ``end_of_utterance`` (700 ms of silence) or the 10 s overflow guard.
VAD start/end markers inside ``listen`` are informational: a mid-sentence pause must not end the
turn, and an utterance that captured no voiced frames ends ``idle`` without a turn. ``THINK`` is STT
+ the chat turn, and ``think_failed`` (no transcript, or no STT installed yet) returns to ``idle``
instead of trapping the app in a thinking state. ``SPEAK`` is TTS playback; a ``speech_start``
there is a barge-in, but only above :data:`ECHO_BARGE_IN_THRESHOLD` — with speakers, Allice hears
herself and would otherwise cut herself off — and only once the driver has seen the utterance
outlast :data:`BARGE_IN_MIN_VOICED_MS`: her own voice crosses the threshold in blips, a person
does not.

Two guards keep the open microphone honest, and they are deliberately in different layers:

* the **barge-in threshold** is a rule of the reducer (pure, unit-tested);
* the **echo guard** needs a clock and the player's own view of the device, so it lives in the
  driver: for :data:`ECHO_TAIL_MS` after playback ends — and for the whole time the player reports
  audio is leaving the device, whatever the state — an open-mic ``speech_start`` is dropped before
  the state machine sees it. The player's boundaries are the only source, because a
  ``/voice/preview`` plays while the loop is ``idle`` and would otherwise be transcribed back as a
  user message (node 5.4); ``speak_done`` stays as the fallback for the silent pipeline. Manual
  triggers are never dropped — push-to-talk always works.

Provisional transcripts (node 3.2) ride the same seam without touching the reducer: the frame
processor turns a VAD pause into an internal ``speech_pause`` event carrying a snapshot of the
utterance so far (:class:`~allice_core.voice.stt.PartialGate` decides when), the driver
re-transcribes the newest snapshot on a worker and publishes ``transcript.partial``. Only the
*newest* snapshot is kept — no queue of overlapping windows — and every partial shares the
utterance's ``turnId`` with the ``transcript.final`` that replaces it. A partial that would land
after the utterance closed is dropped.

Latency (node 5.2) is measured on the same seams: the driver opens one
:class:`~allice_core.voice.latency.TurnStopwatch` per turn (with the wall-clock stamps the frame
processor put on the end-of-utterance event), marks the transcription and the transcript boundary
itself, and lets the speak pipeline and the player stamp the boundaries they own. When the turn
ends — ok, failed, cancelled or barged in — the record is logged once, published as
``backend.latency`` and added to the shared rolling window. Nothing above changes because of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Final, Literal, Protocol, TypeAlias

import numpy as np

from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_LATENCY,
    BACKEND_STATUS,
    TRANSCRIPT_FINAL,
    TRANSCRIPT_PARTIAL,
    VOICE_STATE,
    BackendStatus,
    LatencyStatus,
    TranscriptFinal,
    TranscriptPartial,
    VoiceLoopState,
    VoiceStatePayload,
)
from allice_core.voice.audio import FRAME_MS, Float32Array
from allice_core.voice.latency import LatencyMark, LatencyRecorder, TurnLatency
from allice_core.voice.stt import PartialGate
from allice_core.voice.vad import (
    MAX_UTTERANCE_MS,
    START_THRESHOLD,
    STOP_THRESHOLD,
    VadStream,
)

__all__ = [
    "BARGE_IN_MIN_VOICED_MS",
    "DEFAULT_PRE_ROLL_MS",
    "ECHO_BARGE_IN_THRESHOLD",
    "ECHO_TAIL_MS",
    "FrameProcessor",
    "SpeechPipeline",
    "Transition",
    "UnavailableSpeechPipeline",
    "VoiceAction",
    "VoiceEvent",
    "VoiceEventKind",
    "VoiceLoop",
    "VoiceState",
    "VoiceStateMachine",
]

logger = logging.getLogger(__name__)

VoiceState: TypeAlias = VoiceLoopState

VoiceEventKind: TypeAlias = Literal[
    "manual_listen",
    "speech_start",
    "speech_end",
    "speech_pause",
    "end_of_utterance",
    "utterance_overflow",
    "think_done",
    "think_failed",
    "speak_done",
    "cancel",
]

VoiceAction: TypeAlias = Literal["run_turn", "speak", "cancel_turn"]

#: Audio kept before ``speech_start`` so the first phoneme is not clipped.
DEFAULT_PRE_ROLL_MS: Final = 300.0

#: VAD probability a ``speech_start`` must reach to barge in while Allice is speaking. Her own
#: voice through the speakers scores lower than a person talking into the microphone.
ECHO_BARGE_IN_THRESHOLD: Final = 0.8

#: How long after playback ends an open-mic start is ignored (the room is still echoing).
ECHO_TAIL_MS: Final = 250.0

#: How long the driver's clock must see a barge-in before it may cut playback (node 8.3). The
#: packaged run's five ``barge-in at vad 0.80`` turns were Allice's own TTS crossing the threshold
#: through the speakers (worklog 3.3, issue 2): a blip is the room, an utterance is a person. This
#: is the driver's own clock, not the VAD's — nothing here retunes :data:`ECHO_BARGE_IN_THRESHOLD`.
BARGE_IN_MIN_VOICED_MS: Final = 240.0

#: Events that close an utterance, so a held barge-in is decided when one of them arrives.
_CLOSE_KINDS: Final = ("speech_end", "end_of_utterance", "utterance_overflow")


@dataclass(slots=True)
class VoiceEvent:
    """An internal loop event. Never published to the bus as-is.

    ``score`` carries the VAD probability on ``speech_start`` (it is what makes the echo
    threshold testable); ``audio`` is the closed utterance on ``end_of_utterance``, and the
    snapshot of the growing utterance on ``speech_pause``.

    ``created_at``/``voiced_at`` are *wall-clock* stamps the frame processor puts on the event
    that closes an utterance (node 5.2): the instant the end-of-utterance decision was made and
    the instant the last voiced frame was seen. They exist so the latency record can measure the
    700 ms end-of-utterance wait instead of assuming it — the audio clock (``timestamp_ms``)
    cannot say how long the *user* waited.
    """

    kind: VoiceEventKind
    timestamp_ms: float = 0.0
    score: float = 0.0
    audio: Float32Array | None = None
    detail: str | None = None
    created_at: float | None = None
    voiced_at: float | None = None


@dataclass(frozen=True, slots=True)
class Transition:
    """The state after an event and the side effects it requires."""

    state: VoiceState
    actions: tuple[VoiceAction, ...] = ()
    changed: bool = False


class VoiceStateMachine:
    """``IDLE → LISTEN → THINK → SPEAK → IDLE``, as a pure reducer.

    ``open_mic`` mirrors ``voice.pushToTalk`` inverted: with it on, a ``speech_start`` in
    ``idle`` opens a turn by itself; with it off only the shell's manual trigger does.
    """

    def __init__(self, *, open_mic: bool = False) -> None:
        self._state: VoiceState = "idle"
        self._open_mic = open_mic

    @property
    def state(self) -> VoiceState:
        """Current conversational state."""
        return self._state

    @property
    def open_mic(self) -> bool:
        """Whether VAD speech alone may start a turn."""
        return self._open_mic

    def set_open_mic(self, open_mic: bool) -> None:
        """Apply a ``voice.pushToTalk`` change without restarting anything."""
        self._open_mic = open_mic

    def reset(self) -> None:
        """Return to ``idle`` without emitting transitions (shutdown / voice disabled)."""
        self._state = "idle"

    def handle(self, event: VoiceEvent) -> Transition:
        """Apply one event and report the resulting state and actions."""
        state = self._state
        kind = event.kind

        if kind == "cancel":
            return self._move("idle", ("cancel_turn",))

        if state == "idle":
            if kind == "manual_listen":
                return self._move("listening")
            if kind == "speech_start" and self._open_mic:
                return self._move("listening")
            return Transition(state=state)

        if state == "listening":
            if kind in ("end_of_utterance", "utterance_overflow"):
                if event.audio is not None and event.audio.size == 0:
                    # Node 8.3(b): a manual trigger that captured no voiced frames is not a turn.
                    # The 10 s overflow used to run the turn anyway, and STT answered "no speech
                    # recognised" — an empty utterance is the room, not a question, so it ends
                    # idle without a run_turn, a transcript or a failed latency record.
                    return self._move("idle")
                return self._move("thinking", ("run_turn",))
            # speech_start/speech_end inside an utterance, and a repeated trigger, are noise:
            # the utterance is closed by the VAD's EOU, not by a pause.
            return Transition(state=state)

        if state == "thinking":
            if kind == "think_done":
                return self._move("speaking", ("speak",))
            if kind == "think_failed":
                return self._move("idle")
            return Transition(state=state)

        # state == "speaking"
        if kind == "speak_done":
            return self._move("idle")
        if kind == "speech_start" and event.score >= ECHO_BARGE_IN_THRESHOLD:
            # Barge-in: stop talking and take the new utterance (SP-5 fills in the audio drain).
            return self._move("listening", ("cancel_turn",))
        return Transition(state=state)

    def _move(self, state: VoiceState, actions: tuple[VoiceAction, ...] = ()) -> Transition:
        changed = state != self._state
        self._state = state
        return Transition(state=state, actions=actions, changed=changed)


class FrameProcessor:
    """Frame → events: VAD and utterance capture, all on the audio clock."""

    def __init__(
        self,
        *,
        vad: VadStream,
        pre_roll_ms: float = DEFAULT_PRE_ROLL_MS,
        max_utterance_ms: float = MAX_UTTERANCE_MS,
        partial_gate: PartialGate | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if pre_roll_ms < 0:
            raise ValueError("pre_roll_ms must not be negative")
        self._vad = vad
        self._clock = clock
        self._now_ms = 0.0
        self._pre_roll_frames = max(1, math.ceil(pre_roll_ms / FRAME_MS))
        self._max_frames = max(1, math.ceil(max_utterance_ms / FRAME_MS)) + self._pre_roll_frames
        self._pre_roll: deque[Float32Array] = deque(maxlen=self._pre_roll_frames)
        self._utterance: list[Float32Array] = []
        self._utterance_active = False
        self._trailing_silence = 0
        self._partials = partial_gate if partial_gate is not None else PartialGate()
        #: Wall clock of the last voiced frame — the anchor ``eou_ms``/``total_ms`` measure from.
        self._last_voiced_at: float | None = None

    @property
    def now_ms(self) -> float:
        """Audio clock in milliseconds, advanced one frame per :meth:`process`."""
        return self._now_ms

    @property
    def in_speech(self) -> bool:
        """True while the VAD believes the utterance is still open."""
        return self._vad.gate.in_speech

    @property
    def utterance_active(self) -> bool:
        """True while frames are being collected for the current utterance."""
        return self._utterance_active

    @property
    def partials(self) -> PartialGate:
        """The partial-transcript rule in use (exposed for diagnostics and tests)."""
        return self._partials

    def reset(self) -> None:
        """Drop the utterance, the pre-roll, the audio clock and the model state."""
        self._vad.reset()
        self._pre_roll.clear()
        self._utterance.clear()
        self._utterance_active = False
        self._trailing_silence = 0
        self._partials.reset()
        self._last_voiced_at = None
        self._now_ms = 0.0

    def process(self, frame: Float32Array) -> tuple[VoiceEvent, ...]:
        """Advance the clock and return every event this frame produced."""
        self._now_ms += FRAME_MS
        probability, signals = self._vad.push(frame, timestamp_ms=self._now_ms)
        events: list[VoiceEvent] = []

        if probability >= START_THRESHOLD:
            self._last_voiced_at = self._clock()

        if self._utterance_active:
            self._utterance.append(frame)
            if probability < STOP_THRESHOLD:
                self._trailing_silence += 1
            else:
                self._trailing_silence = 0
            if len(self._utterance) > self._max_frames:
                # Defensive cap: the VAD's 10 s overflow should have closed this already.
                del self._utterance[: len(self._utterance) - self._max_frames]
        else:
            self._pre_roll.append(frame)

        for signal in signals:
            if signal.kind == "speech_start":
                if not self._utterance_active:
                    self._utterance_active = True
                    self._utterance = list(self._pre_roll)
                    self._pre_roll.clear()
                    self._trailing_silence = 0
                events.append(
                    VoiceEvent(
                        kind="speech_start",
                        timestamp_ms=signal.timestamp_ms,
                        score=signal.probability,
                    )
                )
            elif signal.kind == "speech_end":
                events.append(VoiceEvent(kind="speech_end", timestamp_ms=signal.timestamp_ms))
            else:
                self._utterance_active = False
                audio = self._take_utterance()
                events.append(
                    VoiceEvent(
                        kind=signal.kind,
                        timestamp_ms=signal.timestamp_ms,
                        score=signal.probability,
                        audio=audio,
                        created_at=self._clock(),
                        voiced_at=self._last_voiced_at,
                    )
                )
                self._last_voiced_at = None

        # Checked after the signals so a frame that closes the utterance never also asks for a
        # provisional transcription: the end_of_utterance event owns that audio.
        if self._utterance_active and self._partials.observe(
            timestamp_ms=self._now_ms, silence_ms=self._vad.gate.silence_ms
        ):
            events.append(
                VoiceEvent(
                    kind="speech_pause",
                    timestamp_ms=self._now_ms,
                    audio=self._snapshot(),
                )
            )

        return tuple(events)

    def _snapshot(self) -> Float32Array:
        """Copy of the utterance so far (a fresh array, so the caller can keep it)."""
        if not self._utterance:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(self._utterance)

    def _take_utterance(self) -> Float32Array:
        """Close the utterance, trimming the trailing silence the EOU timer waited out."""
        frames = self._utterance
        self._utterance = []
        self._pre_roll.clear()
        drop = min(self._trailing_silence, max(0, len(frames) - 1))
        self._trailing_silence = 0
        if drop:
            frames = frames[:-drop]
        if not frames:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(frames)


class SpeechPipeline(Protocol):
    """The STT/TTS seam.

    :class:`~allice_core.voice.stt.SttSpeechPipeline` fills in the recognition half (3.1/3.2) and
    leaves playback to nodes 4.1/4.2; :class:`UnavailableSpeechPipeline` keeps the loop honest
    when there is no model at all — it says so instead of pretending to have heard something.
    """

    @property
    def available(self) -> bool:
        """Whether transcription/playback can run at all."""
        ...

    async def transcribe(self, audio: Float32Array) -> str | None:
        """Transcribe one utterance synchronously from the loop's point of view."""
        ...

    async def transcribe_partial(self, audio: Float32Array) -> str | None:
        """Transcribe the utterance so far, for ``transcript.partial`` (best effort)."""
        ...

    async def respond(self, text: str, turn_id: str) -> None:
        """Run the chat turn; reply deltas are already on the bus for TTS to consume."""
        ...

    async def speak(self, turn_id: str) -> None:
        """Resolve when playback of ``turn_id`` has drained."""
        ...

    async def stop_speaking(self) -> None:
        """Stop playback immediately and drop queued audio (barge-in)."""
        ...


class UnavailableSpeechPipeline:
    """The honest no-op pipeline: no STT/TTS in this sub-plan yet."""

    UNAVAILABLE_DETAIL: Final = (
        "voice: speech recognition is not installed yet, so a spoken turn cannot be answered"
    )

    @property
    def available(self) -> bool:
        return False

    async def transcribe(self, audio: Float32Array) -> str | None:
        return None

    async def transcribe_partial(self, audio: Float32Array) -> str | None:
        return None

    async def respond(self, text: str, turn_id: str) -> None:
        return None

    async def speak(self, turn_id: str) -> None:
        return None

    async def stop_speaking(self) -> None:
        return None


@dataclass(slots=True)
class _Tasks:
    """The cancellable work of the current turn (kept together for barge-in)."""

    turn: asyncio.Task[None] | None = None
    speak: asyncio.Task[None] | None = None
    partial: asyncio.Task[None] | None = None
    reported_unavailable: bool = field(default=False)


class VoiceLoop:
    """Async driver: consumes events, applies the state machine, performs the actions."""

    def __init__(
        self,
        bus: EventBus,
        *,
        pipeline: SpeechPipeline | None = None,
        machine: VoiceStateMachine | None = None,
        open_mic: bool = False,
        clock: Callable[[], float] = time.monotonic,
        on_state: Callable[[VoiceState], None] | None = None,
        queue_size: int = 256,
        latency: LatencyRecorder | None = None,
    ) -> None:
        self._bus = bus
        self._pipeline: SpeechPipeline = pipeline or UnavailableSpeechPipeline()
        self._machine = machine or VoiceStateMachine(open_mic=open_mic)
        self._open_mic = open_mic
        self._clock = clock
        self._on_state = on_state
        self._queue: asyncio.Queue[VoiceEvent] = asyncio.Queue(maxsize=queue_size)
        # Serialises ``dispatch``: the driver task and ``POST /voice/listen`` can both apply an
        # event, and the state machine must stay single-writer.
        self._dispatch_lock = asyncio.Lock()
        self._tasks = _Tasks()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._driver: asyncio.Task[None] | None = None
        self._turn_id: str | None = None
        self._speak_ended_at: float | None = None
        # Playback boundaries reported by the player (node 5.4): a turn's SPEAK and every preview
        # share them, which is what makes the echo guard independent of the state machine.
        self._playback_active = False
        self._playback_ended_at: float | None = None
        # One id per utterance: partials and the final carry it, so a surface can replace the
        # provisional text instead of appending to it.
        self._utterance_id: str | None = None
        # Single slot, newest wins: never a queue of overlapping windows.
        self._partial_pending: VoiceEvent | None = None
        self._partial_text: str | None = None
        # Node 5.2: one stopwatch per turn, shared with the speak pipeline and the player.
        self._latency: LatencyRecorder = latency if latency is not None else LatencyRecorder()
        self._latency_turn_id: str | None = None
        # Node 8.3(a): a barge-in candidate from the VAD and the instant the driver saw it. The
        # start does not reach the reducer until the utterance has outlasted
        # :data:`BARGE_IN_MIN_VOICED_MS` on this clock — a blip is the room, an utterance is a
        # person — and the timer is what keeps a real barge-in inside SP-3's 300 ms budget.
        self._pending_barge_in: tuple[VoiceEvent, float] | None = None
        self._barge_in_timer: asyncio.TimerHandle | None = None

    @property
    def state(self) -> VoiceState:
        """Current conversational state."""
        return self._machine.state

    @property
    def pipeline(self) -> SpeechPipeline:
        """The STT/TTS seam in use."""
        return self._pipeline

    @property
    def open_mic(self) -> bool:
        """Whether VAD speech alone may start a turn."""
        return self._open_mic

    def set_open_mic(self, open_mic: bool) -> None:
        """Apply ``voice.pushToTalk`` (inverted) without restarting the loop."""
        self._open_mic = open_mic
        self._machine.set_open_mic(open_mic)

    def note_playback(self, kind: str) -> None:
        """Record that the player started or ended audio on the device (node 5.4).

        The player calls this for **every** playback path — a turn's ``SPEAK`` and a
        ``/voice/preview``, which the state machine never sees — so the echo guard no longer has to
        infer "she is talking" from the state. ``"end"`` starts the :data:`ECHO_TAIL_MS` window; it
        is a timestamp, never a mute: a user speaking after the tail is heard normally.
        """
        if kind == "start":
            self._playback_active = True
            return
        self._playback_active = False
        self._playback_ended_at = self._clock()

    async def start(self) -> None:
        """Start the driver task. Idempotent."""
        if self._driver is not None:
            return
        self._loop = asyncio.get_running_loop()
        self._driver = asyncio.create_task(self._run(), name="allice-voice-loop")

    async def stop(self) -> None:
        """Cancel the driver and any in-flight turn work."""
        driver = self._driver
        self._driver = None
        if driver is not None:
            driver.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await driver
        await self._cancel_work()
        for record in self._latency.finish_all(status="cancelled", detail="voice stopped"):
            await self._report_latency(record)
        self._latency_turn_id = None
        self._machine.reset()
        self._utterance_id = None
        self._clear_barge_in("the loop stopped")
        self._loop = None

    def submit(self, event: VoiceEvent) -> None:
        """Queue an event from the event loop, making room if a burst fills the queue."""
        self._put(event)

    def submit_threadsafe(self, event: VoiceEvent) -> None:
        """Queue an event from the audio thread (drops the event if the loop is gone)."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        loop.call_soon_threadsafe(self._put, event)

    def _put(self, event: VoiceEvent) -> None:
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            # Control events matter more than the one they replace: keep the pipeline moving.
            with contextlib.suppress(asyncio.QueueEmpty):
                self._queue.get_nowait()
            self._queue.put_nowait(event)

    async def dispatch(self, event: VoiceEvent) -> Transition:
        """Apply one event and run its actions (also the single-step API used by tests)."""
        async with self._dispatch_lock:
            return await self._dispatch_locked(event)

    async def _dispatch_locked(self, event: VoiceEvent) -> Transition:
        if self._is_echo(event):
            # Self-hearing right after playback: drop it before the machine can start a turn.
            return Transition(state=self._machine.state)

        if self._defer_barge_in(event):
            # Heard while she is speaking: held until the utterance proves it is not a blip.
            return Transition(state=self._machine.state)

        if self._pending_barge_in is not None and event.kind in _CLOSE_KINDS:
            return await self._resolve_barge_in(event)

        return await self._apply_locked(event)

    async def _apply_locked(self, event: VoiceEvent) -> Transition:
        transition = self._machine.handle(event)
        if transition.state != "speaking":
            # The turn is over (ok, failed, cancelled or barged in): a candidate that was still
            # being confirmed can no longer cut anything, so it is dropped, not replayed later.
            self._clear_barge_in("the turn ended first")
        if event.kind == "speak_done":
            self._speak_ended_at = self._clock()
        if transition.changed and transition.state == "listening":
            self._utterance_id = uuid.uuid4().hex
            self._partial_text = None
        if "cancel_turn" in transition.actions:
            await self._cancel_work()
        if "run_turn" in transition.actions:
            # Resolved here, while the utterance id is still unambiguous: the turn task may run
            # long after this dispatch returns.
            turn_id = self._utterance_id or uuid.uuid4().hex
            # The turn's own stopwatch opens with the VAD's stamps, so ``eou_ms`` measures the
            # end-of-utterance wait the user actually had instead of the configured 700 ms.
            self._latency.begin(
                turn_id,
                voiced_at=event.voiced_at,
                decided_at=event.created_at,
            )
            self._latency_turn_id = turn_id
            self._tasks.turn = asyncio.create_task(
                self._run_turn(event, turn_id), name="allice-voice-turn"
            )
        if "speak" in transition.actions:
            self._tasks.speak = asyncio.create_task(self._speak(), name="allice-voice-speak")
        if event.kind == "speech_pause":
            self._queue_partial(event)
        if transition.changed and transition.state != "listening":
            # The utterance closed (or the turn was cancelled): nothing provisional may land
            # after this point, the final transcript owns the turn.
            await self._stop_partials()
        await self._finish_latency(event, transition)
        if transition.changed:
            if self._on_state is not None:
                self._on_state(transition.state)
            await self._publish_state(transition.state)
        return transition

    def _is_echo(self, event: VoiceEvent) -> bool:
        """Whether an open-mic ``speech_start`` is Allice's own voice, not the user's.

        Three rules, in order:

        * the while-speaking case belongs to the reducer's :data:`ECHO_BARGE_IN_THRESHOLD` rule, so
          it is never dropped here — a person above the threshold still barges in, and since node
          8.3(a) the driver holds that start for :data:`BARGE_IN_MIN_VOICED_MS` instead of dropping
          it, so a blip of her own voice is not a barge-in either;
        * playback that is *active* in any other state is her voice: ``/voice/preview`` plays while
          the loop is ``idle``, and the 6.2 run turned two previews into user turns because the old
          guard only looked at ``SPEAK`` (node 5.4);
        * playback that *just ended* echoes for :data:`ECHO_TAIL_MS` on the injected clock. The
          silent pipeline (no Kokoro graph) never reports playback through the player, so the
          ``speak_done`` timestamp stays as its fallback.

        A manual trigger is never echo. The tail is a bounded window, not a mute: a user who starts
        speaking after it is heard normally.
        """
        if event.kind != "speech_start" or not self._open_mic:
            return False
        if self._machine.state == "speaking":
            return False
        if self._playback_active:
            return True
        ended = self._playback_ended_at
        if ended is None:
            ended = self._speak_ended_at
        elif self._speak_ended_at is not None:
            ended = max(ended, self._speak_ended_at)
        if ended is None:
            return False
        return self._clock() - ended < ECHO_TAIL_MS / 1_000.0

    # ------------------------------------------------------------- barge-in confirmation (8.3)

    def _defer_barge_in(self, event: VoiceEvent) -> bool:
        """Hold a start that would barge in, until the driver's clock confirms it (node 8.3a).

        The reducer's rule (:data:`ECHO_BARGE_IN_THRESHOLD` while ``speaking``) is untouched: the
        driver simply refuses to *deliver* the start yet. ``speaking`` **is** "playback is active"
        for this guard — the player's ``note_playback`` boundary is what the echo rules above use,
        and depending on it here would make the guard race the player's own reporting.

        Returns:
            Whether the event was held (it must not reach the reducer on this dispatch).
        """
        if event.kind != "speech_start" or self._machine.state != "speaking":
            return False
        if event.score < ECHO_BARGE_IN_THRESHOLD:
            return False
        if self._pending_barge_in is not None:
            # One candidate per utterance: the VAD cannot emit two starts without a close, so a
            # second one is a duplicate of the first, not a new utterance.
            return True
        self._pending_barge_in = (event, self._clock())
        self._arm_barge_in_timer()
        return True

    async def _resolve_barge_in(self, event: VoiceEvent) -> Transition:
        """Decide a held start when its utterance closes (8.3a): commit it, or drop the blip."""
        pending = self._pending_barge_in
        if pending is None:  # pragma: no cover - the caller checks the slot
            return await self._apply_locked(event)
        start, stamp = pending
        if (self._clock() - stamp) * 1_000.0 < BARGE_IN_MIN_VOICED_MS:
            self._clear_barge_in("the utterance was a blip")
            return Transition(state=self._machine.state)
        self._clear_barge_in("the utterance outlasted a blip")
        transition = await self._apply_locked(start)
        if event.kind != "speech_end":
            # The close carries the utterance this barge-in opened (a stream that closes straight
            # into EOU/overflow): it still runs its turn, once, on that one event.
            await self._apply_locked(event)
        return transition

    def _arm_barge_in_timer(self) -> None:
        """Schedule the confirmation, so a real barge-in never waits for the VAD's EOU (SP-3 5b)."""
        delay = BARGE_IN_MIN_VOICED_MS / 1_000.0
        self._barge_in_timer = asyncio.get_running_loop().call_later(
            delay, self._on_barge_in_timeout
        )

    def _on_barge_in_timeout(self) -> None:
        """The held utterance outlived a blip: confirm it on the driver's clock."""
        self._barge_in_timer = None
        if self._pending_barge_in is None:
            return
        try:
            asyncio.get_running_loop().create_task(
                self._commit_barge_in(), name="allice-voice-barge-in"
            )
        except RuntimeError:  # pragma: no cover - the loop is closing under us
            self._clear_barge_in("the loop closed")

    async def _commit_barge_in(self) -> None:
        """Deliver a held start the clock has confirmed (never the close, when it never comes)."""
        try:
            async with self._dispatch_lock:
                pending = self._pending_barge_in
                if pending is None or self._machine.state != "speaking":
                    self._clear_barge_in("the turn ended first")
                    return
                start, stamp = pending
                self._clear_barge_in("confirmed by the clock")
                logger.debug(
                    "voice: barge-in confirmed after %.0f ms of speech",
                    (self._clock() - stamp) * 1_000,
                )
                await self._apply_locked(start)
        except Exception:  # the confirm task has no caller to raise to
            logger.exception("voice: the barge-in confirmation failed")

    def _clear_barge_in(self, reason: str) -> None:
        """Forget the held start and its timer (already applied, dropped, or out of scope)."""
        if self._pending_barge_in is not None:
            logger.debug("voice: the barge-in candidate was dropped (%s)", reason)
        self._pending_barge_in = None
        timer = self._barge_in_timer
        self._barge_in_timer = None
        if timer is not None:
            timer.cancel()

    # ------------------------------------------------------------------ latency (node 5.2)

    def _mark_latency(self, turn_id: str, mark: LatencyMark) -> None:
        """Stamp one boundary of the turn (a no-op once the turn has been recorded)."""
        self._latency.mark(turn_id, mark)

    async def _finish_latency(self, event: VoiceEvent, transition: Transition) -> None:
        """Close the open turn's stopwatch if this event ended it, and report the record.

        Every exit from a turn lands here exactly once — ``speak_done`` (the reply played out),
        ``think_failed`` (nothing to say), ``cancel`` (the shell dropped it) and the
        ``speech_start`` that barges in — so a turn cannot leave a half-open stopwatch behind, and
        the status says which of the four happened instead of hiding an interrupted turn from the
        series.
        """
        turn_id = self._latency_turn_id
        if turn_id is None:
            return
        outcome = self._latency_outcome(event, transition)
        if outcome is None:
            return
        status, detail = outcome
        self._latency_turn_id = None
        record = self._latency.finish(turn_id, status=status, detail=detail)
        if record is not None:
            await self._report_latency(record)

    def _latency_outcome(
        self, event: VoiceEvent, transition: Transition
    ) -> tuple[LatencyStatus, str | None] | None:
        """How this event ends the turn, or ``None`` while the turn is still running."""
        if event.kind == "speak_done":
            return "ok", None
        if event.kind == "think_failed":
            return "failed", event.detail or "the turn produced no reply"
        if event.kind == "cancel":
            return "cancelled", "cancelled before the reply finished"
        if event.kind == "speech_start" and "cancel_turn" in transition.actions:
            return "barged-in", f"barge-in at vad {event.score:.2f}"
        return None

    async def _report_latency(self, record: TurnLatency) -> None:
        """Log the turn's marks once and publish the same payload as ``backend.latency``."""
        logger.info("voice turn %s latency: %s", record.turn_id, record.describe())
        await self._bus.publish(BACKEND_LATENCY, record.payload())

    async def settle(self, timeout: float = 5.0) -> None:
        """Wait until the queue is drained and no turn/playback task is running.

        Used by the tests and by shutdown. A turn finishes by *submitting* an event, so "done"
        means the queue is empty again, not just that the task ended. A barge-in held for its
        :data:`BARGE_IN_MIN_VOICED_MS` is work in flight too: settling before it is decided would
        hide the very turn the confirmation produces.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if (
                self._queue.empty()
                and not self._active()
                and self._pending_barge_in is None
                and self._barge_in_timer is None
            ):
                return
            await asyncio.sleep(0.005)
        raise TimeoutError("the voice loop did not settle")

    def _active(self) -> list[asyncio.Task[None]]:
        return [
            task
            for task in (self._tasks.turn, self._tasks.speak, self._tasks.partial)
            if task is not None and not task.done()
        ]

    async def _run(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                await self.dispatch(event)
            except Exception:  # pragma: no cover - the driver must survive a bad action
                logger.exception("voice loop failed to handle %s", event.kind)

    def _queue_partial(self, event: VoiceEvent) -> None:
        """Keep only the newest snapshot of the open utterance and transcribe it in the back.

        Coalescing is what keeps the GPU from building a backlog: a slow pass is not allowed to
        delay the next one, it is replaced by it.
        """
        if not self._pipeline.available:
            return
        if self._machine.state != "listening" or self._utterance_id is None:
            return
        if event.audio is None or event.audio.size == 0:
            return
        self._partial_pending = event
        task = self._tasks.partial
        if task is None or task.done():
            self._tasks.partial = asyncio.create_task(
                self._drain_partials(), name="allice-voice-partial"
            )

    async def _drain_partials(self) -> None:
        """Transcribe pending snapshots until the slot is empty (one at a time, newest wins)."""
        try:
            while (pending := self._partial_pending) is not None:
                self._partial_pending = None
                audio = pending.audio
                if audio is None:
                    continue
                try:
                    text = await self._pipeline.transcribe_partial(audio)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("partial transcription failed: %s", exc)
                    continue
                await self._publish_partial(text)
        finally:
            self._tasks.partial = None

    async def _publish_partial(self, text: str | None) -> None:
        """Publish a provisional transcript, unless the utterance already closed."""
        if text is None or not text.strip():
            return
        turn_id = self._utterance_id
        if turn_id is None or self._machine.state != "listening":
            # The final transcript owns the turn by now; a stale partial would only flicker.
            return
        cleaned = text.strip()
        if cleaned == self._partial_text:
            return
        self._partial_text = cleaned
        await self._bus.publish(TRANSCRIPT_PARTIAL, TranscriptPartial(turnId=turn_id, text=cleaned))

    async def _stop_partials(self) -> None:
        """Drop the pending snapshot and cancel a transcription in flight."""
        self._partial_pending = None
        self._partial_text = None
        task = self._tasks.partial
        self._tasks.partial = None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _run_turn(self, event: VoiceEvent, turn_id: str) -> None:
        """THINK: transcribe the utterance, then let the agent answer."""
        if not self._pipeline.available:
            if not self._tasks.reported_unavailable:
                self._tasks.reported_unavailable = True
                await self._bus.publish(
                    BACKEND_STATUS,
                    BackendStatus(
                        state="error",
                        detail=UnavailableSpeechPipeline.UNAVAILABLE_DETAIL,
                    ),
                )
            self.submit(VoiceEvent(kind="think_failed"))
            return

        audio = event.audio if event.audio is not None else np.zeros(0, dtype=np.float32)
        try:
            text = await self._pipeline.transcribe(audio)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._mark_latency(turn_id, "stt_done")
            logger.warning("transcription failed: %s", exc)
            await self._bus.publish(
                BACKEND_STATUS,
                BackendStatus(state="error", detail=f"voice: transcription failed ({exc})"),
            )
            self.submit(VoiceEvent(kind="think_failed", detail=str(exc)))
            return
        self._mark_latency(turn_id, "stt_done")

        if text is None or not text.strip():
            self.submit(VoiceEvent(kind="think_failed", detail="no speech recognised"))
            return

        self._turn_id = turn_id
        await self._bus.publish(TRANSCRIPT_FINAL, TranscriptFinal(turnId=turn_id, text=text))
        # ``transcript.final`` is the anchor both ``llm_first_ms`` and ``tts_first_ms`` count from.
        self._mark_latency(turn_id, "final")
        try:
            await self._pipeline.respond(text, turn_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("voice turn %s failed: %s", turn_id, exc)
            await self._bus.publish(
                BACKEND_STATUS,
                BackendStatus(state="error", detail=f"voice: the turn failed ({exc})"),
            )
            self.submit(VoiceEvent(kind="think_failed", detail=str(exc)))
            return

        self.submit(VoiceEvent(kind="think_done"))

    async def _speak(self) -> None:
        """SPEAK: wait for playback to drain, then hand the state machine back its turn."""
        try:
            await self._pipeline.speak(self._turn_id or "")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("speech playback failed: %s", exc)
        self.submit(VoiceEvent(kind="speak_done"))

    async def _cancel_work(self) -> None:
        """Drop the turn in flight: silence first, then the bookkeeping.

        The device queue is aborted *before* the tasks are awaited, because barge-in is measured
        from speech onset to silence (~300 ms) and a task that takes its time to unwind must not
        keep the speakers busy. Playback cancellation is the pipeline's job
        (:meth:`SpeechPipeline.stop_speaking`), which also cancels the chat turn it owns.
        """
        self._partial_pending = None
        self._partial_text = None
        tasks = [
            task
            for task in (self._tasks.turn, self._tasks.speak, self._tasks.partial)
            if task is not None
        ]
        self._tasks.turn = None
        self._tasks.speak = None
        self._tasks.partial = None
        await self._pipeline.stop_speaking()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _publish_state(self, state: VoiceState) -> None:
        await self._bus.publish(VOICE_STATE, VoiceStatePayload(state=state, detail=""))
