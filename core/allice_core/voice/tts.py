"""Kokoro-82M synthesis, sentence-level streaming, and playback through one output device.

The shape of this module follows the loop's needs rather than the library's:

* :class:`SentenceChunker` is the **streaming rule**, and it is pure: reply deltas in, finished
  sentences out. Kokoro's :meth:`~kokoro_onnx.Kokoro.create_stream` yields one audio chunk per
  phoneme *batch*, and its batches are sentences — so the sentence is the streaming unit, and the
  chunker is what decides when a sentence is complete while the model is still typing. A segment
  is only released at punctuation once it is worth speaking (:data:`MIN_CHUNK_WORDS` words or
  :data:`MIN_CHUNK_CHARS` characters); :meth:`SentenceChunker.flush` releases the tail at
  ``reply.done``. Its output is also the one place where the *spoken* text diverges from the
  displayed reply: markdown emphasis, mood tags, URLs and emojis are rewritten by
  :func:`_sanitise`, which the chat window never sees.
* :class:`KokoroTts` is the **model policy**: voices by id, ``lang`` for English, and the misaki
  espeak G2P path with ``is_phonemes=True`` for everything else (Kokoro's built-in tokenizer only
  covers en-us/en-gb). One model, loaded once at boot; nothing here downloads.
* :class:`PlaybackSink` / :class:`SoundDeviceSink` are the **device seam**. The sink is
  callback-driven with a fixed 50 ms block, which is what makes three things true at once:
  ``tts.rms`` is metered off the hardware clock (~20 Hz, independent of how fast synthesis runs),
  playback cannot underrun while a sentence is being synthesized, and :meth:`abort` discards the
  queued audio instantly (barge-in) instead of waiting for it to play out.
* :class:`SpeechPlayer` is the **pipeline**: a bounded synthesis→playback queue so a slow synth
  pass for sentence *n+1* overlaps playback of sentence *n* (without ever awaiting slow work
  *between* a generator's yields), ``tts.start``/``tts.chunk``/``tts.end`` on the bus, and one
  ``tts.rms`` per played block.

Voice selection is deliberately separate from synthesis (:func:`resolve_voice`): the settings say
which voice the user wants, the STT layer says which language the turn is in, and the answer is a
:class:`VoiceChoice` that also carries the *note* shown when a fallback happened (an unknown id, or
a voice that cannot speak that language). A wrong voice must never crash a turn.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Protocol

import numpy as np

from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    TTS_CHUNK,
    TTS_END,
    TTS_RMS,
    TTS_START,
    TtsChunk,
    TtsEnd,
    TtsRms,
    TtsStart,
)
from allice_core.voice.assets import KOKORO_MODEL_FILE, KOKORO_VOICES_FILE
from allice_core.voice.audio import Float32Array
from allice_core.voice.capture import DeviceBackend, import_sounddevice, resolve_output_index
from allice_core.voice.latency import LatencyMark, LatencyRecorder

__all__ = [
    "CLAUSE_MIN_CHARS",
    "CLAUSE_MIN_WORDS",
    "DEFAULT_VOICE",
    "DEFAULT_VOICES",
    "FIRST_CHUNK_SOFT_CHARS",
    "FIRST_CLAUSE_MIN_CHARS",
    "FIRST_CLAUSE_MIN_WORDS",
    "KOKORO_PROVIDERS",
    "KOKORO_SAMPLE_RATE",
    "MAX_CHUNK_CHARS",
    "MIN_CHUNK_CHARS",
    "MIN_CHUNK_WORDS",
    "PHONEME_CACHE_ENTRIES",
    "PLAYBACK_QUEUE_CHUNKS",
    "PREVIEW_TEXTS",
    "RMS_INTERVAL_SECONDS",
    "KokoroTts",
    "PlaybackSink",
    "SentenceChunker",
    "SoundDeviceSink",
    "SpeechPlayer",
    "TtsBackend",
    "TtsModelError",
    "VoiceChoice",
    "VoiceGroup",
    "default_kokoro_factory",
    "group_voices",
    "load_kokoro",
    "resolve_voice",
    "voice_language",
]

logger = logging.getLogger(__name__)

#: Voice the sub-plan makes the default for English (the same literal as in ``settings.ts``).
DEFAULT_VOICE: Final = "af_heart"

#: Per-language default, used when the configured voice cannot speak the turn's language.
DEFAULT_VOICES: Final[dict[str, str]] = {"en": DEFAULT_VOICE, "es": "ef_dora"}

#: Kokoro-82M synthesises at 24 kHz (``kokoro_onnx.SAMPLE_RATE``), mono float32.
KOKORO_SAMPLE_RATE: Final = 24_000

#: Execution providers the session asks for, best first. The CPU entry stays in the list on
#: purpose: ONNX Runtime drops a provider it cannot load instead of raising, so a machine without
#: a working CUDA stack still gets a usable CPU session (which ``ttsDetail`` reports as degraded).
KOKORO_PROVIDERS: Final[tuple[str, ...]] = ("CUDAExecutionProvider", "CPUExecutionProvider")

#: A candidate segment must be worth a synthesis pass: three words, or 24 characters.
MIN_CHUNK_WORDS: Final = 3
MIN_CHUNK_CHARS: Final = 24

#: The **first** chunk may also end at a clause boundary (see :data:`_CLAUSE_ENDS`), because time
#: to first audio is paid by the first synthesis pass and a clause is a fraction of a sentence.
#: The 5.3 bar (five words / 32 characters, still exported below) was too high for real reply text:
#: a live 6.2 turn left "De nada," and a long unpunctuated sentence on the whole-sentence path and
#: paid 1.2-1.6 s for the first chunk. Node 5.4 lowered it to two words / twelve characters — the
#: smallest fragment that does not sound clipped — as a **first-chunk-only** bar.
FIRST_CLAUSE_MIN_WORDS: Final = 2
FIRST_CLAUSE_MIN_CHARS: Final = 12

#: Hard cap for the *first* chunk when the text reaches no clause or sentence boundary at all (a
#: model writing one long sentence): past this length the chunk is cut at the last space before it,
#: so time-to-first-audio cannot track the first sentence's length. Later chunks keep the sentence
#: rule, which is what keeps the speech from sounding chopped.
FIRST_CHUNK_SOFT_CHARS: Final = 60

#: Superseded by :data:`FIRST_CLAUSE_MIN_*` in node 5.4 (kept so the 5.3 constants keep their
#: meaning for any importer, and as the record of the bar the live run disproved).
CLAUSE_MIN_WORDS: Final = 5
CLAUSE_MIN_CHARS: Final = 32

#: Hard cap for a stream that never punctuates (a URL, a list read aloud): the first chunk must
#: still arrive, so an over-long buffer is cut at the last word boundary before this length.
MAX_CHUNK_CHARS: Final = 220

#: ``tts.rms`` cadence. 50 ms → 20 Hz, and it doubles as the device block size.
RMS_INTERVAL_SECONDS: Final = 0.05

#: How many synthesized chunks may wait for playback. Two is enough to hide a slow synthesis pass
#: and small enough that barge-in never leaves more than a second of audio to discard.
PLAYBACK_QUEUE_CHUNKS: Final = 2

#: What the Voice tab's preview button says, in the voice's own language.
PREVIEW_TEXTS: Final[dict[str, str]] = {
    "en": "Hi, I'm Allice. This is how I sound.",
    "es": "Hola, soy Allice. Así suena mi voz.",
}

#: How many phonemized ``(language, text)`` pairs are kept. Espeak is the one part of synthesis
#: that is not on the GPU, and the list is tiny next to the model: a repeated preview or a clause
#: the model repeats is served from memory instead of a fresh espeak pass.
PHONEME_CACHE_ENTRIES: Final = 32

#: Sentence-ending punctuation. A decimal point is excluded by the look-ahead rule in
#: :meth:`SentenceChunker._boundary`.
_STRONG_ENDS: Final = ".!?…\n"

#: Clause punctuation, used **only** for the first chunk: commas, semicolons, colons and dashes.
#: The boundary is just past the mark, and a clause can never cross a sentence end (the scan stops
#: at the first ``_STRONG_ENDS`` character), so this narrows the first chunk and leaves every later
#: segment on the sentence rule.
_CLAUSE_ENDS: Final = ",;:—"

#: Kokoro's voice ids start with a two-letter language/gender prefix (``af_`` = American female,
#: ``ef_`` = Spanish female). The prefix is the only language metadata the model ships, so the
#: picker groups by it and synthesis derives its language path from it.
VOICE_LANGUAGES: Final[dict[str, tuple[str, str]]] = {
    "a": ("en-us", "English (American)"),
    "b": ("en-gb", "English (British)"),
    "e": ("es", "Spanish"),
    "f": ("fr-fr", "French"),
    "h": ("hi", "Hindi"),
    "i": ("it", "Italian"),
    "j": ("ja", "Japanese"),
    "p": ("pt-br", "Portuguese (Brazilian)"),
    "z": ("zh", "Chinese"),
}

#: espeak language names for the G2P path (espeak spells a few of them differently).
_ESPEAK_LANGUAGES: Final[dict[str, str]] = {
    "en-us": "en-us",
    "en-gb": "en-gb",
    "es": "es",
    "fr-fr": "fr-fr",
    "hi": "hi",
    "it": "it",
    "ja": "ja",
    "pt-br": "pt",
    "zh": "cmn",
}


class TtsModelError(RuntimeError):
    """The Kokoro graph or voices are not installed, or could not be loaded."""


@dataclass(frozen=True, slots=True)
class TtsBackend:
    """What actually loaded — the numbers ``/voice/status`` and the logs report."""

    model: str
    voices: int
    providers: tuple[str, ...] = ()

    @property
    def detail(self) -> str:
        """One human-readable line: model, voice count and the ONNX execution provider."""
        provider = ", ".join(self.providers) if self.providers else "onnxruntime"
        return f"kokoro {self.model} ({self.voices} voices, {provider})"


@dataclass(frozen=True, slots=True)
class VoiceGroup:
    """The voices of one language, as the Settings picker groups them."""

    language: str
    label: str
    voices: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VoiceChoice:
    """The voice a turn is spoken with, plus why it may not be the configured one."""

    voice: str
    language: str
    note: str | None = None


def voice_language(voice: str) -> str | None:
    """Language of a Kokoro voice id (``"ef_dora"`` → ``"es"``), or ``None`` if unknown."""
    prefix = voice.strip()[:1].lower()
    entry = VOICE_LANGUAGES.get(prefix)
    return entry[0] if entry is not None else None


def group_voices(voices: Iterable[str]) -> tuple[VoiceGroup, ...]:
    """Group the model's own voice list by language, in a stable order.

    The list comes from ``Kokoro.get_voices()`` — never a hardcoded one — so a model update that
    adds voices updates the picker. An id with an unknown prefix is dropped rather than guessed.
    """
    buckets: dict[str, list[str]] = {}
    for voice in voices:
        language = voice_language(voice)
        if language is None:
            continue
        buckets.setdefault(language, []).append(voice)
    groups: list[VoiceGroup] = []
    for prefix in VOICE_LANGUAGES:
        language, label = VOICE_LANGUAGES[prefix]
        members = sorted(buckets.get(language, ()))
        if members:
            groups.append(VoiceGroup(language=language, label=label, voices=tuple(members)))
    return tuple(groups)


def resolve_voice(
    *,
    default: str,
    english: str = "",
    spanish: str = "",
    spoken_language: str | None = None,
    available: Sequence[str] = (),
) -> VoiceChoice:
    """Pick the voice for a turn and say whether a fallback was needed.

    The order is the settings' own: the per-language override, then ``voice.ttsVoice``. Two cases
    fall back further, both with a note instead of an exception:

    * the candidate is not in ``get_voices()`` (a hand-edited or stale id);
    * the candidate's own language is not the turn's language — an English voice reading Spanish
      phonemes is noise, so the per-language default wins and the note says so.

    ``spoken_language`` is what STT heard (``"es"``/``"en"``); ``None`` means "unknown", and then
    the configured default is used exactly as configured.
    """
    language = _turn_language(spoken_language)
    if language is None:
        voice = default.strip() or DEFAULT_VOICE
        if available and voice not in available:
            return VoiceChoice(
                voice=DEFAULT_VOICE,
                language=voice_language(DEFAULT_VOICE) or "en-us",
                note=f"voice {voice!r} is not installed; using {DEFAULT_VOICE}",
            )
        return VoiceChoice(voice=voice, language=voice_language(voice) or "en-us")

    override = spanish if language == "es" else english
    candidate = override.strip() or default.strip() or DEFAULT_VOICE
    fallback = DEFAULT_VOICES.get(language, DEFAULT_VOICE)
    if available and candidate not in available:
        return VoiceChoice(
            voice=fallback,
            language=voice_language(fallback) or language,
            note=f"voice {candidate!r} is not installed; using {fallback}",
        )
    candidate_language = voice_language(candidate)
    if candidate_language is None or not _same_language(candidate_language, language):
        return VoiceChoice(
            voice=fallback,
            language=voice_language(fallback) or language,
            note=f"voice {candidate!r} cannot speak {language}; using {fallback}",
        )
    return VoiceChoice(voice=candidate, language=candidate_language)


def _turn_language(spoken: str | None) -> str | None:
    """Normalise what STT reported to the two languages the loop is wired for."""
    if not spoken:
        return None
    tag = spoken.strip().lower().replace("_", "-")
    if tag.startswith("es"):
        return "es"
    if tag.startswith("en"):
        return "en"
    return None


def _same_language(left: str, right: str) -> bool:
    return left.split("-")[0] == right.split("-")[0]


class SentenceChunker:
    """Reply deltas in, speakable sentences out.

    Pure and synchronous, so the boundary rules are unit-tested without a model: a segment is
    released at the first sentence-ending punctuation (or newline) that leaves at least
    :data:`MIN_CHUNK_WORDS` words *or* :data:`MIN_CHUNK_CHARS` characters behind it. Short
    fragments ("Yes.") are therefore merged into the next sentence instead of being spoken alone,
    and a stream with no punctuation at all is cut at :data:`MAX_CHUNK_CHARS` so speech still
    starts.

    The **first** chunk has two extra rules (:meth:`_clause_boundary`, :meth:`_first_soft_cut`):
    it may also end at a comma, semicolon, colon or dash once that clause is worth speaking on its
    own (:data:`FIRST_CLAUSE_MIN_WORDS`/:data:`FIRST_CLAUSE_MIN_CHARS`), and when no boundary has
    arrived at all it is cut at the last space before :data:`FIRST_CHUNK_SOFT_CHARS`. Time to first
    audio is the first synthesis pass, so a short first chunk is what makes Allice audible sooner;
    every later segment stays on the sentence rule, which is what keeps the speech from sounding
    chopped. ``_released`` is the counter that says "this is still the first chunk".
    """

    def __init__(
        self,
        *,
        min_words: int = MIN_CHUNK_WORDS,
        min_chars: int = MIN_CHUNK_CHARS,
        max_chars: int = MAX_CHUNK_CHARS,
        clause_min_words: int = FIRST_CLAUSE_MIN_WORDS,
        clause_min_chars: int = FIRST_CLAUSE_MIN_CHARS,
        first_chunk_soft_chars: int = FIRST_CHUNK_SOFT_CHARS,
    ) -> None:
        if min_words < 1 or min_chars < 1 or max_chars <= min_chars:
            raise ValueError("chunk limits must be positive and max_chars > min_chars")
        if clause_min_words < 1 or clause_min_chars < 1:
            raise ValueError("clause limits must be positive")
        if first_chunk_soft_chars < min_chars:
            raise ValueError("the soft first-chunk cap must not be below min_chars")
        self._min_words = min_words
        self._min_chars = min_chars
        self._max_chars = max_chars
        self._clause_min_words = clause_min_words
        self._clause_min_chars = clause_min_chars
        self._first_chunk_soft_chars = first_chunk_soft_chars
        self._buffer = ""
        #: How many segments have been released — 0 means the next one is the first sounding chunk.
        self._released = 0

    @property
    def pending(self) -> str:
        """Text held back because no boundary has arrived yet."""
        return self._buffer

    def feed(self, text: str) -> tuple[str, ...]:
        """Append ``text`` and return every segment that is now complete."""
        if text:
            self._buffer += text
        released: list[str] = []
        while True:
            cut = self._boundary()
            if cut is None:
                break
            segment = _sanitise(self._buffer[:cut])
            self._buffer = self._buffer[cut:]
            if segment:
                released.append(segment)
                self._released += 1
        return tuple(released)

    def flush(self) -> str | None:
        """Release what is left (``reply.done``), or ``None`` when nothing is pending."""
        segment = _sanitise(self._buffer)
        self._buffer = ""
        return segment or None

    def _boundary(self) -> int | None:
        """Index just past the boundary that should end the next chunk, if any.

        The scan reads a **URL-masked** copy of the buffer (:func:`_mask_urls`): a link's ``:`` and
        its host's dots are not clause or sentence marks, so a sentence that cites one is released
        whole — and the link is then dropped from the spoken text by :func:`_sanitise`. Masking
        keeps every index and length identical, so cuts still index into the real buffer.
        """
        scan = _mask_urls(self._buffer)
        if self._released == 0:
            clause = self._clause_boundary(scan)
            if clause is not None and clause <= self._first_chunk_soft_chars:
                return clause
        for index, char in enumerate(scan):
            if self._released == 0 and index + 1 > self._first_chunk_soft_chars:
                # A sentence end beyond the first-chunk cap does not release a long first chunk:
                # the accept is that the first segment stays under the cap (node 5.4), and the
                # words after the cut are spoken as the next segment.
                break
            if char not in _STRONG_ENDS:
                continue
            if char == "." and _is_decimal_point(scan, index):
                continue
            candidate = scan[:index]
            if self._worth_speaking(candidate):
                return index + 1
        if self._released == 0:
            # No usable boundary yet: the first chunk is what makes Allice audible, so it must not
            # wait for a whole long sentence.
            soft = self._first_soft_cut(scan)
            if soft is not None:
                return soft
        if len(scan) > self._max_chars:
            return self._hard_cut(scan)
        return None

    def _clause_boundary(self, scan: str) -> int | None:
        """Index just past the first clause mark of the **first chunk**, when worth speaking.

        The scan stops at the first sentence end that is itself worth speaking: the clause rule
        exists to start audio sooner inside the sentence that is currently being cut, never to
        reach across a sentence that the rule below is about to release anyway. A *short* sentence
        end ("¡Hola!", "Yes.") is merged into the next one, so the scan continues past it — that is
        what turns "¡Hola! Perfecto, todo se escucha…" into the first chunk "¡Hola! Perfecto,".
        """
        limit = len(scan)
        for index, char in enumerate(scan):
            if char not in _STRONG_ENDS:
                continue
            if char == "." and _is_decimal_point(scan, index):
                continue
            if self._worth_speaking(scan[:index]):
                limit = index + 1
                break
        for index, char in enumerate(scan[:limit]):
            if char not in _CLAUSE_ENDS:
                continue
            if char == ":" and _is_time_colon(scan, index):
                continue
            candidate = scan[:index]
            if self._clause_worth_speaking(candidate):
                return index + 1
        return None

    def _clause_worth_speaking(self, text: str) -> bool:
        if len(text.strip()) >= self._clause_min_chars:
            return True
        return len(text.split()) >= self._clause_min_words

    def _worth_speaking(self, text: str) -> bool:
        if len(text.strip()) >= self._min_chars:
            return True
        return len(text.split()) >= self._min_words

    def _hard_cut(self, scan: str) -> int:
        """Cut an over-long unpunctuated buffer at the last space before the cap."""
        window = scan[: self._max_chars]
        space = window.rfind(" ")
        return space if space > 0 else len(window)

    def _first_soft_cut(self, scan: str) -> int | None:
        """Cut the first chunk at the last space before :data:`FIRST_CHUNK_SOFT_CHARS`.

        Used only while nothing has been released: a reply that opens with a long sentence would
        otherwise put the whole sentence in the first synthesis pass, and time-to-first-audio would
        track its length (node 5.4). A clause or sentence boundary inside the cap still wins — this
        is the fallback for text that has no usable boundary within it. Returns ``None`` until the
        buffer is past the cap *and* the prefix is worth speaking, so a short reply still waits for
        its own sentence end.
        """
        if len(scan) <= self._first_chunk_soft_chars:
            return None
        window = scan[: self._first_chunk_soft_chars]
        space = window.rfind(" ")
        if space <= 0:
            return None
        if not self._worth_speaking(window[:space]):
            return None
        return space


def _is_decimal_point(buffer: str, index: int) -> bool:
    """``3.5`` and ``v1.0`` are not sentence ends; a following digit means stay together."""
    following = buffer[index + 1 : index + 2]
    return bool(following) and (following.isdigit() or buffer[index - 1 : index].isdigit())


def _is_time_colon(buffer: str, index: int) -> bool:
    """``9:30`` is a time, not a clause: a digit on both sides keeps it in one chunk."""
    before = buffer[index - 1 : index]
    after = buffer[index + 1 : index + 2]
    return before.isdigit() and after.isdigit()


def _sanitise(text: str) -> str:
    """Rewrite one segment into what the voice says, never into what the chat shows.

    Replies can carry ``**bold**`` or backticks; a TTS engine reads those literally. The mood tag
    never reaches here (the speak path filters deltas through ``llm/mood.py``), but a stray tag is
    dropped too so a future producer cannot make Allice say "mood happy".

    Beyond emphasis, the spoken text diverges from the displayed reply in two ways the chat window
    must keep: a **link** is never read out (a bare ``http(s)://``/``www.`` URL is dropped, and a
    markdown ``[label](url)`` keeps only its label), and an **emoji** is interpreted through
    :data:`_EMOJI_WORDS` ("😄" → "hahaha") or silently dropped when it has no entry — modifiers,
    joiners, variation selectors and every unmapped pictograph included, so no engine ever spells
    one out. A segment that is only a link comes back empty, and the chunker never speaks that.
    """
    cleaned = _MARKDOWN_LINK_RE.sub(r"\1", text)
    rewritten = cleaned != text
    without_urls = _drop_urls(cleaned)
    rewritten = rewritten or without_urls != cleaned
    cleaned = without_urls.replace("*", "").replace("`", "").replace("_", " ")
    if "[" in cleaned and "mood" in cleaned.lower():
        cleaned = _MOOD_TAG_RE.sub(" ", cleaned)
    interpreted = _interpret_emoji(cleaned)
    rewritten = rewritten or interpreted != cleaned
    collapsed = " ".join(interpreted.split()).strip()
    # Only repair the stray space a *removal* left behind ("See <url>." → "See."): ordinary
    # segments keep exactly the spacing they had before this sanitisation grew.
    return _SPACE_BEFORE_PUNCT_RE.sub(r"\1", collapsed) if rewritten else collapsed


#: Same shape as ``llm/mood.py``'s tag; applied to the chunker's output as a last line of defence
#: (the speak path already filters deltas through the mood filter, so this never has to fire).
_MOOD_TAG_RE = re.compile(r"\[\s*mood\s*:[^\]\n]*\]", re.IGNORECASE)

#: What the voice never reads: any ``http(s)://`` or ``www.`` URL (not one glued to a preceding
#: word). The match runs to whitespace, so a sentence's own full stop is trimmed back off by
#: :func:`_url_length` instead of being eaten.
_URL_RE = re.compile(r"(?<![\w@])(?:https?://|www\.)[^\s<>\"'`]*", re.IGNORECASE)

#: Characters that end a URL in prose but belong to the sentence, not to the link.
_URL_TRAILING = ".,;:!?)]}>\"'"

#: ``[label](url)`` — the label is spoken, the URL is not. An image's ``!`` goes with the URL.
_MARKDOWN_LINK_RE = re.compile(
    r"!?\[([^\]\n]*)\]\(\s*<?(?:[a-z][a-z0-9+.\-]*://|www\.)[^)\s]*>?\s*\)",
    re.IGNORECASE,
)

#: The punctuation-space an emptied link or a word-shaped emoji leaves behind ("See ." → "See.").
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")


#: The interpretation table: one frozen entry per emoji the voice can *say*. Matching is on the base
#: codepoint, so a sequence such as ``😄️`` (with a variation selector) or ``👍🏽`` (skin tone)
#: resolves here first and its modifiers are dropped afterwards.
_EMOJI_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "\U0001f600": "hahaha",  # grinning face
        "\U0001f603": "hahaha",  # grinning face with big eyes
        "\U0001f604": "hahaha",  # grinning face with smiling eyes
        "\U0001f601": "hahaha",  # beaming face
        "\U0001f606": "hahaha",  # grinning squinting face
        "\U0001f605": "hahaha",  # grinning face with sweat
        "\U0001f602": "hahaha",  # face with tears of joy
        "\U0001f923": "hahaha",  # rolling on the floor laughing
        "\U0001f642": "hahaha",  # slightly smiling face
        "\U0001f643": "hahaha",  # upside-down face
        "\U0001f60a": "hahaha",  # smiling face with smiling eyes
        "\U0001f622": "aww",  # crying face
        "\U0001f62d": "aww",  # loudly crying face
        "\U0001f625": "aww",  # sad but relieved face
        "\U0001f62e": "wow",  # face with open mouth
        "\U0001f626": "wow",  # frowning face with open mouth (surprise)
        "\U0001f632": "wow",  # astonished face
        "\U0001f633": "wow",  # flushed face
        "\U0001f631": "wow",  # face screaming in fear
    }
)

#: Codepoint ranges that are graphics, never words: every emoji pictograph block, the symbol and
#: dingbat blocks emojis live in, and the modifiers/joiners that ride along with them (variation
#: selectors U+FE0E/U+FE0F, the keycap combiner U+20E3, the zero-width joiner U+200D, and the
#: skin-tone modifiers U+1F3FB–U+1F3FF, which the pictograph block already covers).
_EMOJI_RANGES: Final[tuple[tuple[int, int], ...]] = (
    (0x200D, 0x200D),  # zero-width joiner (sequences such as 👨‍👩‍👧)
    (0x20E3, 0x20E3),  # combining enclosing keycap (1️⃣)
    (0x2190, 0x21FF),  # arrows
    (0x2300, 0x23FF),  # miscellaneous technical (⌚ ⏰ ⏳)
    (0x25A0, 0x25FF),  # geometric shapes (▶ ▪)
    (0x2600, 0x27BF),  # miscellaneous symbols + dingbats (☀ ✅ ✈ ❤)
    (0x2B00, 0x2BFF),  # miscellaneous symbols and arrows (⭐ ⬛)
    (0x3030, 0x3030),  # wavy dash
    (0x303D, 0x303D),  # part alternation mark
    (0x3297, 0x3297),  # Japanese congratulations button
    (0x3299, 0x3299),  # Japanese secret button
    (0xFE0E, 0xFE0F),  # variation selectors 15/16
    (0x1F000, 0x1FAFF),  # pictographs, emoticons, transport, supplemental, extended-A
)


def _url_length(raw: str) -> int:
    """Length of the URL inside a :data:`_URL_RE` match, without the sentence's punctuation."""
    end = len(raw)
    while end and raw[end - 1] in _URL_TRAILING:
        end -= 1
    return end


