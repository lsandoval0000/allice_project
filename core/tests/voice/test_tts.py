"""Kokoro synthesis, sentence chunking, voice selection and playback (node 4.1).

Nothing here opens a microphone, a speaker or the network: the model is a fake with the same
``get_voices``/``create``/``create_stream`` shape as ``kokoro_onnx.Kokoro``, the output device is a
:class:`FakeSink`, and the real Kokoro graph is exercised only by the ``gpu``-marked tests at the
bottom (deselected by default).

The proofs, node by node:

* the **chunker** releases a sentence only when it is worth speaking, and sanitises markdown, a
  stray mood tag, URLs and emojis — the spoken text the chat window never sees;
* **voice selection** never crashes: an unknown or wrong-language id falls back to the per-language
  default and *says so*;
* the **Spanish path** phonemizes through the misaki espeak G2P and synthesises with
  ``is_phonemes=True`` (the English path must not);
* the **player** emits ``tts.start``/``tts.chunk``/``tts.rms``/``tts.end`` in order, metering one
  reading per 50 ms block, and ``stop()`` abandons the stream and discards queued audio.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TTS_CHUNK, TTS_END, TTS_RMS, TTS_START, Event
from allice_core.voice.assets import KOKORO_MODEL_FILE, KOKORO_VOICES_FILE
from allice_core.voice.audio import Float32Array
from allice_core.voice.tts import (
    CLAUSE_MIN_CHARS,
    CLAUSE_MIN_WORDS,
    DEFAULT_VOICE,
    FIRST_CHUNK_SOFT_CHARS,
    FIRST_CLAUSE_MIN_CHARS,
    FIRST_CLAUSE_MIN_WORDS,
    MAX_CHUNK_CHARS,
    MIN_CHUNK_CHARS,
    MIN_CHUNK_WORDS,
    PHONEME_CACHE_ENTRIES,
    PLAYBACK_QUEUE_CHUNKS,
    PREVIEW_TEXTS,
    RMS_INTERVAL_SECONDS,
    KokoroTts,
    SentenceChunker,
    SoundDeviceSink,
    SpeechPlayer,
    TtsBackend,
    TtsModelError,
    VoiceChoice,
    group_voices,
    load_kokoro,
    resolve_voice,
    voice_language,
)

RATE = 24_000
ALL_VOICES = (
    "af_heart",
    "af_bella",
    "am_adam",
    "bf_emma",
    "ef_dora",
    "em_alex",
    "em_santa",
    "ff_siwis",
)
MODEL_BACKEND = TtsBackend(model="82m", voices=len(ALL_VOICES), providers=("CPUExecutionProvider",))


# --------------------------------------------------------------------------- fakes


class FakeKokoro:
    """``kokoro_onnx.Kokoro`` shaped fake: records every synthesis request."""

    def __init__(
        self,
        *,
        voices: tuple[str, ...] = ALL_VOICES,
        seconds: float = 0.5,
        blocks: int = 2,
        amplitude: float = 0.5,
    ) -> None:
        self.voice_ids = voices
        self.seconds = seconds
        self.blocks = blocks
        self.amplitude = amplitude
        self.streams: list[dict[str, object]] = []
        self.creates: list[dict[str, object]] = []

    def get_voices(self) -> list[str]:
        return list(self.voice_ids)

    def create(self, text: str, **kwargs: object) -> tuple[Float32Array, int]:
        self.creates.append({"text": text, **kwargs})
        return np.full(int(RATE * 0.1), 0.1, dtype=np.float32), RATE

    def create_stream(
        self,
        text: str,
        *,
        voice: str | Float32Array,
        lang: str = "en-us",
        is_phonemes: bool = False,
        **_ignored: object,
    ) -> AsyncIterator[tuple[Float32Array, int]]:
        self.streams.append(
            {"text": text, "voice": voice, "lang": lang, "is_phonemes": is_phonemes}
        )
        total = int(RATE * self.seconds)
        size = max(1, total // self.blocks)
        chunks = [np.full(size, self.amplitude, dtype=np.float32) for _ in range(self.blocks)]

        async def stream() -> AsyncIterator[tuple[Float32Array, int]]:
            for chunk in chunks:
                yield chunk, RATE

        return stream()


class FakeSink:
    """A playback sink that behaves like the real callback, without opening a device."""

    def __init__(self, *, block_seconds: float = RMS_INTERVAL_SECONDS) -> None:
        self.block_seconds = block_seconds
        self.rates: list[int] = []
        self.written: list[Float32Array] = []
        self.total_written = 0
        self.levels: list[float] = []
        self.aborts = 0
        self.drains = 0
        self.closed = False
        self.selector: str | None = None
        self.selectors: list[str | None] = []
        self._rate: int | None = None
        self._on_level: Callable[[float], None] | None = None

    @property
    def sample_rate(self) -> int | None:
        return self._rate

    def select(self, selector: str | None) -> None:
        self.selectors.append(selector)
        self.selector = selector

    def start(self, sample_rate: int, *, on_level: Callable[[float], None] | None = None) -> None:
        self._rate = sample_rate
        self._on_level = on_level
        self.rates.append(sample_rate)

    def write(self, samples: Float32Array) -> None:
        self.written.append(np.array(samples, dtype=np.float32, copy=True))
        self.total_written += int(samples.size)
        block = max(1, round((self._rate or RATE) * self.block_seconds))
        for start in range(0, samples.size, block):
            piece = samples[start : start + block]
            level = float(np.sqrt(np.mean(np.square(piece, dtype=np.float32))))
            self.levels.append(level)
            if self._on_level is not None:
                self._on_level(level)

    def drain(self) -> None:
        self.drains += 1

    def abort(self) -> None:
        self.aborts += 1
        self.written.clear()

    def close(self) -> None:
        self.closed = True

    @property
    def played_seconds(self) -> float:
        return float(self.total_written) / float(self._rate or RATE)


def tts_for(kokoro: FakeKokoro, **kwargs: Any) -> KokoroTts:
    return KokoroTts(kokoro, backend=MODEL_BACKEND, **kwargs)


def drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def sentences(*texts: str) -> AsyncIterator[str]:
    for text in texts:
        yield text


# --------------------------------------------------------------------------- the chunker


def test_a_sentence_is_released_at_its_punctuation() -> None:
    # No comma: the first-clause rule is pinned separately, this test is the sentence rule alone.
    chunker = SentenceChunker()

    assert chunker.feed("Hello there this is Allice") == ()
    assert chunker.feed(" speaking to you now.") == (
        "Hello there this is Allice speaking to you now.",
    )
    assert chunker.pending == ""


def test_a_short_fragment_waits_for_more_text() -> None:
    """``Yes.`` is short, so it merges into the next sentence instead of sounding odd."""
    chunker = SentenceChunker()

    assert chunker.feed("Yes. ") == ()
    assert chunker.feed("I would like that a lot.") == ("Yes. I would like that a lot.",)
    assert MIN_CHUNK_WORDS == 3
    assert MIN_CHUNK_CHARS == 24


def test_a_long_first_word_run_still_splits() -> None:
    chunker = SentenceChunker()

    # 30+ characters, so the *character* minimum alone is enough even with two words.
    assert chunker.feed("Extraordinarily complicated. ") == ("Extraordinarily complicated.",)


def test_several_sentences_in_one_delta_are_all_released() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("First sentence here. Second sentence here! A third one follows?")

    assert released == (
        "First sentence here.",
        "Second sentence here!",
        "A third one follows?",
    )


def test_a_decimal_point_is_not_a_sentence_end() -> None:
    chunker = SentenceChunker()

    assert chunker.feed("It costs 3.5 euros per kilometer today. ") == (
        "It costs 3.5 euros per kilometer today.",
    )


def test_a_stream_without_punctuation_is_cut_so_speech_starts() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("word " * 80)

    assert released, "a stream that never punctuates must still start speaking"
    assert len(released[0]) <= FIRST_CHUNK_SOFT_CHARS
    assert released[0].startswith("word word")
    assert all(len(segment) <= MAX_CHUNK_CHARS for segment in released)


def test_flush_releases_the_tail_and_empties_the_buffer() -> None:
    chunker = SentenceChunker()
    assert chunker.feed("and then it stopped") == ()

    assert chunker.flush() == "and then it stopped"
    assert chunker.flush() is None


def test_markdown_and_a_stray_mood_tag_never_reach_the_model() -> None:
    """The speak path filters tags in ``llm/mood.py``; the chunker is the second line of defence."""
    chunker = SentenceChunker()

    released = chunker.feed("That is **great** news, `really` good to hear. [mood:happy:0.8]")

    # The comma is a first-chunk boundary (node 5.4), so the sentence arrives in two segments —
    # neither carries the emphasis marks or the tag.
    assert released == ("That is great news,", "really good to hear.")
    assert chunker.flush() is None, "the stray tag is dropped, not spoken"


def test_a_url_is_never_read_aloud() -> None:
    """S1: the displayed reply may cite a link; the spoken sentence must not carry it."""
    chunker = SentenceChunker()

    released = chunker.feed("You can read more at https://example.com/docs/page today. ")

    # The dots and the `https:` colon inside the URL are not sentence or clause boundaries, so the
    # whole sentence is one segment — with the link gone from it.
    assert released == ("You can read more at today.",)


def test_every_url_shape_is_dropped_from_the_spoken_text() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("Look at http://example.com and www.example.org both. ")

    assert released == ("Look at and both.",)
    assert all("example" not in segment for segment in released)


def test_a_url_at_the_end_of_a_sentence_leaves_no_stray_space() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("You can find the whole thing at https://example.com/docs. ")

    assert released == ("You can find the whole thing at.",)


def test_a_segment_that_is_only_an_emoji_is_said_or_dropped() -> None:
    """S2 on a whole segment: a mapped emoji is a word, an unmapped one leaves nothing to say."""
    chunker = SentenceChunker()
    assert chunker.feed("\U0001f680") == ()
    assert chunker.flush() is None, "a rocket alone is dropped, not spelled out"

    chunker = SentenceChunker()
    assert chunker.feed("\U0001f604") == ()
    assert chunker.flush() == "hahaha"


def test_a_markdown_link_keeps_its_label_and_drops_the_url() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("The guide is at [the docs](https://example.com/guide) today. ")

    assert released == ("The guide is at the docs today.",)
    assert all("example" not in segment for segment in released)


def test_a_segment_that_is_only_a_url_is_not_spoken() -> None:
    chunker = SentenceChunker()

    assert chunker.feed("https://example.com/some/page") == ()
    assert chunker.flush() is None, "nothing is left to speak once the link is stripped"


@pytest.mark.parametrize(
    ("emoji", "word"),
    [
        ("\U0001f600", "hahaha"),  # grinning
        ("\U0001f604", "hahaha"),  # smiling
        ("\U0001f601", "hahaha"),  # beaming
        ("\U0001f606", "hahaha"),  # squinting
        ("\U0001f602", "hahaha"),  # tears of joy
        ("\U0001f923", "hahaha"),  # rolling on the floor
        ("\U0001f642", "hahaha"),  # slightly smiling
        ("\U0001f60a", "hahaha"),  # smiling eyes
        ("\U0001f622", "aww"),  # crying
        ("\U0001f62d", "aww"),  # sobbing
        ("\U0001f62e", "wow"),  # open mouth
        ("\U0001f632", "wow"),  # astonished
        ("\U0001f633", "wow"),  # flushed
    ],
)
def test_a_known_emoji_is_interpreted_as_its_word(emoji: str, word: str) -> None:
    """S2: the mapping table, per the user's example (smiling face → "hahaha")."""
    chunker = SentenceChunker()

    released = chunker.feed(f"That made me react {emoji} right now. ")

    assert released == (f"That made me react {word} right now.",)


