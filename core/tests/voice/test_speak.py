"""Speak-the-turn: reply deltas in, sentences out, spoken while the model is still writing (4.2).

The chat agent is a fake that publishes on the **real** bus, the player is a recorder, and the
pipeline under test is the real :class:`~allice_core.voice.speech.VoiceSpeechPipeline`. That is
what makes these assertions mean something:

* ``respond`` returns *before* the reply is finished (otherwise ``THINK → SPEAK`` would wait for
  the last token and Allice would stand silent);
* a sentence is handed to the player as soon as its punctuation arrives, and the residual buffer
  is flushed at ``reply.done``;
* a mood tag — even one split across deltas — never reaches the speaker;
* a failed or cancelled turn is never spoken, and a *typed* chat (no session) is never spoken.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence

import numpy as np
import pytest

from allice_core.agent import ChatMessage
from allice_core.config import Settings, VoiceSettings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import REPLY_DELTA, REPLY_DONE, REPLY_ERROR, ReplyDelta, ReplyDone
from allice_core.voice.audio import Float32Array
from allice_core.voice.speech import (
    SilentPlayer,
    TurnFailed,
    VoiceSpeechPipeline,
)
from allice_core.voice.stt import Transcription
from allice_core.voice.tts import VoiceChoice


class FakeStt:
    """Recognition stand-in: one fixed transcription, with the language it was spoken in."""

    def __init__(self, text: str = "hola", language: str | None = "en") -> None:
        self.text = text
        self.language = language
        self.calls = 0

    @property
    def available(self) -> bool:
        return True

    def transcribe(self, audio: Float32Array) -> Transcription:
        self.calls += 1
        return Transcription(text=self.text, language=self.language)


class ScriptedRunner:
    """Publishes a scripted reply on the bus, with a gate so "still streaming" is testable."""

    def __init__(
        self,
        bus: EventBus,
        deltas: Sequence[str],
        *,
        gate: asyncio.Event | None = None,
        error: str | None = None,
    ) -> None:
        self._bus = bus
        self._deltas = deltas
        self._gate = gate
        self._error = error
        self.histories: list[tuple[ChatMessage, ...]] = []
        self.started = asyncio.Event()
        self.first_delta = asyncio.Event()
        self.finished = asyncio.Event()

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
        *,
        modality: str = "chat",
    ) -> None:
        self.histories.append(tuple(history))
        self.started.set()
        try:
            if self._error is not None:
                await self._bus.publish(REPLY_ERROR, {"turnId": turn_id, "detail": self._error})
                await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
                return
            for index, text in enumerate(self._deltas):
                if index == 1 and self._gate is not None:
                    await self._gate.wait()
                await self._bus.publish(REPLY_DELTA, ReplyDelta(turnId=turn_id, text=text))
                self.first_delta.set()
            await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
        finally:
            self.finished.set()


class RecordingPlayer:
    """The ``Player`` seam: records sentences at the moment the pipeline hands them over."""

    def __init__(
        self,
        *,
        block: bool = False,
        voices: tuple[str, ...] = ("af_heart", "ef_dora", "em_alex"),
    ):
        self.sentences: list[str] = []
        self.choices: list[VoiceChoice] = []
        self.turn_ids: list[str] = []
        self.stopped = 0
        self.previews: list[VoiceChoice] = []
        self._block = block
        self._voices = voices
        self._release: asyncio.Event | None = None
        self._playing = False

    @property
    def voices(self) -> tuple[str, ...]:
        return self._voices

    @property
    def playing(self) -> bool:
        return self._playing

    async def speak(self, turn_id: str, sentences: AsyncIterator[str], choice: VoiceChoice) -> None:
        self._playing = True
        self.turn_ids.append(turn_id)
        self.choices.append(choice)
        self._release = asyncio.Event()
        try:
            async for sentence in sentences:
                self.sentences.append(sentence)
                if self._block:
                    await self._release.wait()
        finally:
            self._playing = False

    async def stop(self) -> None:
        self.stopped += 1
        release = self._release
        if release is not None:
            release.set()

    async def preview(self, choice: VoiceChoice, *, turn_id: str = "preview") -> None:
        self.previews.append(choice)


def pipeline_for(
    bus: EventBus,
    player: RecordingPlayer | SilentPlayer,
    runner: ScriptedRunner | None,
    *,
    voice: VoiceSettings | None = None,
    stt: FakeStt | None = None,
) -> VoiceSpeechPipeline:
    settings = Settings(voice=voice) if voice is not None else Settings()
    return VoiceSpeechPipeline(
        bus=bus,
        player=player,
        stt=stt or FakeStt(),
        runner=runner if runner is not None else ScriptedRunner(bus, ()),
        settings_provider=lambda: settings,
    )


async def test_respond_returns_while_the_reply_is_still_streaming() -> None:
    """The core of node 4.2: playback must start on sentence one, not after the last token."""
    bus = EventBus()
    gate = asyncio.Event()
    player = RecordingPlayer()
    runner = ScriptedRunner(
        bus, ["I was just thinking about that. ", "Would you like to hear it?"], gate=gate
    )
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(runner.first_delta.wait(), 1.0)
    await asyncio.sleep(0.02)

    assert runner.finished.is_set() is False, "the turn is intentionally still running"
    assert player.sentences == ["I was just thinking about that."]

    gate.set()
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert player.sentences == [
        "I was just thinking about that.",
        "Would you like to hear it?",
    ]
    await pipeline.stop()


async def test_the_residual_buffer_is_flushed_at_reply_done() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, ["That is all I wanted to say"])
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert player.sentences == ["That is all I wanted to say"]
    await pipeline.stop()


async def test_a_mood_tag_is_never_spoken_even_when_it_arrives_in_pieces() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(
        bus,
        [
            "That sounds lovely to me. ",
            "[mo",
            "od:happy:",
            "0.8]",
        ],
    )
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert player.sentences == ["That sounds lovely to me."]
    assert all("mood" not in sentence for sentence in player.sentences)
    await pipeline.stop()


async def test_markdown_emphasis_is_not_read_out() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, ["That is **really** good news for us. "])
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert player.sentences == ["That is really good news for us."]
    await pipeline.stop()


async def test_urls_and_emojis_are_spoken_clean_while_the_reply_keeps_them() -> None:
    """S1/S2 in the real pipeline, S3 on the display side: the delta text is never rewritten."""
    bus = EventBus()
    player = RecordingPlayer()
    deltas = [
        "You can read more at https://ex.co/p ",
        "and smile \U0001f604 now. ",
    ]
    runner = ScriptedRunner(bus, deltas)
    pipeline = pipeline_for(bus, player, runner)

    with bus.subscribe() as queue:
        await pipeline.respond("hola", "turn-1")
        await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)
        await asyncio.sleep(0.02)
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())

    assert player.sentences == ["You can read more at and smile hahaha now."]
    displayed = [event.payload["text"] for event in events if event.name == REPLY_DELTA]
    assert displayed == deltas, "the chat window gets the reply exactly as the model wrote it"
    await pipeline.stop()


async def test_a_failed_turn_is_never_spoken_and_returns_to_idle() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, [], error="the model is unreachable")
    pipeline = pipeline_for(bus, player, runner)

    with pytest.raises(TurnFailed, match="unreachable"):
        await pipeline.respond("hola", "turn-1")

    assert player.sentences == [], "a failed turn has nothing to say"
    await pipeline.stop()


async def test_a_cancelled_turn_stops_the_speaker_and_the_agent() -> None:
    """Barge-in at the pipeline level: the agent task is cancelled, playback is stopped."""
    bus = EventBus()
    gate = asyncio.Event()  # never set: the runner is stuck mid-reply
    player = RecordingPlayer(block=True)
    runner = ScriptedRunner(bus, ["First sentence here. ", "Second sentence here."], gate=gate)
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(runner.first_delta.wait(), 1.0)
    stop = asyncio.create_task(pipeline.stop_speaking())
    await asyncio.wait_for(stop, 1.0)

    assert player.stopped == 1
    assert pipeline.language is None

    gate.set()
    await asyncio.sleep(0.05)
    assert "Second sentence here." not in player.sentences
    await pipeline.stop()


async def test_a_typed_chat_is_displayed_but_never_spoken() -> None:
    """Only a registered voice turn has a session; the UI's own chat must stay silent."""
    bus = EventBus()
    player = RecordingPlayer()
    pipeline = pipeline_for(bus, player, ScriptedRunner(bus, ()))

    await pipeline.start()
    await bus.publish(REPLY_DELTA, ReplyDelta(turnId="typed-turn", text="Hello from the UI. "))
    await bus.publish(REPLY_DONE, ReplyDone(turnId="typed-turn"))
    await asyncio.sleep(0.02)

    assert player.sentences == []
    await pipeline.stop()


