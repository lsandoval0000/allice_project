"""Parses the inline ``[mood:<name>:<intensity>]`` tag (plan ruling R-002).

The agent's system prompt asks the model to end every reply with that tag. The tag is
transport, not content: it is stripped before anything is displayed or synthesized, and the
resolved mood is published as a separate ``reply.mood`` event.

Two consumers:

* :func:`parse_mood` — the whole-reply parser (used for the final text and the mood event).
* :class:`MoodStreamFilter` — a hold-back filter for the *delta* stream, so the tag never
  reaches the UI even when the model streams it one character at a time. It holds back only
  the trailing text that could still be (or already is) a mood tag, and releases everything
  else immediately so streaming latency is unaffected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, TypeAlias, cast

__all__ = [
    "MOODS",
    "NEUTRAL_MOOD",
    "Mood",
    "MoodName",
    "MoodStreamFilter",
    "parse_mood",
]

MoodName: TypeAlias = Literal["happy", "sad", "angry", "surprised", "anxious", "excited", "neutral"]

#: Whitelist — anything else degrades to ``neutral`` so the avatar never gets junk.
MOODS: frozenset[str] = frozenset(
    {"happy", "sad", "angry", "surprised", "anxious", "excited", "neutral"}
)

NEUTRAL_MOOD: MoodName = "neutral"

_INTENSITY = r"(?P<intensity>\d+(?:\.\d+)?|\.\d+)"
_NAME = r"(?P<name>[A-Za-z]+)"
_TAG = rf"\[\s*mood\s*:\s*{_NAME}\s*:\s*{_INTENSITY}\s*\]"

#: A tag only counts when it closes the reply: trailing whitespace is tolerated, prose is not.
TRAILING_TAG_RE = re.compile(rf"{_TAG}\s*\Z", re.IGNORECASE)

#: The tag may arrive split across deltas; while an unclosed bracket is still a prefix of
#: this string it is held back instead of being streamed.
_TAG_PREFIX = "[mood:"


@dataclass(frozen=True, slots=True)
class Mood:
    """A parsed reply: display text, resolved mood and its clamped intensity."""

    text: str
    mood: MoodName
    intensity: float


def _clamp(value: float) -> float:
    return min(1.0, max(0.0, value))


def parse_mood(raw: str) -> Mood:
    """Split a reply into display text + mood.

    ``"[mood:happy:0.8]"`` → text ``""``, mood ``"happy"``, intensity ``0.8``.
    No tag (or an unknown mood name) → ``neutral``/``0.0``; an unknown mood is still stripped
    from the display text so a hallucinated tag can never leak into the UI.
    """
    match = TRAILING_TAG_RE.search(raw)
    if match is None:
        return Mood(text=raw, mood=NEUTRAL_MOOD, intensity=0.0)

    display = raw[: match.start()].rstrip()
    name = match.group("name").lower()
    if name not in MOODS:
        return Mood(text=display, mood=NEUTRAL_MOOD, intensity=0.0)
    try:
        intensity = _clamp(float(match.group("intensity")))
    except ValueError:  # pragma: no cover - the pattern only matches numeric text
        intensity = 0.0
    return Mood(text=display, mood=cast(MoodName, name), intensity=intensity)


def _held_length(buffer: str) -> int:
    """Length of the trailing fragment that must not be streamed yet (0 when all is safe).

    Two cases hold back:

    * an **unclosed** bracket that is still a prefix of ``[mood:`` (the tag is arriving in
      pieces) — ordinary prose containing ``[`` streams through untouched;
    * a **complete** tag at the very end of the buffer — it may be the final tag, so it waits
      for the next delta (or :meth:`MoodStreamFilter.finalize`) to confirm.
    """
    start = buffer.rfind("[")
    if start == -1:
        return 0
    tail = buffer[start:]
    if TRAILING_TAG_RE.fullmatch(tail) is not None:
        return len(tail)
    if "]" in tail:
        return 0
    compact = "".join(tail.split()).lower()
    if compact.startswith(_TAG_PREFIX) or _TAG_PREFIX.startswith(compact):
        return len(tail)
    return 0


@dataclass(slots=True)
class MoodStreamFilter:
    """Hold-back filter that keeps mood tags out of the streamed deltas.

    Feed every raw delta to :meth:`feed` and publish what it returns. Call :meth:`finalize`
    once the stream ends (publish its return value too) and pass :attr:`raw` to
    :func:`parse_mood`.
    """

    _raw: str = ""
    _buffer: str = ""
    _emitted: int = 0

    @property
    def raw(self) -> str:
        """Everything the model produced, tag included (input to :func:`parse_mood`)."""
        return self._raw

    @property
    def held(self) -> str:
        """Text currently withheld from the stream."""
        return self._buffer

    def feed(self, delta: str) -> str:
        """Append ``delta`` and return the part that is safe to display right now."""
        self._raw += delta
        self._buffer += delta
        hold = _held_length(self._buffer)
        split = len(self._buffer) - hold
        visible = self._buffer[:split]
        self._buffer = self._buffer[split:]
        self._emitted += len(visible)
        return visible

    def finalize(self) -> str:
        """Release whatever is left, minus a complete trailing mood tag."""
        display = parse_mood(self._raw).text
        tail = display[self._emitted :] if self._emitted <= len(display) else ""
        self._emitted = len(display)
        self._buffer = ""
        return tail