def test_an_unmapped_emoji_is_dropped_instead_of_being_spelled_out() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("We are going to the moon \U0001f680 next year. ")

    assert released == ("We are going to the moon next year.",)


def test_modifiers_and_zwj_sequences_are_dropped_by_their_base_codepoint() -> None:
    """A modifier or a joiner never makes an unmapped glyph speakable — and never splits one."""
    thumbs = "👍🏽"  # base 👍 (unmapped) + skin-tone modifier
    family = "👨\u200d👩\u200d👧"  # ZWJ sequence
    chunker = SentenceChunker()

    released = chunker.feed(f"Nice work {thumbs} and thanks {family} for it. ")

    assert released == ("Nice work and thanks for it.",)


def test_a_variation_selector_is_stripped_from_an_interpreted_emoji() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("That is great \U0001f604\ufe0f news for us. ")

    assert released == ("That is great hahaha news for us.",)
    assert "\ufe0f" not in released[0]


def test_the_chunker_refuses_impossible_limits() -> None:
    with pytest.raises(ValueError):
        SentenceChunker(min_words=0)
    with pytest.raises(ValueError):
        SentenceChunker(min_chars=30, max_chars=10)


# --------------------------------------------------------------------------- the first chunk


def test_the_first_chunk_may_end_at_a_clause_boundary() -> None:
    """Node 5.3 lever 3: the first synthesis pass is a clause, not the whole sentence."""
    chunker = SentenceChunker()

    released = chunker.feed("The red folder is on the desk, next to the keyboard.")

    assert released == ("The red folder is on the desk,", "next to the keyboard.")
    assert chunker.pending == ""