async def test_the_spanish_voice_is_used_after_a_spanish_utterance() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, ["Hola, encantada de verte. "])
    pipeline = pipeline_for(
        bus,
        player,
        runner,
        voice=VoiceSettings(ttsVoice="af_heart", ttsVoiceEs="em_alex"),
        stt=FakeStt(text="hola, ¿cómo estás?", language="es"),
    )

    assert await pipeline.transcribe(np.zeros(1600, dtype=np.float32)) == "hola, ¿cómo estás?"
    await pipeline.respond("hola, ¿cómo estás?", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert player.choices == [VoiceChoice(voice="em_alex", language="es")]
    await pipeline.stop()


async def test_an_unknown_voice_in_the_document_falls_back_without_failing() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, ["Hello there, this is Allice. "])
    pipeline = pipeline_for(
        bus, player, runner, voice=VoiceSettings(ttsVoice="af_nope"), stt=FakeStt(language="en")
    )

    await pipeline.respond("hello", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert player.choices[0].voice == "af_heart"
    await pipeline.stop()


async def test_the_next_spoken_turn_carries_the_previous_exchange() -> None:
    """Two turns in a row: pronouns must resolve, so a short history rides along."""
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, ["The folder is on the desk. "])
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("where is the folder", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)
    await pipeline.respond("thanks", "turn-2")
    await asyncio.wait_for(pipeline.speak("turn-2"), 2.0)

    assert runner.histories[0] == ()
    assert [(message.role, message.content) for message in runner.histories[1]] == [
        ("user", "where is the folder"),
        ("assistant", "The folder is on the desk."),
    ]
    await pipeline.stop()