def _drop_urls(text: str) -> str:
    """Remove every URL, keeping the punctuation that followed it ("See <url>." → "See .")."""
    if _URL_RE.search(text) is None:
        return text

    def drop(match: re.Match[str]) -> str:
        raw = match.group(0)
        end = _url_length(raw)
        return " " + raw[end:]

    return _URL_RE.sub(drop, text)


def _mask_urls(text: str) -> str:
    """Replace every URL with ``x`` characters of the same length, for the boundary scan only.

    Same length is the whole contract: the chunker cuts the real buffer at these indices, and the
    masks are never spoken (the segment is sanitised afterwards).
    """
    if _URL_RE.search(text) is None:
        return text

    def mask(match: re.Match[str]) -> str:
        raw = match.group(0)
        end = _url_length(raw)
        return "x" * end + raw[end:]

    return _URL_RE.sub(mask, text)


def _is_emoji(char: str) -> bool:
    """True for a graphic codepoint the voice must drop instead of spelling it out."""
    codepoint = ord(char)
    return any(low <= codepoint <= high for low, high in _EMOJI_RANGES)


def _interpret_emoji(text: str) -> str:
    """Say the mapped emojis as words and drop every other graphic codepoint.

    The base codepoint is decided first, so ``😄\ufe0f`` says "hahaha" (the selector is then just
    dropped) and ``👍🏽`` drops both halves instead of leaving a lone modifier behind.
    """
    pieces: list[str] = []
    for char in text:
        word = _EMOJI_WORDS.get(char)
        if word is not None:
            pieces.append(f" {word} ")
        elif not _is_emoji(char):
            pieces.append(char)
    return "".join(pieces)