@pytest.mark.parametrize("mark", [",", ";", ":", "—"])
def test_every_clause_mark_ends_the_first_chunk(mark: str) -> None:
    chunker = SentenceChunker()

    released = chunker.feed(f"The red folder is on your desk {mark} next to the keyboard")

    assert released == (f"The red folder is on your desk {mark}",)


def test_a_time_is_not_a_clause_boundary() -> None:
    """``9:30`` must not be cut in half the way a clause colon is."""
    chunker = SentenceChunker()

    assert chunker.feed("The meeting is at 9") == ()
    assert chunker.feed(":30 tomorrow morning, so be ready early.") == (
        "The meeting is at 9:30 tomorrow morning,",
        "so be ready early.",
    )


def test_a_short_first_clause_waits_for_the_sentence() -> None:
    """The fallback: a fragment like "Sure," is not worth a synthesis pass, so the sentence rule
    applies and the whole sentence is spoken as one chunk."""
    chunker = SentenceChunker()

    assert chunker.feed("Sure, I can") == ()
    assert chunker.feed(" help you with that.") == ("Sure, I can help you with that.",)
    assert CLAUSE_MIN_WORDS == 5
    assert CLAUSE_MIN_CHARS == 32


def test_only_the_first_chunk_may_be_cut_at_a_clause() -> None:
    chunker = SentenceChunker()

    released = chunker.feed(
        "The red folder is on the desk, next to the keyboard. Then close the window, please."
    )

    assert released == (
        "The red folder is on the desk,",
        "next to the keyboard.",
        "Then close the window, please.",
    )
    assert chunker.flush() is None, "the comma after 'window' was not a chunk boundary"


def test_the_clause_rule_never_reaches_past_a_sentence_end() -> None:
    """A clause after a released sentence belongs to the next chunk's sentence rule."""
    chunker = SentenceChunker()

    assert chunker.feed("First sentence here. And now, more words to follow, and more.") == (
        "First sentence here.",
        "And now, more words to follow, and more.",
    )
    assert chunker.pending == ""


def test_the_clause_limits_are_injectable() -> None:
    chunker = SentenceChunker(clause_min_words=1, clause_min_chars=1)

    assert chunker.feed("Hello there, and welcome") == ("Hello there,",)
    with pytest.raises(ValueError):
        SentenceChunker(clause_min_words=0)
    with pytest.raises(ValueError):
        SentenceChunker(clause_min_chars=0)


# --------------------------------------------------------------------------- first-chunk shaping


def test_a_short_first_clause_starts_audio_now() -> None:
    """Node 5.4: the live Spanish replies opened with "De nada," and waited for the whole sentence.

    A first clause is worth speaking from two words / twelve characters — it is a whole chunk, and
    time-to-first-audio is the first synthesis pass.
    """
    chunker = SentenceChunker()

    assert chunker.feed("De nada, ") == ("De nada,",)
    assert FIRST_CLAUSE_MIN_WORDS == 2
    assert FIRST_CLAUSE_MIN_CHARS == 12

    # Still not a fragment: "Sí," alone waits for the sentence it belongs to.
    assert SentenceChunker().feed("Sí, ") == ()


def test_an_unpunctuated_first_sentence_is_cut_before_it_grows_long() -> None:
    """Node 5.4: no clause and no sentence end — the first chunk must not be the whole sentence."""
    chunker = SentenceChunker()
    text = (
        "The reason the folder moved is that the backup ran overnight and the sync client "
        "renamed every path it could not reconcile with the previous snapshot."
    )

    released = chunker.feed(text)

    assert len(released) >= 1
    first = released[0]
    assert len(first) <= FIRST_CHUNK_SOFT_CHARS
    assert text.startswith(first)
    assert not first.endswith(" ")
    assert len(first.split()) >= MIN_CHUNK_WORDS


