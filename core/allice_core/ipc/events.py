"""The wire contract of the ``GET /events`` SSE stream.

Every event is a JSON object on the wire and carries its own ``event`` discriminator as well
as the SSE ``event:`` field, so both a named listener (``addEventListener("reply.delta")``)
and a plain ``onmessage`` consumer can dispatch on the same payload.

Event catalogue (``transcript.*``, ``tts.*`` and ``voice.state`` belong to the voice sub-plan;
they are declared here because the bus contract is shared, and the payload shapes land with the
nodes that produce them):

``reply.start``      ``{turnId, model}`` — the resolved model id, for the message footer
``reply.delta``      ``{turnId, text}`` — display text only, never a mood tag
``reply.done``       ``{turnId}`` — the turn produced all of its text
``reply.mood``       ``{turnId, mood, intensity}`` — published *after* ``reply.done``
``reply.error``      ``{turnId, detail}`` — user-visible failure for that turn
``backend.status``   ``{state, detail}`` — ``loading``, ``ready`` or ``error``
``transcript.partial`` ``{turnId, text}`` — provisional text for the open utterance; repeats, and
                     is replaced by the ``transcript.final`` that carries the same ``turnId``
``transcript.final`` ``{turnId, text}`` — the recognised utterance (SP-3, node 3.1)
``voice.state``      ``{state, detail}`` — ``idle``/``listening``/``thinking``/``speaking``
``tts.start``        ``{turnId, voice, sampleRate}`` — playback of a turn's first audio began
``tts.chunk``        ``{turnId, index, durationMs}`` — a chunk was handed to the playback queue
``tts.rms``          ``{turnId, value, t}`` — played amplitude, 0..1, at ~20 Hz (``t`` = seconds)
``tts.end``          ``{turnId, detail}`` — playback drained, or ended early (barge-in/failure)
``backend.latency``  ``{turnId, status, eou_ms, stt_ms, llm_first_ms, tts_first_ms, total_ms, …}`` —
                     the measured cost of one spoken turn: published exactly once per turn, with
                     the same payload ``GET /voice/latency`` keeps in its rolling window
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, NotRequired, TypeAlias, TypedDict

__all__ = [
    "BACKEND_LATENCY",
    "BACKEND_STATUS",
    "EVENT_NAMES",
    "REPLY_DELTA",
    "REPLY_DONE",
    "REPLY_ERROR",
    "REPLY_MOOD",
    "REPLY_START",
    "TRANSCRIPT_FINAL",
    "TRANSCRIPT_PARTIAL",
    "TTS_CHUNK",
    "TTS_END",
    "TTS_RMS",
    "TTS_START",
    "VOICE_STATE",
    "BackendLatency",
    "BackendState",
    "BackendStatus",
    "Event",
    "LatencyMetricName",
    "LatencyStatus",
    "ReplyDelta",
    "ReplyDone",
    "ReplyError",
    "ReplyMood",
    "ReplyStart",
    "TranscriptFinal",
    "TranscriptPartial",
    "TtsChunk",
    "TtsEnd",
    "TtsRms",
    "TtsStart",
    "VoiceLoopState",
    "VoiceStatePayload",
    "encode_sse",
]

REPLY_START: Final = "reply.start"
REPLY_DELTA: Final = "reply.delta"
REPLY_DONE: Final = "reply.done"
REPLY_MOOD: Final = "reply.mood"
REPLY_ERROR: Final = "reply.error"
BACKEND_STATUS: Final = "backend.status"
#: One measured turn (node 5.2). Additive: consumers that do not know it ignore it.
BACKEND_LATENCY: Final = "backend.latency"

#: Reserved by the voice sub-plan: SP-3 produces ``transcript.partial``/``transcript.final``,
#: SP-4 produces the TTS audio events.
TRANSCRIPT_PARTIAL: Final = "transcript.partial"
TRANSCRIPT_FINAL: Final = "transcript.final"
TTS_START: Final = "tts.start"
TTS_CHUNK: Final = "tts.chunk"
TTS_END: Final = "tts.end"
TTS_RMS: Final = "tts.rms"
VOICE_STATE: Final = "voice.state"

EVENT_NAMES: Final[tuple[str, ...]] = (
    REPLY_START,
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_MOOD,
    REPLY_ERROR,
    BACKEND_STATUS,
    TRANSCRIPT_PARTIAL,
    TRANSCRIPT_FINAL,
    TTS_START,
    TTS_CHUNK,
    TTS_END,
    TTS_RMS,
    VOICE_STATE,
    BACKEND_LATENCY,
)

#: ``loading`` is used while a model warms up in the background (voice models at boot).
BackendState: TypeAlias = Literal["loading", "ready", "error"]

#: The conversational state of the voice loop.
VoiceLoopState: TypeAlias = Literal["idle", "listening", "thinking", "speaking"]

#: How a recorded turn ended. Only ``ok`` turns contribute to the rolling percentiles; the other
#: three are kept in the window (and in the log) so an interrupted turn is visible rather than
#: silently missing.
LatencyStatus: TypeAlias = Literal["ok", "failed", "cancelled", "barged-in"]

#: The per-turn measurements the latency record carries. The first five are the ones the sub-plan
#: names; ``tts_synth_ms`` and ``playback_start_ms`` split ``tts_first_ms`` into "the model
#: produced audio" and "the device started playing it", which is where a regression would hide.
LatencyMetricName: TypeAlias = Literal[
    "eou_ms",
    "stt_ms",
    "llm_first_ms",
    "tts_first_ms",
    "total_ms",
    "tts_synth_ms",
    "playback_start_ms",
]


class ReplyStart(TypedDict):
    """A turn started; ``model`` is the bare id actually routed to."""

    turnId: str
    model: str


class ReplyDelta(TypedDict):
    """A chunk of display text. Mood tags are already stripped."""

    turnId: str
    text: str


class ReplyDone(TypedDict):
    """The turn finished producing text."""

    turnId: str


class ReplyMood(TypedDict):
    """The reply's resolved mood, published after :class:`ReplyDone`."""

    turnId: str
    mood: str
    intensity: float