# --------------------------------------------------------------------------- the model


def default_kokoro_factory(model_path: str, voices_path: str) -> Any:
    """Build a ``kokoro_onnx.Kokoro`` (imported lazily: it pulls onnxruntime, ~1 s).

    On a machine whose ONNX Runtime can offer ``CUDAExecutionProvider`` the session is built here
    and handed to :meth:`kokoro_onnx.Kokoro.from_session`, which is the only way to name the
    provider list — ``Kokoro(model_path, voices_path)`` lets the library choose, and on the CPU
    build that means the CPU. Synthesis is the largest single term of a voice turn, so this is a
    latency decision, not a preference.

    It is also a *soft* decision: a CUDA stack that lists the provider but cannot initialise (a
    missing DLL, a driver that is too old) is dropped by ONNX Runtime instead of raising, so the
    session still exists and runs on the CPU with a warning — synthesis is never lost to it.
    ``load_kokoro`` reads the provider list back off the live session, so ``/voice/status``
    ``ttsDetail`` says which provider is *actually* in use, which is what makes the fallback
    visible as degraded rather than silent.
    """
    from kokoro_onnx import Kokoro

    if _cuda_provider_available():
        try:
            import onnxruntime as ort

            session = ort.InferenceSession(str(model_path), providers=list(KOKORO_PROVIDERS))
        except Exception as exc:  # a session that will not build at all: let the library try
            logger.warning(
                "kokoro could not open a session with %s (%s); using the library default",
                KOKORO_PROVIDERS[0],
                exc,
            )
        else:
            if "CUDAExecutionProvider" not in session.get_providers():
                logger.warning(
                    "the CUDA execution provider did not initialise; kokoro runs on the CPU "
                    "(providers: %s)",
                    ", ".join(session.get_providers()),
                )
            return Kokoro.from_session(session, str(voices_path))
    return Kokoro(model_path, voices_path)