def test_a_short_unpunctuated_text_still_waits_for_its_sentence() -> None:
    """The fallback: under the soft cap, a sentence with no punctuation yet is not cut."""
    chunker = SentenceChunker()

    assert chunker.feed("The folder is on the desk") == ()
    assert chunker.pending == "The folder is on the desk"
    assert chunker.feed(".") == ("The folder is on the desk.",)


def test_the_soft_cut_is_the_first_chunk_only() -> None:
    chunker = SentenceChunker()

    released = chunker.feed("word " * 30)

    assert len(released) == 1, "only the first chunk is shaped by the soft cap"
    assert len(released[0]) <= FIRST_CHUNK_SOFT_CHARS
    # What is left stays pending until a boundary or the hard cap, never a second soft cut.
    assert chunker.pending
    assert len(chunker.pending) > FIRST_CHUNK_SOFT_CHARS - len("word ")


def test_a_short_opening_sentence_does_not_hide_the_next_clause() -> None:
    """6.2 turn 4: "¡Hola! Perfecto, …" — "¡Hola!" is too short to speak on its own, so the comma
    of the sentence after it must still shape the first chunk (before 5.4 the first chunk waited
    for the 60-character soft cut and cost 3.1 s of audio in one synthesis pass)."""
    chunker = SentenceChunker()
    text = "¡Hola! Perfecto, todo se escucha claro por aquí - la prueba de voz."

    released = chunker.feed(text)

    assert released[0] == "¡Hola! Perfecto,"
    assert len(released[0]) < FIRST_CHUNK_SOFT_CHARS


def test_a_real_62_first_sentence_stays_short() -> None:
    """One of the ten 6.2 replies opened with this (the flag emoji is in the 6.2 log).

    The sentence is longer than the soft cap, so the first chunk is shaped instead of being the
    whole sentence — the accept for node 5.4 is ``first segment length <= FIRST_CHUNK_SOFT_CHARS``.
    """
    text = "Paris is the capital of France 🇫🇷 and the largest city in the country."
    chunker = SentenceChunker()

    released = chunker.feed(text)

    assert released, "the first chunk must be released as soon as it is long enough"
    assert len(released[0]) <= FIRST_CHUNK_SOFT_CHARS
    # The flag emoji is dropped from the spoken chunk (S2), so the segment is no longer a literal
    # prefix of the displayed text; the cut is still at a word boundary of the sanitised text.
    spoken = "Paris is the capital of France and the largest city in the country."
    assert "\U0001f1eb\U0001f1f7" not in released[0]
    assert spoken.startswith(released[0] + " "), "the cut is at a word boundary"


# --------------------------------------------------------------------------- voices


def test_voice_language_reads_the_model_prefix() -> None:
    assert voice_language("af_heart") == "en-us"
    assert voice_language("bf_emma") == "en-gb"
    assert voice_language("ef_dora") == "es"
    assert voice_language("xy_nobody") is None


def test_group_voices_groups_by_language_in_a_stable_order() -> None:
    groups = group_voices(ALL_VOICES)

    assert [group.language for group in groups] == ["en-us", "en-gb", "es", "fr-fr"]
    assert groups[2].label == "Spanish"
    assert groups[2].voices == ("ef_dora", "em_alex", "em_santa")
    assert group_voices(("unknown",)) == ()


def test_the_default_voice_resolves_to_itself() -> None:
    choice = resolve_voice(default="af_heart", available=ALL_VOICES)

    assert choice == VoiceChoice(voice="af_heart", language="en-us", note=None)


def test_an_unknown_voice_falls_back_with_a_note() -> None:
    """A hand-edited or stale id must not crash a turn — and must be visible."""
    choice = resolve_voice(default="af_nope", available=ALL_VOICES)

    assert choice.voice == DEFAULT_VOICE
    assert choice.note is not None and "af_nope" in choice.note


def test_a_spanish_turn_uses_the_spanish_override() -> None:
    choice = resolve_voice(
        default="af_heart",
        spanish="em_alex",
        spoken_language="es",
        available=ALL_VOICES,
    )

    assert choice == VoiceChoice(voice="em_alex", language="es", note=None)


def test_a_blank_override_inherits_the_default() -> None:
    choice = resolve_voice(
        default="bf_emma", english="", spoken_language="en", available=ALL_VOICES
    )

    assert choice.voice == "bf_emma"
    assert choice.language == "en-gb"


def test_an_english_voice_cannot_read_spanish() -> None:
    """The settings may say ``af_heart`` for Spanish; phonemizing Spanish for an English voice
    would be noise, so the per-language default wins — with a note."""
    choice = resolve_voice(default="af_heart", spoken_language="es", available=ALL_VOICES)

    assert choice == VoiceChoice(
        voice="ef_dora",
        language="es",
        note="voice 'af_heart' cannot speak es; using ef_dora",
    )


def test_without_a_model_the_configured_voice_is_trusted() -> None:
    choice = resolve_voice(default="ef_dora", available=())

    assert choice.voice == "ef_dora"
    assert choice.language == "es"


# --------------------------------------------------------------------------- the model


def _write_model(directory: Path, *, model: bool = True, voices: bool = True) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if model:
        (directory / KOKORO_MODEL_FILE).write_bytes(b"stub")
    if voices:
        (directory / KOKORO_VOICES_FILE).write_bytes(b"stub")
    return directory


def test_missing_weights_name_the_prefetch_command(tmp_path: Path) -> None:
    with pytest.raises(TtsModelError) as excinfo:
        load_kokoro(_write_model(tmp_path / "kokoro", voices=False))

    message = str(excinfo.value)
    assert KOKORO_VOICES_FILE in message
    assert "allice_core.voice.prefetch --kind tts" in message