class ReplyError(TypedDict):
    """A turn failed; ``detail`` is safe to show in an error bubble."""

    turnId: str
    detail: str


class BackendStatus(TypedDict):
    """Process-level state shown by the connection chip."""

    state: BackendState
    detail: str


class BackendLatency(TypedDict):
    """The measured cost of one spoken turn (node 5.2), published once per turn.

    All marks are milliseconds and come from the same monotonic clock the loop uses. ``eou_ms``
    counts from the last voiced frame to the VAD's end-of-utterance decision (the 700 ms silence
    threshold is part of the user-visible budget, not an accounting convenience); ``stt_ms`` from
    that decision to the transcription; ``llm_first_ms`` from ``transcript.final`` to the first
    ``reply.delta``; ``tts_first_ms`` from ``transcript.final`` to the first audio block that left
    the device; ``total_ms`` from the last voiced frame to that block. A mark is ``None`` when the
    turn never reached it (a failed transcribe has no ``llm_first_ms``; a silent turn, no
    ``tts_first_ms``), and ``status`` says why the turn ended the way it did.
    """

    turnId: str
    status: LatencyStatus
    recordedAt: str
    eou_ms: float | None
    stt_ms: float | None
    llm_first_ms: float | None
    tts_first_ms: float | None
    total_ms: float | None
    tts_synth_ms: float | None
    playback_start_ms: float | None
    detail: str | None


class TranscriptPartial(TypedDict):
    """Provisional transcript of the utterance in progress (node 3.2).

    Published again whenever the utterance reaches a pause, so a consumer must *replace* the
    shown text rather than append to it. ``turnId`` is the utterance's id: the ``transcript.final``
    that closes it carries the same one, which is what makes "the final replaces the partials"
    unambiguous.
    """

    turnId: str
    text: str


class TranscriptFinal(TypedDict):
    """A recognised utterance; published before the chat turn for that text starts."""

    turnId: str
    text: str


class VoiceStatePayload(TypedDict):
    """The voice loop's conversational state, for any surface that wants to show it."""

    state: VoiceLoopState
    detail: str


class TtsStart(TypedDict):
    """The first audio of a turn is on its way to the device."""

    turnId: str
    voice: str
    sampleRate: int


class TtsChunk(TypedDict):
    """One synthesized chunk handed to the playback queue (``durationMs`` of audio)."""

    turnId: str
    index: int
    durationMs: int


class TtsRms(TypedDict):
    """Played amplitude at ~20 Hz.

    ``value`` is the linear RMS of the 50 ms block that just left the device (0..1) and ``t``
    counts the audio played since ``tts.start``, so a lip-sync consumer can drive a mouth curve
    without a clock of its own. Emitted even when no avatar is listening: the contract is cheap
    and a missing series would be a bug once SP-4 arrives.
    """

    turnId: str
    value: float
    t: float


class TtsEnd(TypedDict):
    """Playback finished — drained normally, or cut short.

    ``detail`` is present only when the turn ended abnormally (barge-in leaves it out; a failed
    synthesis says why), so a consumer can distinguish "done" from "abandoned".
    """

    turnId: str
    detail: NotRequired[str]


@dataclass(frozen=True, slots=True)
class Event:
    """One bus message: a name from :data:`EVENT_NAMES` plus its JSON payload."""

    name: str
    payload: Mapping[str, object]


def encode_sse(event: Event) -> str:
    """Render one event as an SSE frame (``event:`` + a single-line JSON ``data:``)."""
    body = json.dumps(
        {"event": event.name, **event.payload},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"event: {event.name}\ndata: {body}\n\n"
