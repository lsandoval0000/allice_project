"""The ``SpeechPipeline`` that makes a voice turn a conversation: STT → chat → Kokoro.

:class:`~allice_core.voice.loop.VoiceLoop` only knows three verbs — ``respond``, ``speak`` and
``stop_speaking`` — and this module is what gives them their meaning:

* **respond** starts the chat turn and returns as soon as there is something to say. The reply is
  still streaming at that point; the loop's ``THINK → SPEAK`` transition must not wait for the
  last token, or Allice would stand silent for the whole generation.
* **speak** follows the reply's ``reply.delta`` events on the bus, cuts them into sentences
  (:class:`~allice_core.voice.tts.SentenceChunker`) and hands each one to Kokoro as it completes,
  so playback starts on the first sentence while the model is still writing the second. The
  residual buffer is flushed at ``reply.done``; a turn that failed or was cancelled is never
  spoken.
* **stop_speaking** is the barge-in: the chat turn task is cancelled, synthesis stops, queued audio
  is discarded and the turn's session is closed — all of it before the loop returns to
  ``LISTEN``, which is what makes "no zombie audio" true.

Mood tags never reach the speaker: deltas pass through
:class:`~allice_core.llm.mood.MoodStreamFilter` (the same hold-back filter the chat surface uses)
before the chunker sees them, so a tag split across deltas cannot be half-spoken. The loop's
``turnId`` is the session key, which also keeps a *typed* chat (no session) from being spoken.

Language: Whisper already reports what it heard (``Transcription.language``), so the recognised
utterance sets the language for the reply's voice — the user speaks Spanish, Allice answers in a
Spanish voice. Without that signal the configured default voice is used as-is.

Without a loaded Kokoro model the pipeline still works: :class:`SilentPlayer` drains the sentences
so a turn ends cleanly and the transcript still reaches the UI, and the runtime reports the missing
model as a soft status error. Recognition and triggers never depend on synthesis.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from allice_core.agent import ChatMessage, TurnModality
from allice_core.config import Settings, SettingsProvider, load_settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_ERROR,
    BackendStatus,
    Event,
)
from allice_core.llm.mood import MoodStreamFilter
from allice_core.voice.audio import Float32Array
from allice_core.voice.latency import LatencyMark, LatencyRecorder
from allice_core.voice.stt import Transcription
from allice_core.voice.tts import SentenceChunker, VoiceChoice, resolve_voice, voice_language

__all__ = [
    "HISTORY_MESSAGES",
    "SilentPlayer",
    "TurnFailed",
    "TurnRunner",
    "VoiceSpeechPipeline",
]

logger = logging.getLogger(__name__)

#: How many prior messages a voice conversation carries into the next turn. Four exchanges is
#: enough for pronouns to resolve and small enough that a spoken turn never pays for a long
#: history; SP-5 replaces this with the memory store.
HISTORY_MESSAGES = 8

#: ``respond`` waits at most this long for the first sentence. A model that thinks for longer only
#: delays the state change, never the turn: playback starts when the text arrives.
FIRST_AUDIO_TIMEOUT_SECONDS = 20.0


class TurnFailed(RuntimeError):
    """The chat turn produced nothing to say, so the loop must not enter ``SPEAK``."""


class Transcriber(Protocol):
    """The recognition half, narrowed to what a spoken turn needs."""

    @property
    def available(self) -> bool:
        """Whether a model is loaded."""
        ...

    def transcribe(self, audio: Float32Array) -> Transcription:
        """Transcribe one utterance (blocking)."""
        ...


class TurnRunner(Protocol):
    """The chat agent, narrowed to what a spoken turn needs."""

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
        *,
        modality: TurnModality = "chat",
    ) -> None:
        """Stream one reply's events onto the bus (never raises)."""
        ...


class Player(Protocol):
    """The synthesis+playback half (``SpeechPlayer``, or ``SilentPlayer`` without a model)."""

    @property
    def voices(self) -> tuple[str, ...]:
        """Every voice id the model ships (empty when there is no model)."""
        ...

    @property
    def playing(self) -> bool:
        """True while a turn's audio is being produced or played."""
        ...

    async def speak(self, turn_id: str, sentences: AsyncIterator[str], choice: VoiceChoice) -> None:
        """Play every sentence until the source is exhausted or :meth:`stop` runs."""
        ...

    async def stop(self) -> None:
        """Stop playback immediately and drop queued audio."""
        ...

    async def preview(self, choice: VoiceChoice, *, turn_id: str = "preview") -> None:
        """Speak a short sample in ``choice``'s voice."""
        ...