def test_loading_warms_the_model_and_reports_what_it_got(tmp_path: Path) -> None:
    kokoro = FakeKokoro()
    loaded: list[tuple[str, str]] = []

    def factory(model: str, voices: str) -> FakeKokoro:
        loaded.append((model, voices))
        return kokoro

    # The Spanish G2P is warmed too (node 5.4); inject a fake so the suite never loads espeak.
    tts = load_kokoro(
        _write_model(tmp_path / "kokoro"),
        factory=factory,
        g2p_factory=lambda language: lambda text: ("ola", None),
    )

    assert loaded == [
        (
            str(tmp_path / "kokoro" / KOKORO_MODEL_FILE),
            str(tmp_path / "kokoro" / KOKORO_VOICES_FILE),
        )
    ]
    assert tts.backend.model == "82m"
    assert tts.backend.voices == len(ALL_VOICES)
    assert "kokoro 82m" in tts.backend.detail
    assert kokoro.creates and kokoro.creates[0]["voice"] == DEFAULT_VOICE, "warmup ran"


def test_loading_warms_the_spanish_g2p_once(tmp_path: Path) -> None:
    """Node 5.4: the multi-second ``EspeakG2P("es")`` build happens at boot, not on turn one."""
    built: list[str] = []
    calls: list[tuple[str, str]] = []

    def g2p_factory(language: str) -> Callable[[str], tuple[str, None]]:
        built.append(language)

        def phonemize(text: str) -> tuple[str, None]:
            calls.append((language, text))
            return "ola", None

        return phonemize

    load_kokoro(
        _write_model(tmp_path / "kokoro"),
        factory=lambda *_: FakeKokoro(),
        g2p_factory=g2p_factory,
    )

    assert built == ["es"], "the Spanish backend is built exactly once, at load"
    assert calls == [("es", PREVIEW_TEXTS["es"])], "and exercised once, so espeak is resident"


def test_a_machine_without_espeak_still_loads(tmp_path: Path) -> None:
    """The warm-up is a cost, not a requirement: English must keep working when it fails."""

    def broken(language: str) -> Callable[[str], tuple[str, None]]:
        raise RuntimeError("no espeak-ng on this machine")

    tts = load_kokoro(
        _write_model(tmp_path / "kokoro"),
        factory=lambda *_: FakeKokoro(),
        g2p_factory=broken,
    )

    assert tts.available is True
    assert tts.backend.voices == len(ALL_VOICES)


def test_a_model_that_returns_no_voices_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(TtsModelError, match="empty"):
        load_kokoro(_write_model(tmp_path / "kokoro"), factory=lambda *_: FakeKokoro(voices=()))


def test_a_warmup_that_produces_nothing_is_an_error(tmp_path: Path) -> None:
    class Silent(FakeKokoro):
        def create(self, text: str, **kwargs: object) -> tuple[Float32Array, int]:
            return np.zeros(0, dtype=np.float32), RATE

    with pytest.raises(TtsModelError, match="no audio"):
        load_kokoro(_write_model(tmp_path / "kokoro"), factory=lambda *_: Silent())


def test_the_factory_asks_for_the_cuda_provider_when_onnxruntime_offers_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Node 5.3 lever 1: Kokoro's session runs on the GPU, and the provider list proves it."""
    import kokoro_onnx
    import onnxruntime as ort

    from allice_core.voice import tts as tts_module

    seen: dict[str, object] = {}

    class FakeSession:
        def __init__(self, path: str, providers: list[str] | None = None, **_: object) -> None:
            seen["path"] = path
            seen["providers"] = list(providers or ())

        def get_providers(self) -> list[str]:
            return ["CUDAExecutionProvider", "CPUExecutionProvider"]

    class FakeKokoro:
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen["direct"] = (args, kwargs)

        @classmethod
        def from_session(cls, session: object, voices_path: str) -> str:
            seen["session"] = session
            seen["voices"] = voices_path
            return "kokoro-on-cuda"

    monkeypatch.setattr(
        ort, "get_available_providers", lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"]
    )
    monkeypatch.setattr(ort, "InferenceSession", FakeSession)
    monkeypatch.setattr(kokoro_onnx, "Kokoro", FakeKokoro)

    assert tts_module.default_kokoro_factory("kokoro.onnx", "voices.bin") == "kokoro-on-cuda"
    assert seen["providers"] == ["CUDAExecutionProvider", "CPUExecutionProvider"]
    assert seen["voices"] == "voices.bin"
    assert seen["path"] == "kokoro.onnx"
    assert "direct" not in seen, "the library's own constructor would let it pick the CPU"