async def test_preview_speaks_without_a_turn_and_reports_the_fallback() -> None:
    """A preview resolves the requested voice against **its own** language (node 5.4).

    The 6.2 run asked for ``ef_dora`` after an English turn and got ``af_heart`` with "cannot speak
    en": the preview used the last spoken language. It now follows the voice the user asked for,
    and only a voice the model does not ship falls back — to that language's default, with a note.
    """
    bus = EventBus()
    player = RecordingPlayer(voices=("af_heart", "ef_dora"))
    first = pipeline_for(bus, player, None, voice=VoiceSettings(ttsVoiceEs="em_alex"))

    choice = await first.preview("em_alex")

    assert choice.voice == "ef_dora", "em_alex is not installed; the Spanish default takes over"
    assert choice.language == "es"
    assert choice.note is not None and "em_alex" in choice.note
    assert player.previews == [choice]
    await first.stop()

    # The exact failing case: an English turn first, then ``ef_dora``.
    runner = ScriptedRunner(bus, ["The folder is on the desk. "])
    pipeline = pipeline_for(bus, player, runner, stt=FakeStt(text="where is it", language="en"))
    assert await pipeline.transcribe(np.zeros(1600, dtype=np.float32)) == "where is it"
    await pipeline.respond("where is it", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)
    assert pipeline.language == "en", "the turn did set an English session language"

    requested = await pipeline.preview("ef_dora")

    assert requested == VoiceChoice(voice="ef_dora", language="es"), "no fallback, no note"
    assert player.previews[-1] is requested
    await pipeline.stop()


async def test_without_synthesis_the_turn_still_completes_silently() -> None:
    """A missing Kokoro graph must not break recognition: the turn ends, nothing is spoken."""
    bus = EventBus()
    runner = ScriptedRunner(bus, ["This reply is not spoken. "])
    pipeline = VoiceSpeechPipeline(
        bus=bus,
        player=SilentPlayer(),
        stt=FakeStt(),
        runner=runner,
        settings_provider=Settings,
    )

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)

    assert runner.finished.is_set() is True
    with pytest.raises(TurnFailed, match="not installed"):
        await pipeline.preview("af_heart")
    await pipeline.stop()


class BrokenPlayer(RecordingPlayer):
    """A player whose device refuses to open (unplugged speakers, busy driver)."""

    async def speak(self, turn_id: str, sentences: AsyncIterator[str], choice: VoiceChoice) -> None:
        async for _ in sentences:  # the sentences are consumed, then the device fails
            continue
        raise RuntimeError("the speakers could not be opened")


async def test_a_playback_failure_is_reported_and_the_turn_still_ends() -> None:
    """A broken output device must not trap the loop in SPEAK, and must say what happened."""
    bus = EventBus()
    player = BrokenPlayer()
    runner = ScriptedRunner(bus, ["This reply cannot be played. "])
    pipeline = pipeline_for(bus, player, runner)

    with bus.subscribe() as queue:
        await pipeline.respond("hola", "turn-1")
        await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)
        await asyncio.sleep(0.02)
        events = []
        while not queue.empty():
            events.append(queue.get_nowait())

    errors = [
        event.payload["detail"]
        for event in events
        if event.name == "backend.status" and event.payload.get("state") == "error"
    ]
    assert errors and "playback failed" in str(errors[0])
    await pipeline.stop()


async def test_a_finished_turn_is_forgotten_so_the_map_cannot_grow() -> None:
    bus = EventBus()
    player = RecordingPlayer()
    runner = ScriptedRunner(bus, ["Short and sweet. "])
    pipeline = pipeline_for(bus, player, runner)

    await pipeline.respond("hola", "turn-1")
    await asyncio.wait_for(pipeline.speak("turn-1"), 2.0)
    await asyncio.sleep(0.02)

    assert pipeline._sessions == {}
    await pipeline.stop()