def _cuda_provider_available() -> bool:
    """Whether this ONNX Runtime build offers the CUDA execution provider at all."""
    try:
        import onnxruntime as ort
    except Exception:  # pragma: no cover - the owner of this call already imported it
        return False
    try:
        return "CUDAExecutionProvider" in ort.get_available_providers()
    except Exception:  # pragma: no cover - a broken build must degrade, not crash
        return False


def default_g2p_factory(language: str) -> Callable[[str], tuple[str, None]]:
    """Build the misaki espeak G2P for a non-English Kokoro language.

    Kokoro's built-in tokenizer handles en-us/en-gb only; every other language needs phonemes
    (:class:`misaki.espeak.EspeakG2P`) passed with ``is_phonemes=True``. Imported lazily because
    it loads a native espeak-ng library.
    """
    from misaki.espeak import EspeakG2P

    g2p: Callable[[str], tuple[str, None]] = EspeakG2P(_ESPEAK_LANGUAGES.get(language, language))
    return g2p


class KokoroTts:
    """One loaded Kokoro model plus the voice/language policy the speak path relies on."""

    def __init__(
        self,
        kokoro: Any,
        *,
        backend: TtsBackend,
        g2p_factory: Callable[[str], Callable[[str], tuple[str, None]]] = default_g2p_factory,
    ) -> None:
        self._kokoro = kokoro
        self._backend = backend
        self._g2p_factory = g2p_factory
        self._g2p: dict[str, Callable[[str], tuple[str, None]]] = {}
        #: Bounded ``(language, text) -> phonemes`` cache, oldest evicted first.
        self._phonemes: OrderedDict[tuple[str, str], str] = OrderedDict()

    @property
    def backend(self) -> TtsBackend:
        """What is loaded, and where it runs."""
        return self._backend

    @property
    def available(self) -> bool:
        """A loaded model can always synthesise."""
        return True

    @property
    def voices(self) -> tuple[str, ...]:
        """Every voice id the model ships, straight from ``get_voices()``."""
        return tuple(sorted(str(voice) for voice in self._kokoro.get_voices()))

    def groups(self) -> tuple[VoiceGroup, ...]:
        """The voices grouped by language, for the Settings picker."""
        return group_voices(self.voices)

    def synthesise(self, text: str, choice: VoiceChoice) -> AsyncIterator[tuple[Float32Array, int]]:
        """Stream ``text`` in ``choice``'s voice: ``(samples, sample_rate)`` per phoneme batch."""
        if not text.strip():
            return _empty_stream()
        if choice.language.startswith("en"):
            stream: AsyncIterator[tuple[Float32Array, int]] = self._kokoro.create_stream(
                text, voice=choice.voice, lang=choice.language
            )
            return stream
        return self._phoneme_stream(text, choice)

    async def _phoneme_stream(
        self, text: str, choice: VoiceChoice
    ) -> AsyncIterator[tuple[Float32Array, int]]:
        """Spanish/other: phonemize first (off the event loop), then synthesise from phonemes.

        The G2P call happens *before* the generator starts, so it can never open a gap between
        audio chunks — Kokoro's single-slot lookahead only tolerates work outside the stream.
        """
        phonemes = await asyncio.to_thread(self.phonemes, text, choice.language)
        if not phonemes:
            logger.warning("in %s the text %r produced no phonemes", choice.language, text[:40])
            return
        async for samples, rate in self._kokoro.create_stream(
            phonemes, voice=choice.voice, is_phonemes=True
        ):
            yield samples, rate

    def phonemes(self, text: str, language: str) -> str:
        """Phonemize ``text`` for a non-English voice.

        One G2P backend per language, built on first use — the warmup exercises ``es`` at boot so a
        turn never pays the ~1.3-1.6 s ``EspeakG2P`` construction — and a bounded cache in front of
        it, because espeak is the one part of synthesis that does not run on the GPU and a repeated
        clause or preview must not pay for it twice (node 5.4).
        """
        key = (language, text)
        cached = self._phonemes.get(key)
        if cached is not None:
            self._phonemes.move_to_end(key)
            return cached
        g2p = self._g2p.get(language)
        if g2p is None:
            g2p = self._g2p_factory(language)
            self._g2p[language] = g2p
        result = g2p(text)
        value = result[0] if result else ""
        self._phonemes[key] = value
        while len(self._phonemes) > PHONEME_CACHE_ENTRIES:
            self._phonemes.popitem(last=False)
        return value

    def warmup(self) -> None:
        """Synthesise one short phrase so a broken install fails at boot, not on the first turn.

        The Spanish G2P is built and exercised here too: ``EspeakG2P("es")`` costs ~1.3-1.6 s on
        the reference machine, and paying it inside the first Spanish turn is what pushed that
        turn's ``tts_synth_ms`` to 1219.8/1616.3 (node 5.4). A machine without espeak must still
        load — English never touches it — so the failure is logged instead of raised; the Spanish
        turn reports it again if it still matters.
        """
        samples, rate = self._kokoro.create("Hi.", voice=DEFAULT_VOICE, lang="en-us")
        if samples is None or int(getattr(samples, "size", 0)) == 0 or int(rate) <= 0:
            raise TtsModelError("kokoro produced no audio during warmup")
        try:
            self.phonemes(PREVIEW_TEXTS["es"], "es")
        except Exception as exc:
            logger.warning(
                "the Spanish G2P could not warm up (%s); the first Spanish turn will retry it", exc
            )