def test_the_factory_keeps_the_library_default_without_cuda(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import kokoro_onnx
    import onnxruntime as ort

    from allice_core.voice import tts as tts_module

    built: list[tuple[str, str]] = []

    class FakeKokoro:
        def __init__(self, model_path: str, voices_path: str) -> None:
            built.append((model_path, voices_path))

    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    monkeypatch.setattr(kokoro_onnx, "Kokoro", FakeKokoro)

    assert isinstance(tts_module.default_kokoro_factory("kokoro.onnx", "voices.bin"), FakeKokoro)
    assert built == [("kokoro.onnx", "voices.bin")]


def test_a_cuda_session_that_cannot_start_falls_back_to_the_cpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A listed provider that cannot load (a missing DLL) must cost the GPU, not synthesis."""
    import kokoro_onnx
    import onnxruntime as ort

    from allice_core.voice import tts as tts_module

    built: list[tuple[str, str]] = []

    class FakeKokoro:
        def __init__(self, model_path: str, voices_path: str) -> None:
            built.append((model_path, voices_path))

    def refuse(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("cublasLt64_12.dll is missing")

    monkeypatch.setattr(
        ort, "get_available_providers", lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"]
    )
    monkeypatch.setattr(ort, "InferenceSession", refuse)
    monkeypatch.setattr(kokoro_onnx, "Kokoro", FakeKokoro)

    assert isinstance(tts_module.default_kokoro_factory("kokoro.onnx", "voices.bin"), FakeKokoro)
    assert built == [("kokoro.onnx", "voices.bin")], "the CPU session keeps synthesis working"


def test_a_session_that_silently_loses_cuda_is_not_reported_as_gpu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ONNX Runtime drops a provider it cannot load; the session is still good, so use it."""
    import kokoro_onnx
    import onnxruntime as ort

    from allice_core.voice import tts as tts_module

    seen: dict[str, object] = {}

    class FakeSession:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            return None

        def get_providers(self) -> list[str]:
            return ["CPUExecutionProvider"]

    class FakeKokoro:
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen["direct"] = (args, kwargs)

        @classmethod
        def from_session(cls, session: object, voices_path: str) -> str:
            seen["session"] = session
            return f"kokoro-on-{','.join(session.get_providers())}"  # type: ignore[attr-defined]

    monkeypatch.setattr(
        ort, "get_available_providers", lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"]
    )
    monkeypatch.setattr(ort, "InferenceSession", FakeSession)
    monkeypatch.setattr(kokoro_onnx, "Kokoro", FakeKokoro)

    assert tts_module.default_kokoro_factory("kokoro.onnx", "voices.bin") == (
        "kokoro-on-CPUExecutionProvider"
    )
    assert "direct" not in seen, "the built session is reused instead of loading the graph twice"


async def test_the_english_path_uses_the_builtin_tokenizer() -> None:
    kokoro = FakeKokoro()
    tts = tts_for(kokoro)

    async for _samples, _rate in tts.synthesise("Hello there.", VoiceChoice("af_heart", "en-us")):
        pass

    assert kokoro.streams == [
        {"text": "Hello there.", "voice": "af_heart", "lang": "en-us", "is_phonemes": False}
    ]


async def test_an_empty_sentence_never_reaches_the_model() -> None:
    kokoro = FakeKokoro()
    tts = tts_for(kokoro)

    chunks = [chunk async for chunk in tts.synthesise("   ", VoiceChoice("af_heart", "en-us"))]

    assert chunks == []
    assert kokoro.streams == []


async def test_the_spanish_path_phonemizes_with_misaki_and_sets_is_phonemes() -> None:
    kokoro = FakeKokoro()
    calls: list[tuple[str, str]] = []

    def g2p_factory(language: str) -> Callable[[str], tuple[str, None]]:
        def phonemize(text: str) -> tuple[str, None]:
            calls.append((language, text))
            return "ola, esto es una prueba", None

        return phonemize

    tts = tts_for(kokoro, g2p_factory=g2p_factory)
    chunks = [
        chunk
        async for chunk in tts.synthesise("Hola, esto es una prueba", VoiceChoice("ef_dora", "es"))
    ]

    assert calls == [("es", "Hola, esto es una prueba")]
    assert kokoro.streams[0]["is_phonemes"] is True
    assert kokoro.streams[0]["text"] == "ola, esto es una prueba"
    assert kokoro.streams[0]["voice"] == "ef_dora"
    assert chunks, "the phonemes still produce audio"


async def test_one_g2p_per_language_and_a_cache_in_front_of_it() -> None:
    """Node 5.4: ``EspeakG2P`` costs ~1.3-1.6 s to build; the same text twice is free."""
    kokoro = FakeKokoro()
    built: list[str] = []
    calls: list[tuple[str, str]] = []

    def g2p_factory(language: str) -> Callable[[str], tuple[str, None]]:
        built.append(language)

        def phonemize(text: str) -> tuple[str, None]:
            calls.append((language, text))
            return f"{language}:{text}", None

        return phonemize

    tts = tts_for(kokoro, g2p_factory=g2p_factory)
    for _ in range(2):
        async for _samples, _rate in tts.synthesise(
            "Hola, esto es una prueba", VoiceChoice("ef_dora", "es")
        ):
            pass

    assert built == ["es"], "one G2P per language, built on first use"
    assert calls == [("es", "Hola, esto es una prueba")], "the repeat is served from the cache"
    assert len(kokoro.streams) == 2, "both passes still synthesise"

    async for _samples, _rate in tts.synthesise("Bonjour", VoiceChoice("ff_siwis", "fr-fr")):
        pass
    assert built == ["es", "fr-fr"], "another language gets its own backend"


def test_the_phoneme_cache_is_bounded_and_keeps_the_newest() -> None:
    calls: list[str] = []

    def g2p_factory(language: str) -> Callable[[str], tuple[str, None]]:
        def phonemize(text: str) -> tuple[str, None]:
            calls.append(text)
            return text, None

        return phonemize

    tts = tts_for(FakeKokoro(), g2p_factory=g2p_factory)
    texts = [f"frase {index}" for index in range(PHONEME_CACHE_ENTRIES)]
    for text in texts:
        tts.phonemes(text, "es")
    assert len(calls) == PHONEME_CACHE_ENTRIES

    tts.phonemes(texts[-1], "es")
    assert len(calls) == PHONEME_CACHE_ENTRIES, "a cached phrase does not touch espeak again"

    tts.phonemes("una frase nueva", "es")
    assert len(calls) == PHONEME_CACHE_ENTRIES + 1, "a new phrase evicts the oldest entry"

    tts.phonemes(texts[0], "es")
    assert len(calls) == PHONEME_CACHE_ENTRIES + 2, "the evicted phrase had to be phonemized again"

    tts.phonemes(texts[-1], "es")
    assert len(calls) == PHONEME_CACHE_ENTRIES + 2, "the newest phrase is still cached"


# --------------------------------------------------------------------------- the player


async def test_playback_streams_one_chunk_per_sentence_and_meters_each_block() -> None:
    bus = EventBus()
    sink = FakeSink()
    player = SpeechPlayer(bus, tts_for(FakeKokoro(seconds=0.5, blocks=1)), sink)

    with bus.subscribe() as queue:
        await player.speak(
            "turn-1",
            sentences("First sentence here.", "Second sentence here."),
            VoiceChoice("af_heart", "en-us"),
        )
        events = drain(queue)

    names = [event.name for event in events]
    assert names[0] == TTS_START
    assert names[-1] == TTS_END
    assert names.count(TTS_CHUNK) == 2
    assert names.count(TTS_RMS) == 20, "2 x 0.5 s of audio at one reading per 50 ms block"
    assert events[0].payload == {"turnId": "turn-1", "voice": "af_heart", "sampleRate": RATE}
    chunks = [event.payload for event in events if event.name == TTS_CHUNK]
    assert [chunk["index"] for chunk in chunks] == [0, 1]
    assert all(chunk["durationMs"] == 500 for chunk in chunks)

    levels = [event.payload for event in events if event.name == TTS_RMS]
    assert all(level["turnId"] == "turn-1" for level in levels)
    assert all(level["value"] == pytest.approx(0.5, abs=1e-6) for level in levels)
    assert [level["t"] for level in levels[:3]] == [0.05, 0.1, 0.15]
    assert sink.rates == [RATE]
    assert sink.drains == 1
    assert sink.played_seconds == pytest.approx(1.0, abs=0.01)


async def test_the_meter_tracks_real_amplitude_not_a_constant() -> None:
    """A ramping block must produce a rising RMS series (this is the avatar's mouth curve)."""
    bus = EventBus()
    sink = FakeSink()

    class Ramp(FakeKokoro):
        def create_stream(
            self,
            text: str,
            *,
            voice: str | Float32Array,
            lang: str = "en-us",
            is_phonemes: bool = False,
            **_ignored: object,
        ) -> AsyncIterator[tuple[Float32Array, int]]:
            ramp = np.linspace(0.0, 1.0, RATE // 2, dtype=np.float32)

            async def stream() -> AsyncIterator[tuple[Float32Array, int]]:
                yield ramp, RATE

            return stream()

    player = SpeechPlayer(bus, tts_for(Ramp()), sink)
    with bus.subscribe() as queue:
        await player.speak("turn", sentences("ramp"), VoiceChoice("af_heart", "en-us"))
        levels = [
            float(event.payload["value"])  # type: ignore[arg-type]
            for event in drain(queue)
            if event.name == TTS_RMS
        ]

    assert len(levels) == 10
    assert levels == sorted(levels), "a ramp must produce a monotonically rising series"


async def test_no_audio_means_no_tts_start(tmp_path: Path) -> None:
    """An empty reply must not publish a start/end pair the avatar would have to guess about."""
    bus = EventBus()
    sink = FakeSink()
    player = SpeechPlayer(bus, tts_for(FakeKokoro()), sink)

    with bus.subscribe() as queue:
        await player.speak("turn", sentences(), VoiceChoice("af_heart", "en-us"))
        events = drain(queue)

    assert events == []
    assert sink.rates == []


async def test_leading_device_silence_does_not_stamp_the_first_audio_mark(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Silence is metered as 0.0 frames now, but ``tts_first`` is still the first *spoken* block
    (``latency.py``: a silent turn has no ``tts_first_ms`` and must not count as a zero)."""
    bus = EventBus()

    class LeadingSilenceSink(FakeSink):
        def write(self, samples: Float32Array) -> None:
            if self._on_level is not None:
                self._on_level(0.0)
            super().write(samples)

    sink = LeadingSilenceSink()
    player = SpeechPlayer(bus, tts_for(FakeKokoro(seconds=0.5, blocks=1)), sink)
    stamped_at: list[int] = []
    monkeypatch.setattr(
        player,
        "_mark_latency",
        lambda turn_id, mark: stamped_at.append(len(sink.levels))
        if mark == "tts_first"
        else None,
    )

    with bus.subscribe() as queue:
        await player.speak("turn-1", sentences("one sentence"), VoiceChoice("af_heart", "en-us"))
        drain(queue)

    assert stamped_at == [1], "the stamp must land on the first spoken block, not the silent one"


async def test_stop_discards_queued_audio_and_abandons_synthesis() -> None:
    """Barge-in: the device queue is emptied and no further chunk is written."""
    bus = EventBus()
    sink = FakeSink()
    produced: list[str] = []

    class Slow(FakeKokoro):
        def create_stream(
            self,
            text: str,
            *,
            voice: str | Float32Array,
            lang: str = "en-us",
            is_phonemes: bool = False,
            **_ignored: object,
        ) -> AsyncIterator[tuple[Float32Array, int]]:
            async def stream() -> AsyncIterator[tuple[Float32Array, int]]:
                for index in range(6):
                    await asyncio.sleep(0.01)
                    produced.append(f"{text}:{index}")
                    yield np.full(RATE // 20, 0.3, dtype=np.float32), RATE

            return stream()

    player = SpeechPlayer(bus, tts_for(Slow()), sink)
    task = asyncio.create_task(
        player.speak(
            "turn",
            sentences("One sentence here.", "Two sentence here.", "Three sentence here."),
            VoiceChoice("af_heart", "en-us"),
        )
    )
    await asyncio.sleep(0.05)
    await player.stop()
    await asyncio.wait_for(task, timeout=2.0)

    assert sink.aborts >= 1
    assert sink.written == [], "the queued audio was discarded"
    assert len(produced) < 18, "synthesis stopped early instead of finishing the turn"
    assert player.playing is False


async def test_a_preview_speaks_the_sample_in_the_choices_language() -> None:
    bus = EventBus()
    sink = FakeSink()
    kokoro = FakeKokoro()
    player = SpeechPlayer(
        bus,
        tts_for(kokoro, g2p_factory=lambda language: lambda text: ("ola, esto es", None)),
        sink,
    )

    await player.preview(VoiceChoice("ef_dora", "es"), turn_id="preview")

    assert kokoro.streams[0]["voice"] == "ef_dora"
    assert kokoro.streams[0]["is_phonemes"] is True
    assert kokoro.streams[0]["text"] == "ola, esto es"
    assert PREVIEW_TEXTS["es"] != PREVIEW_TEXTS["en"], "each language has its own sample"


async def test_every_playback_path_reports_its_boundaries_to_the_listener() -> None:
    """Node 5.4: the echo guard is told by the player, so a preview is not invisible to it."""
    bus = EventBus()
    sink = FakeSink()
    seen: list[str] = []
    player = SpeechPlayer(
        bus,
        tts_for(FakeKokoro(seconds=0.1, blocks=1)),
        sink,
        on_playback=seen.append,
    )

    await player.speak(
        "turn-1", sentences("One short sentence."), VoiceChoice("af_heart", "en-us")
    )
    assert seen == ["start", "end"]

    seen.clear()
    await player.preview(VoiceChoice("af_heart", "en-us"))
    assert seen == ["start", "end"], "preview goes through speak, so the guard sees it too"


async def test_a_stopped_playback_still_reports_its_end() -> None:
    bus = EventBus()
    sink = FakeSink()
    seen: list[str] = []
    player = SpeechPlayer(bus, tts_for(FakeKokoro()), sink, on_playback=seen.append)

    task = asyncio.create_task(
        player.speak("turn-1", sentences("A long sentence here."), VoiceChoice("af_heart", "en-us"))
    )
    await asyncio.sleep(0)
    await player.stop()
    await asyncio.wait_for(task, 2.0)

    assert seen == ["start", "end"], "barge-in starts the echo tail too"


async def test_the_queue_is_bounded_so_a_fast_model_cannot_outrun_the_device() -> None:
    assert PLAYBACK_QUEUE_CHUNKS >= 1


# --------------------------------------------------------------------------- the device


def test_the_sink_callback_fills_from_the_queue_and_meters_silence_as_zero() -> None:
    sink = SoundDeviceSink(block_seconds=RMS_INTERVAL_SECONDS)
    levels: list[float] = []
    sink._sample_rate = RATE
    sink._on_level = levels.append

    outdata = np.zeros((1200, 1), dtype=np.float32)
    sink.write(np.full(1800, 0.5, dtype=np.float32))
    sink._callback(outdata, 1200, None, None)
    assert levels == [pytest.approx(0.5, abs=1e-6)]
    assert outdata[0, 0] == pytest.approx(0.5)

    # The tail of the same chunk fills 600 frames, then the block is padded with silence.
    sink._callback(outdata, 1200, None, None)
    assert levels == [pytest.approx(0.5, abs=1e-6)] * 2
    assert outdata[1100, 0] == 0.0

    # Nothing queued: the block is still *played* silence, and the meter must say so — a missing
    # reading here is what stalls the avatar's mouth clock through the synthesis gaps between
    # sentences. The consumer is promised one frame per block, silence included.
    sink._callback(outdata, 1200, None, None)
    assert levels == [pytest.approx(0.5, abs=1e-6)] * 2 + [0.0]


def test_abort_empties_the_sink_queue() -> None:
    sink = SoundDeviceSink()
    sink.write(np.ones(480, dtype=np.float32))
    sink.abort()

    outdata = np.zeros((600, 1), dtype=np.float32)
    sink._callback(outdata, 600, None, None)

    assert not outdata.any()


# --------------------------------------------------------------------------- real GPU


def _has_kokoro_files() -> bool:
    from allice_core.voice.assets import discover_assets

    return discover_assets().tts is not None


requires_tts = pytest.mark.skipif(
    not _has_kokoro_files(),
    reason=(
        "kokoro weights are not prefetched (uv run python -m allice_core.voice.prefetch --kind tts)"
    ),
)


@pytest.mark.gpu
@requires_tts
def test_the_real_model_speaks_english_and_reports_a_real_voice_list() -> None:
    from allice_core.voice.assets import discover_assets

    assets = discover_assets()
    assert assets.tts is not None
    tts = load_kokoro(assets.tts)

    assert tts.backend.voices >= 50
    assert {"af_heart", "ef_dora", "em_alex"} <= set(tts.voices)
    groups = tts.groups()
    assert any(group.language == "es" for group in groups)

    samples, rate = asyncio.run(_first_chunk(tts, "This is Allice speaking.", "af_heart", "en-us"))
    assert rate == RATE
    assert samples.size > 0
    assert float(np.max(np.abs(samples))) > 0.01, "the audio is not silence"


@pytest.mark.gpu
@requires_tts
def test_the_real_model_speaks_spanish_through_the_misaki_g2p_path() -> None:
    from allice_core.voice.assets import discover_assets

    assets = discover_assets()
    assert assets.tts is not None
    tts = load_kokoro(assets.tts)

    phonemes = tts.phonemes("Hola, esto es una prueba de voz en español.", "es")
    assert phonemes
    samples, rate = asyncio.run(
        _first_chunk(tts, "Hola, esto es una prueba de voz en español.", "ef_dora", "es")
    )
    assert rate == RATE
    assert samples.size > 0
    assert math.isfinite(float(np.mean(samples)))


async def _first_chunk(
    tts: KokoroTts, text: str, voice: str, language: str
) -> tuple[Float32Array, int]:
    async for samples, rate in tts.synthesise(text, VoiceChoice(voice, language)):
        return np.asarray(samples, dtype=np.float32), int(rate)
    raise AssertionError("the model produced no audio")