class SilentPlayer:
    """The honest no-synthesis player: consumes the sentences and says nothing.

    Used when the Kokoro graph is missing: a voice turn still becomes a chat turn and its reply
    still streams to the UI on ``reply.delta``, it just is not spoken. Draining the iterator (and
    publishing nothing) is what keeps the loop's ``SPEAK`` state from hanging.
    """

    def __init__(self) -> None:
        self._playing = False

    @property
    def voices(self) -> tuple[str, ...]:
        return ()

    @property
    def playing(self) -> bool:
        return self._playing

    async def speak(self, turn_id: str, sentences: AsyncIterator[str], choice: VoiceChoice) -> None:
        self._playing = True
        try:
            async for _ in sentences:
                continue
        finally:
            self._playing = False
        logger.debug("turn %s was not spoken: no synthesis model", turn_id)

    async def stop(self) -> None:
        self._playing = False

    async def preview(self, choice: VoiceChoice, *, turn_id: str = "preview") -> None:
        raise TurnFailed("speech synthesis is not installed")


@dataclass(slots=True)
class _Session:
    """One spoken turn: its text pipeline, its tasks and the signal the loop waits on."""

    turn_id: str
    user_text: str
    choice: VoiceChoice
    chunker: SentenceChunker = field(default_factory=SentenceChunker)
    mood: MoodStreamFilter = field(default_factory=MoodStreamFilter)
    sentences: asyncio.Queue[str | None] = field(default_factory=asyncio.Queue)
    #: Set when there is something to say (first sentence queued, or the turn ended).
    first_audio: asyncio.Event = field(default_factory=asyncio.Event)
    #: Set when playback drained (or failed) — what ``speak`` awaits.
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    text: str = ""
    sayable: int = 0
    error: str | None = None
    closed: bool = False
    task: asyncio.Task[None] | None = None
    player: asyncio.Task[None] | None = None