def load_kokoro(
    directory: Path | str,
    *,
    factory: Callable[[str, str], Any] = default_kokoro_factory,
    g2p_factory: Callable[[str], Callable[[str], tuple[str, None]]] = default_g2p_factory,
) -> KokoroTts:
    """Load ``kokoro-v1.0.onnx`` + ``voices-v1.0.bin`` from a local directory.

    Raises :class:`TtsModelError` with an actionable message when the files are missing or the
    session cannot start; the runtime turns that into a soft ``backend.status`` error so chat,
    triggers and recognition keep working.
    """
    target = Path(directory)
    model = target / KOKORO_MODEL_FILE
    voices = target / KOKORO_VOICES_FILE
    missing = [path.name for path in (model, voices) if not path.is_file()]
    if missing:
        raise TtsModelError(
            f"kokoro weights are not installed in {target} (missing {', '.join(missing)}): "
            "run `uv run python -m allice_core.voice.prefetch --kind tts`"
        )

    started = time.perf_counter()
    try:
        kokoro = factory(str(model), str(voices))
    except Exception as exc:
        raise TtsModelError(f"kokoro could not load {model.name}: {exc}") from exc

    try:
        available = tuple(str(v) for v in kokoro.get_voices())
    except Exception as exc:  # pragma: no cover - only a corrupt voices file
        raise TtsModelError(f"kokoro voices could not be read: {exc}") from exc
    if not available:
        raise TtsModelError(f"kokoro voices in {voices} are empty")

    session = getattr(kokoro, "sess", None)
    providers: tuple[str, ...] = ()
    if session is not None and hasattr(session, "get_providers"):
        with contextlib.suppress(Exception):
            providers = tuple(str(p) for p in session.get_providers())

    backend = TtsBackend(model="82m", voices=len(available), providers=providers)
    tts = KokoroTts(kokoro, backend=backend, g2p_factory=g2p_factory)
    try:
        tts.warmup()
    except Exception as exc:
        raise TtsModelError(f"kokoro could not synthesise: {exc}") from exc
    logger.info(
        "kokoro loaded from %s in %.0f ms (%d voices, %s)",
        target,
        (time.perf_counter() - started) * 1_000.0,
        len(available),
        backend.detail,
    )
    return tts


async def _empty_stream() -> AsyncIterator[tuple[Float32Array, int]]:
    """An empty async generator (an empty sentence must not reach the model)."""
    items: tuple[tuple[Float32Array, int], ...] = ()
    for item in items:
        yield item


# --------------------------------------------------------------------------- the device


class PlaybackSink(Protocol):
    """A mono float32 output device; the only hardware seam in the speak path."""

    @property
    def sample_rate(self) -> int | None:
        """Rate of the open stream, or ``None`` while nothing is open."""
        ...

    def select(self, selector: str | None) -> None:
        """Point the sink at another device; takes effect on the next :meth:`start`."""
        ...

    def start(self, sample_rate: int, *, on_level: Callable[[float], None] | None = None) -> None:
        """Open (or reopen) the device and begin metering played blocks."""
        ...

    def write(self, samples: Float32Array) -> None:
        """Queue audio for playback; never blocks on the device."""
        ...

    def drain(self) -> None:
        """Wait until everything queued has been played."""
        ...

    def abort(self) -> None:
        """Stop now and discard queued audio (barge-in). Idempotent."""
        ...

    def close(self) -> None:
        """Release the device. Idempotent."""
        ...


class SoundDeviceSink:
    """``sounddevice`` output stream with a callback ring buffer.

    The callback pulls 50 ms blocks from :attr:`_pending` and feeds silence when it runs dry, so
    the device's own clock paces playback: metering is 20 Hz by construction, a slow synthesis
    pass cannot cause an *underrun* mid-block, and :meth:`abort` only has to clear the queue.
    """

    def __init__(
        self,
        selector: str | None = None,
        *,
        backend: DeviceBackend | None = None,
        block_seconds: float = RMS_INTERVAL_SECONDS,
    ) -> None:
        self._selector = selector
        self._backend = backend
        self._block_seconds = block_seconds
        self._sd: Any | None = None
        self._stream: Any | None = None
        self._sample_rate: int | None = None
        self._block_frames = 0
        self._pending: deque[Float32Array] = deque()
        self._offset = 0
        self._on_level: Callable[[float], None] | None = None
        self._lock = threading.Lock()
        self._emptied = threading.Event()
        self._emptied.set()
        self._closed = False

    @property
    def sample_rate(self) -> int | None:
        """Rate of the open stream."""
        return self._sample_rate

    def select(self, selector: str | None) -> None:
        """Change the target device; the next playback reopens on it (silence meanwhile)."""
        if selector == self._selector:
            return
        self._selector = selector
        self.stop()

    def start(self, sample_rate: int, *, on_level: Callable[[float], None] | None = None) -> None:
        """Open the configured output device at ``sample_rate`` (no-op when already open)."""
        if self._closed:
            raise RuntimeError("the output device was closed")
        self._on_level = on_level
        if self._stream is not None and self._sample_rate == sample_rate:
            self._reset_queue()
            return
        self.stop()
        self._sd = import_sounddevice()
        index = resolve_output_index(self._backend, self._selector)
        self._block_frames = max(1, round(sample_rate * self._block_seconds))
        try:
            self._stream = self._sd.OutputStream(
                samplerate=sample_rate,
                blocksize=self._block_frames,
                channels=1,
                dtype="float32",
                device=index,
                latency="low",
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            self._stream = None
            raise RuntimeError(f"the speakers could not be opened: {exc}") from exc
        self._sample_rate = sample_rate
        self._reset_queue()

    def write(self, samples: Float32Array) -> None:
        """Queue one synthesized chunk; playback order is preserved."""
        mono = np.ascontiguousarray(np.asarray(samples, dtype=np.float32).reshape(-1))
        if mono.size == 0:
            return
        with self._lock:
            self._pending.append(mono)
            self._emptied.clear()

    def drain(self) -> None:
        """Wait for the queued audio to play (bounded: one second of slack over the queue)."""
        with self._lock:
            queued = sum(block.size for block in self._pending) - self._offset
        rate = self._sample_rate or KOKORO_SAMPLE_RATE
        self._emptied.wait(timeout=queued / rate + 1.0)

    def abort(self) -> None:
        """Discard everything queued: the audio stops at the next device block."""
        self._reset_queue()

    def stop(self) -> None:
        """Close the stream, discarding queued audio."""
        self._reset_queue()
        stream = self._stream
        self._stream = None
        self._sample_rate = None
        if stream is None:
            return
        with contextlib.suppress(Exception):
            stream.abort()
        with contextlib.suppress(Exception):
            stream.close()

    def close(self) -> None:
        """Release PortAudio. Idempotent."""
        if self._closed:
            return
        self.stop()
        self._closed = True

    def _reset_queue(self) -> None:
        with self._lock:
            self._pending.clear()
            self._offset = 0
        self._emptied.set()

    def _callback(self, outdata: Any, frames: int, _time: Any, _status: Any) -> None:
        """Fill one device block from the queue; meter every block, silence included."""
        flat = np.asarray(outdata, dtype=np.float32).reshape(-1)
        flat.fill(0.0)
        filled = 0
        with self._lock:
            while filled < frames and self._pending:
                head = self._pending[0]
                take = min(frames - filled, int(head.size) - self._offset)
                if take <= 0:
                    self._pending.popleft()
                    self._offset = 0
                    continue
                flat[filled : filled + take] = head[self._offset : self._offset + take]
                filled += take
                self._offset += take
                if self._offset >= head.size:
                    self._pending.popleft()
                    self._offset = 0
            if not self._pending:
                self._emptied.set()
        on_level = self._on_level
        if on_level is not None:
            # A block with nothing queued is still a block the device *played*: silence is a real
            # amplitude (0.0), not a missing frame. Publishing it keeps the meter's 20 Hz cadence
            # through the synthesis gaps between sentences, so the avatar's mouth clock never
            # stalls mid-turn — that is the published ``tts.rms`` contract.
            level = (
                float(np.sqrt(np.mean(np.square(flat[:filled], dtype=np.float32))))
                if filled
                else 0.0
            )
            with contextlib.suppress(Exception):  # a dead subscriber must not kill audio
                on_level(level)


# --------------------------------------------------------------------------- the player


class SpeechPlayer:
    """Turn sentences into device audio, publishing ``tts.start``/``chunk``/``rms``/``end``.

    Synthesis and playback are two tasks joined by a bounded queue, so a slow pass for the next
    sentence overlaps the current one's playback, and abandoning the generator stops synthesis.
    All metering runs off the sink's callback thread and is published from one task, which keeps
    the 20 Hz cadence out of the synthesis path.
    """

    def __init__(
        self,
        bus: EventBus,
        tts: KokoroTts,
        sink: PlaybackSink,
        *,
        clock: Callable[[], float] = time.monotonic,
        latency: LatencyRecorder | None = None,
        on_playback: Callable[[str], None] | None = None,
    ) -> None:
        self._bus = bus
        self._tts = tts
        self._sink = sink
        self._clock = clock
        self._latency = latency
        self._on_playback = on_playback
        self._levels: asyncio.Queue[float] = asyncio.Queue()
        self._cancel: asyncio.Event | None = None
        self._playing = False

    @property
    def playing(self) -> bool:
        """True while a turn's audio is being produced or played."""
        return self._playing

    @property
    def voices(self) -> tuple[str, ...]:
        """Every voice id the model ships."""
        return self._tts.voices

    async def speak(
        self,
        turn_id: str,
        sentences: AsyncIterator[str],
        choice: VoiceChoice,
    ) -> None:
        """Speak every sentence, in order, until the source is exhausted or :meth:`stop` runs."""
        # Every playback path goes through here — a turn's SPEAK and ``/voice/preview`` — so this
        # is the one place the loop can learn that audio is leaving the device (node 5.4).
        self._note_playback("start")
        self._playing = True
        self._cancel = asyncio.Event()
        levels: asyncio.Queue[float] = asyncio.Queue()
        queue: asyncio.Queue[tuple[str, Float32Array, int]] = asyncio.Queue(
            maxsize=PLAYBACK_QUEUE_CHUNKS
        )
        meter = asyncio.create_task(self._publish_levels(turn_id, levels), name="allice-tts-meter")
        producer = asyncio.create_task(
            self._synthesize(turn_id, sentences, choice, queue), name="allice-tts-synth"
        )
        index = 0
        started = False
        try:
            while True:
                item = await self._next(queue, producer)
                if item is None:
                    break
                _text, samples, rate = item
                if not started:
                    await self._start_playback(turn_id, choice, rate, levels)
                    started = True
                await self._bus.publish(
                    TTS_CHUNK,
                    TtsChunk(
                        turnId=turn_id,
                        index=index,
                        durationMs=round(samples.size / rate * 1_000.0),
                    ),
                )
                index += 1
                self._sink.write(samples)
            if started:
                await asyncio.to_thread(self._sink.drain)
                # Let the last few meter readings (one per device block) reach the bus before
                # ``tts.end``: a lip-sync consumer must not be cut off mid-block.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(levels.join(), timeout=0.5)
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            meter.cancel()
            await asyncio.gather(meter, return_exceptions=True)
            await asyncio.to_thread(self._sink.abort)
            self._playing = False
            self._cancel = None
            # After the abort, so the loop only starts its echo tail once the device is quiet.
            self._note_playback("end")
            if started:
                await self._bus.publish(TTS_END, TtsEnd(turnId=turn_id))

    async def stop(self) -> None:
        """Stop playback immediately and drop queued audio (barge-in / voice disabled)."""
        cancel = self._cancel
        if cancel is not None:
            cancel.set()
        await asyncio.to_thread(self._sink.abort)

    async def preview(self, choice: VoiceChoice, *, turn_id: str = "preview") -> None:
        """Speak a short sample so a picker change can be heard without a chat turn."""

        async def sample() -> AsyncIterator[str]:
            yield PREVIEW_TEXTS.get(_language_root(choice.language), PREVIEW_TEXTS["en"])

        await self.speak(turn_id, sample(), choice)

    async def _start_playback(
        self,
        turn_id: str,
        choice: VoiceChoice,
        rate: int,
        levels: asyncio.Queue[float],
    ) -> None:
        loop = asyncio.get_running_loop()
        first_block = True

        def level(value: float) -> None:
            # Called from the device callback thread: never touch asyncio state directly. The one
            # exception is the latency mark, which is exactly what has to be stamped *here* — the
            # instant the first non-silent block leaves the device, not when it was queued. The
            # recorder is thread-safe for this reason. A silent block is still published as a 0.0
            # frame, but it must not stamp: ``tts_first`` is defined as the first *spoken* audio
            # (latency.py: a silent turn has no ``tts_first_ms`` and must not count as a zero).
            nonlocal first_block
            if first_block and value > 0.0:
                first_block = False
                self._mark_latency(turn_id, "tts_first")
            loop.call_soon_threadsafe(levels.put_nowait, value)

        try:
            await asyncio.to_thread(self._sink.start, rate, on_level=level)
        except Exception as exc:
            logger.warning("playback device unavailable: %s", exc)
            raise PlaybackUnavailable(str(exc)) from exc
        await self._bus.publish(
            TTS_START,
            TtsStart(turnId=turn_id, voice=choice.voice, sampleRate=rate),
        )

    async def _publish_levels(self, turn_id: str, levels: asyncio.Queue[float]) -> None:
        """Forward the sink's 20 Hz amplitude readings onto the bus."""
        played = 0.0
        while True:
            value = await levels.get()
            played += RMS_INTERVAL_SECONDS
            await self._bus.publish(
                TTS_RMS,
                TtsRms(turnId=turn_id, value=round(value, 4), t=round(played, 2)),
            )
            levels.task_done()

    async def _synthesize(
        self,
        turn_id: str,
        sentences: AsyncIterator[str],
        choice: VoiceChoice,
        queue: asyncio.Queue[tuple[str, Float32Array, int]],
    ) -> None:
        """Fill the playback queue, one sentence per model stream (never await slow work here).

        Nothing between the model generator's yields except a queue put: Kokoro's single-slot
        lookahead is only safe while the consumer side of *this* loop is instant.
        """
        first_chunk = True
        try:
            async for sentence in sentences:
                if self._cancelled():
                    return
                if not sentence.strip():
                    continue
                async for samples, rate in self._tts.synthesise(sentence, choice):
                    if self._cancelled():
                        return
                    audio = np.ascontiguousarray(np.asarray(samples, dtype=np.float32).reshape(-1))
                    if audio.size:
                        if first_chunk:
                            # Kokoro's first sentence is synthesized: the synth half of the TTS
                            # budget ends here, the device half starts now.
                            first_chunk = False
                            self._mark_latency(turn_id, "tts_synth")
                        await queue.put((sentence, audio, int(rate)))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("synthesis for %s failed: %s", turn_id, exc)
            await self._bus.publish(
                TTS_END, TtsEnd(turnId=turn_id, detail=f"synthesis failed ({exc})")
            )

    def _cancelled(self) -> bool:
        cancel = self._cancel
        return cancel is not None and cancel.is_set()

    def _note_playback(self, kind: str) -> None:
        """Tell the owner which playback boundary was just crossed (best effort, never raises).

        The listener is the voice loop's echo guard. It runs on the event loop, inside ``speak``,
        so it can update its own state directly; a listener that raises must not take a turn (or a
        preview) down with it.
        """
        listener = self._on_playback
        if listener is None:
            return
        try:
            listener(kind)
        except Exception:  # pragma: no cover - a listener bug must not break playback
            logger.exception("playback listener failed on %r", kind)

    def _mark_latency(self, turn_id: str, mark: LatencyMark) -> None:
        """Stamp one playback boundary on the shared recorder (no-op without one)."""
        latency = self._latency
        if latency is not None:
            latency.mark(turn_id, mark)

    async def _next(
        self,
        queue: asyncio.Queue[tuple[str, Float32Array, int]],
        producer: asyncio.Task[None],
    ) -> tuple[str, Float32Array, int] | None:
        """Next queued chunk, or ``None`` once synthesis ended (or the stop flag is set)."""
        get = asyncio.create_task(queue.get())
        cancel = asyncio.create_task(self._wait_cancel())
        try:
            done, _ = await asyncio.wait(
                {get, cancel, producer}, return_when=asyncio.FIRST_COMPLETED
            )
            if get in done:
                return get.result()
            get.cancel()
            await asyncio.gather(get, return_exceptions=True)
            return None
        finally:
            cancel.cancel()
            await asyncio.gather(cancel, return_exceptions=True)

    async def _wait_cancel(self) -> None:
        cancel = self._cancel
        if cancel is not None:
            await cancel.wait()


class PlaybackUnavailable(RuntimeError):
    """The configured output device could not be opened."""


def _language_root(language: str) -> str:
    return language.split("-")[0]