class VoiceSpeechPipeline:
    """``SpeechPipeline`` over whisper, the chat agent and Kokoro.

    ``runner`` is the same :class:`~allice_core.agent.ChatAgent` the typed chat uses, so a voice
    turn and a typed turn share the prompt, the model resolver and the event contract.
    """

    def __init__(
        self,
        *,
        bus: EventBus,
        player: Player,
        stt: Transcriber,
        runner: TurnRunner,
        settings_provider: SettingsProvider = load_settings,
        latency: LatencyRecorder | None = None,
    ) -> None:
        self._bus = bus
        self._player = player
        self._stt = stt
        self._runner = runner
        self._settings_provider = settings_provider
        self._latency = latency
        self._language: str | None = None
        self._history: list[ChatMessage] = []
        self._sessions: dict[str, _Session] = {}
        self._started = False
        self._subscription: asyncio.Queue[Event] | None = None
        self._stack: contextlib.ExitStack | None = None
        self._reader: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Subscribe to the reply stream (idempotent)."""
        if self._started:
            return
        self._started = True
        self._stack = contextlib.ExitStack()
        self._subscription = self._stack.enter_context(self._bus.subscribe())
        self._reader = asyncio.create_task(self._read_events(), name="allice-voice-replies")

    async def stop(self) -> None:
        """Unsubscribe, stop playback and drop every session."""
        await self.stop_speaking()
        self._started = False
        reader = self._reader
        self._reader = None
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        if self._stack is not None:
            self._stack.close()
            self._stack = None
        self._subscription = None

    # ------------------------------------------------------------------ SpeechPipeline

    @property
    def available(self) -> bool:
        """A loaded whisper model is what makes a spoken turn possible."""
        return self._stt.available

    @property
    def language(self) -> str | None:
        """The language of the last recognised utterance (``"es"``/``"en"``/``None``)."""
        return self._language

    async def transcribe(self, audio: Float32Array) -> str | None:
        """Transcribe a closed utterance and remember the language it was spoken in."""
        result = await asyncio.to_thread(self._stt.transcribe, audio)
        self._language = result.language or self._language
        return result.text.strip() or None

    async def transcribe_partial(self, audio: Float32Array) -> str | None:
        """Transcribe the utterance so far (a VAD pause, not the end of the turn)."""
        result = await asyncio.to_thread(self._stt.transcribe, audio)
        return result.text.strip() or None

    async def respond(self, text: str, turn_id: str) -> None:
        """Start the chat turn and return once it has something to say.

        The reply is *still streaming* when this returns — that is the point: ``speak`` owns the
        rest of the turn. A turn that fails before producing text raises :class:`TurnFailed` so
        the loop goes back to ``IDLE`` instead of entering ``SPEAK`` with nothing to play.
        """
        await self.start()
        session = _Session(turn_id=turn_id, user_text=text, choice=self._resolve_voice())
        self._sessions[turn_id] = session
        session.task = asyncio.create_task(
            self._run_turn(session), name=f"allice-voice-turn-{turn_id}"
        )
        session.player = asyncio.create_task(
            self._speak_session(session), name=f"allice-voice-speak-{turn_id}"
        )
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(session.first_audio.wait(), timeout=FIRST_AUDIO_TIMEOUT_SECONDS)
        if session.error is not None and session.sayable == 0:
            self._finish(session)
            raise TurnFailed(session.error)

    async def speak(self, turn_id: str) -> None:
        """Resolve when the turn's playback has drained (or the turn produced no audio)."""
        session = self._sessions.get(turn_id)
        if session is None:
            return
        await session.finished.wait()

    async def stop_speaking(self) -> None:
        """Barge-in: cancel the turn, stop synthesis and discard queued audio."""
        sessions = list(self._sessions.values())
        self._sessions.clear()
        for session in sessions:
            self._finish(session)
        # The device queue goes first: silence within one 50 ms block, before any bookkeeping.
        await self._player.stop()
        tasks = [
            task
            for session in sessions
            for task in (session.task, session.player)
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ------------------------------------------------------------------ preview

    async def preview(self, voice: str | None = None) -> VoiceChoice:
        """Speak a short sample in ``voice`` (or the configured one); returns what was used.

        Awaits the sample: the caller is an HTTP request whose answer *is* "this voice spoke", and
        a missing model or an unopenable device has to surface as an error rather than as a
        detached task nobody observes.

        ``voice`` is resolved against **its own** language, never against ``self._language``: the
        picker previews ``ef_dora`` because the user asked for that voice, not for the language of
        whatever was said last. Resolving it against the last turn's language made
        ``{"voice":"ef_dora"}`` come back as ``af_heart`` with "cannot speak en" right after an
        English turn (node 5.4). ``respond``'s session choice keeps using ``self._language``, which
        is the one place it is correct.
        """
        await self.start()
        choice = self._preview_voice(voice)
        await self.stop_speaking()
        await self._player.preview(choice)
        return choice

    # ------------------------------------------------------------------ turn internals

    def _mark_latency(self, turn_id: str, mark: LatencyMark) -> None:
        """Stamp one boundary of the turn on the shared recorder (no-op without one)."""
        latency = self._latency
        if latency is not None:
            latency.mark(turn_id, mark)

    def _resolve_voice(self) -> VoiceChoice:
        """Apply the settings' voice choice to the language the user just spoke.

        Only the turn path uses this; a preview resolves the requested voice against its own
        language (:meth:`_preview_voice`), never against ``self._language``.
        """
        settings: Settings = self._settings_provider()
        voice_settings = settings.voice
        choice = resolve_voice(
            default=voice_settings.tts_voice,
            english=voice_settings.tts_voice_en,
            spanish=voice_settings.tts_voice_es,
            spoken_language=self._language,
            available=self._player.voices,
        )
        if choice.note is not None:
            logger.warning("speech voice fallback: %s", choice.note)
        return choice

    def _preview_voice(self, voice: str | None) -> VoiceChoice:
        """Resolve a preview against the requested voice's own language (node 5.4).

        ``self._language`` is deliberately not consulted here: it is the *last spoken* language,
        and a picker preview is a request for one voice, not for the language of the previous turn.
        """
        requested = voice.strip() if voice is not None else ""
        available = self._player.voices
        if requested:
            choice = resolve_voice(
                default=requested,
                spoken_language=voice_language(requested),
                available=available,
            )
        else:
            voice_settings = self._settings_provider().voice
            choice = resolve_voice(
                default=voice_settings.tts_voice,
                spoken_language=None,
                available=available,
            )
        if choice.note is not None:
            logger.warning("preview voice fallback: %s", choice.note)
        return choice

    async def _run_turn(self, session: _Session) -> None:
        """Run the chat agent (its deltas arrive on the bus, not as a return value).

        The sentence stream is closed by ``reply.done``, never here: the agent publishes the event
        before returning, but the reader task may still be a few events behind, and closing first
        would drop the flushed tail of the reply.
        """
        try:
            await self._runner.run_turn(
                session.turn_id, session.user_text, tuple(self._history), modality="voice"
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # pragma: no cover - ChatAgent reports failures as events
            logger.warning("voice turn %s failed: %s", session.turn_id, exc)
            session.error = str(exc) or type(exc).__name__
            session.first_audio.set()
            self._finish(session)

    async def _speak_session(self, session: _Session) -> None:
        """Play the session's sentences until the reply stream ends."""
        try:
            await self._player.speak(session.turn_id, self._sentences(session), session.choice)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("playback for %s failed: %s", session.turn_id, exc)
            session.error = session.error or str(exc) or type(exc).__name__
            await self._bus.publish(
                BACKEND_STATUS,
                BackendStatus(state="error", detail=f"voice: playback failed ({exc})"),
            )
        finally:
            session.first_audio.set()
            session.finished.set()
            self._remember(session)
            # The loop may already be waiting on ``finished`` with its own reference; the map only
            # has to stay small, so a completed turn is forgotten here.
            self._sessions.pop(session.turn_id, None)

    async def _sentences(self, session: _Session) -> AsyncIterator[str]:
        """Yield the session's sentence queue until the reply stream closes it."""
        while True:
            sentence = await session.sentences.get()
            if sentence is None:
                return
            yield sentence

    async def _read_events(self) -> None:
        """Fan the reply stream into the open sessions (one reader, no per-turn subscribers)."""
        queue = self._subscription
        if queue is None:
            return
        while True:
            event = await queue.get()
            try:
                await self._apply(event)
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - a bad payload must not kill the reader
                logger.exception("voice reply handling failed for %s", event.name)

    async def _apply(self, event: Event) -> None:
        turn_id = str(event.payload.get("turnId", ""))
        session = self._sessions.get(turn_id)
        if session is None:
            # A typed chat has no session: it is displayed, never spoken.
            return
        if event.name == REPLY_DELTA:
            # The first delta for the turn is the LLM boundary node 5.2 measures from
            # ``transcript.final``; the recorder ignores a turn it is not tracking.
            self._mark_latency(turn_id, "llm_first")
            visible = session.mood.feed(str(event.payload.get("text", "")))
            session.text += visible
            self._enqueue(session, visible)
        elif event.name == REPLY_DONE:
            tail = session.mood.finalize()
            session.text += tail
            self._enqueue(session, tail)
            leftover = session.chunker.flush()
            if leftover:
                self._queue(session, leftover)
            session.first_audio.set()
            self._finish(session)
        elif event.name == REPLY_ERROR:
            session.error = str(event.payload.get("detail", "")) or "the turn failed"
            session.first_audio.set()

    def _enqueue(self, session: _Session, text: str) -> None:
        """Cut ``text`` into speakable sentences and queue them for the player."""
        if not text:
            return
        for sentence in session.chunker.feed(text):
            self._queue(session, sentence)

    def _queue(self, session: _Session, sentence: str) -> None:
        session.sentences.put_nowait(sentence)
        session.sayable += 1
        session.first_audio.set()

    def _finish(self, session: _Session) -> None:
        """Close the sentence stream (idempotent; the player drains what is already queued)."""
        if session.closed:
            return
        session.closed = True
        session.sentences.put_nowait(None)

    def _remember(self, session: _Session) -> None:
        """Keep the last few exchanges so the next spoken turn has context."""
        if session.error is not None or not session.text.strip():
            return
        self._history.append(ChatMessage(role="user", content=session.user_text))
        self._history.append(ChatMessage(role="assistant", content=session.text.strip()))
        while len(self._history) > HISTORY_MESSAGES:
            del self._history[0]
