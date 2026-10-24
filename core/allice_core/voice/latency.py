"""Where a voice turn's time goes: one stopwatch per turn, one bounded rolling window.

The measurement is deliberately taken on the **real** pipeline, at the five boundaries the loop
and the speak path already cross, never modelled from sample counts or expected durations:

===========================  ==================================================================
mark                         measured from → to
===========================  ==================================================================
``eou_ms``                   the last voiced frame the VAD saw → its end-of-utterance decision
                             (:data:`~allice_core.voice.vad.EOU_SILENCE_MS`, ~704 ms after that
                             frame once the 32 ms frame quantisation is included). Both stamps come
                             from :class:`~allice_core.voice.loop.FrameProcessor`, so a stalled
                             frame processor shows up here instead of vanishing.
``stt_ms``                   that decision → the transcription returned. Includes the trip through
                             the loop's event queue, because that is real latency too.
``llm_first_ms``             ``transcript.final`` published → the first ``reply.delta`` for the
                             turn seen by :class:`~allice_core.voice.speech.VoiceSpeechPipeline`.
``tts_first_ms``             ``transcript.final`` published → the first non-silent block leaving the
                             output device (stamped in the device callback, not when the chunk was
                             handed to the sink — those differ by the device's block boundary).
``total_ms``                 the last voiced frame → that first audible block: the number the
                             ``≤800 ms`` success criterion is about.
``tts_synth_ms``             first ``reply.delta`` → first synthesised chunk queued (Kokoro's own
                             cost, sentence chunker included).
``playback_start_ms``        first synthesised chunk queued → first audible block (device open,
                             queue fill and the 50 ms block boundary).
===========================  ==================================================================

``tts_first_ms`` is measured from ``transcript.final`` (not from the turn start) so that
``total_ms ≈ eou_ms + stt_ms + tts_first_ms`` reads straight down the table; the difference is the
sub-millisecond gap between the transcription returning and the final transcript being published.
A mark is ``None`` when the turn never reached it.

Statuses (and how the rolling series treats them)
--------------------------------------------------
Every finished turn is recorded, exactly once, on the ``backend.latency`` bus event and in the
structured log line. ``status`` says how it ended:

* ``ok`` — the reply played out and the turn returned to ``idle``;
* ``failed`` — no transcript, a transcription error, or a chat turn that produced nothing;
* ``cancelled`` — ``POST /voice/cancel`` / the tray toggle dropped it;
* ``barged-in`` — the user spoke over Allice and the playback was cut.

Only ``ok`` turns contribute to the percentiles: a barged-in turn's ``total_ms`` measured a first
audio that did happen, but it is not the turn the latency criterion is about, and a failed turn has
no meaningful total at all. They stay in the window (``recorded`` counts them, ``status`` counts
them per outcome, and ``turns`` lists them with their flags) so nothing is silently dropped.

The window is a :class:`collections.deque` with ``maxlen``: memory is bounded no matter how long
the app runs, and the oldest turn falls out when the window is full. Percentiles are
**nearest-rank** over the values in the window (a documented, deterministic definition — no
interpolation to explain away), computed per metric and only over turns that actually carry that
mark (a silent turn has no ``tts_first_ms`` and must not count as a zero).

The recorder is shared by the loop (which opens and closes the turn), the speak pipeline (first
``reply.delta``) and the player (first synthesised chunk, first audible block, the latter stamped
on PortAudio's callback thread) — hence the lock. Nothing in here awaits, so it is safe to call
from the event loop and from the device thread alike.
"""

from __future__ import annotations

import math
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Literal, TypeAlias

from allice_core.ipc.events import (
    BackendLatency,
    LatencyMetricName,
    LatencyStatus,
)

__all__ = [
    "LATENCY_METRICS",
    "LATENCY_TURNS_DEFAULT",
    "LATENCY_TURNS_MAX",
    "LATENCY_WINDOW",
    "LatencyMark",
    "LatencyRecorder",
    "LatencyStats",
    "MetricStats",
    "TurnLatency",
    "TurnStopwatch",
    "percentile",
]
#: How many finished turns the rolling window keeps (and computes the percentiles over).
LATENCY_WINDOW: Final = 50

#: How many per-turn records ``GET /voice/latency`` returns by default, and the most it will.
LATENCY_TURNS_DEFAULT: Final = 20
LATENCY_TURNS_MAX: Final = LATENCY_WINDOW

#: The metrics in report order; the payload carries every one of them, empty or not.
LATENCY_METRICS: Final[tuple[LatencyMetricName, ...]] = (
    "eou_ms",
    "stt_ms",
    "llm_first_ms",
    "tts_first_ms",
    "total_ms",
    "tts_synth_ms",
    "playback_start_ms",
)

#: A boundary the speak path can observe inside a turn. ``eou`` is not here: it is derived from
#: the frame processor's two stamps when the turn opens (see :class:`TurnStopwatch`).
LatencyMark: TypeAlias = Literal[
    "stt_done",
    "final",
    "llm_first",
    "tts_synth",
    "tts_first",
]


def percentile(values: Sequence[float], q: float) -> float | None:
    """Nearest-rank percentile of ``values`` (``q`` in 0..1), or ``None`` when it is empty.

    Nearest-rank is used on purpose: ``p95`` of ten turns is the slowest of those ten, which is
    what a latency budget talks about. No interpolation, no half-turns.
    """
    if not 0.0 <= q <= 1.0:
        raise ValueError("q must be between 0 and 1")
    ordered = sorted(values)
    if not ordered:
        return None
    rank = max(1, math.ceil(q * len(ordered)))
    return ordered[min(rank, len(ordered)) - 1]


@dataclass(frozen=True, slots=True)
class MetricStats:
    """The rolling summary of one metric over the window."""

    count: int = 0
    p50: float | None = None
    p95: float | None = None
    minimum: float | None = None
    maximum: float | None = None

    @classmethod
    def of(cls, values: Sequence[float]) -> MetricStats:
        """Summarise ``values`` (empty → a zeroed entry, not an error)."""
        if not values:
            return cls()
        ordered = sorted(values)
        return cls(
            count=len(ordered),
            p50=percentile(ordered, 0.50),
            p95=percentile(ordered, 0.95),
            minimum=ordered[0],
            maximum=ordered[-1],
        )


@dataclass(frozen=True, slots=True)
class TurnLatency:
    """One finished turn. Every mark is milliseconds, or ``None`` when never reached."""

    turn_id: str
    status: LatencyStatus
    recorded_at: str
    eou_ms: float | None
    stt_ms: float | None
    llm_first_ms: float | None
    tts_first_ms: float | None
    total_ms: float | None
    tts_synth_ms: float | None = None
    playback_start_ms: float | None = None
    detail: str | None = None

    def payload(self) -> BackendLatency:
        """The ``backend.latency`` payload (also the shape ``GET /voice/latency`` lists)."""
        return BackendLatency(
            turnId=self.turn_id,
            status=self.status,
            recordedAt=self.recorded_at,
            eou_ms=self.eou_ms,
            stt_ms=self.stt_ms,
            llm_first_ms=self.llm_first_ms,
            tts_first_ms=self.tts_first_ms,
            total_ms=self.total_ms,
            tts_synth_ms=self.tts_synth_ms,
            playback_start_ms=self.playback_start_ms,
            detail=self.detail,
        )

    def describe(self) -> str:
        """One log-friendly line with every mark and the status (``none`` for a missing mark)."""
        return (
            f"status={self.status}"
            f" eou_ms={_format_ms(self.eou_ms)}"
            f" stt_ms={_format_ms(self.stt_ms)}"
            f" llm_first_ms={_format_ms(self.llm_first_ms)}"
            f" tts_first_ms={_format_ms(self.tts_first_ms)}"
            f" total_ms={_format_ms(self.total_ms)}"
            f" tts_synth_ms={_format_ms(self.tts_synth_ms)}"
            f" playback_start_ms={_format_ms(self.playback_start_ms)}"
        )

    def metric(self, name: LatencyMetricName) -> float | None:
        """One mark by name (the aggregator's accessor, typed without ``getattr``)."""
        return {
            "eou_ms": self.eou_ms,
            "stt_ms": self.stt_ms,
            "llm_first_ms": self.llm_first_ms,
            "tts_first_ms": self.tts_first_ms,
            "total_ms": self.total_ms,
            "tts_synth_ms": self.tts_synth_ms,
            "playback_start_ms": self.playback_start_ms,
        }[name]


def _format_ms(value: float | None) -> str:
    return "none" if value is None else f"{value:.1f}"


class TurnStopwatch:
    """The wall-clock marks of one turn, from a single injected clock. Pure, no I/O.

    ``voiced_at`` is when the VAD saw the last voiced frame and ``decided_at`` when it decided the
    utterance was over; the two are what make ``eou_ms`` and ``total_ms`` measure the real
    end-of-utterance wait instead of assuming the configured 700 ms.
    """

    def __init__(
        self,
        turn_id: str,
        *,
        clock: Callable[[], float],
        voiced_at: float | None = None,
        decided_at: float | None = None,
    ) -> None:
        self.turn_id = turn_id
        self._clock = clock
        self._started = clock()
        self._voiced = voiced_at
        self._decided = decided_at if decided_at is not None else self._started
        self._marks: dict[LatencyMark, float] = {}

    @property
    def eou_ms(self) -> float | None:
        """Last voiced frame → end-of-utterance decision, or ``None`` without VAD stamps."""
        if self._voiced is None:
            return None
        return _delta_ms(self._voiced, self._decided)

    def mark(self, mark: LatencyMark) -> float:
        """Stamp ``mark`` now and return the instant. The **first** stamp wins."""
        stamped = self._clock()
        self._marks.setdefault(mark, stamped)
        return stamped

    def has(self, mark: LatencyMark) -> bool:
        """Whether ``mark`` has been stamped."""
        return mark in self._marks

    def resolve(self, *, status: LatencyStatus, detail: str | None = None) -> TurnLatency:
        """Compute the record. Called once, when the turn ends."""
        marks = self._marks
        final = marks.get("final")
        llm_first = marks.get("llm_first")
        synth = marks.get("tts_synth")
        first_audio = marks.get("tts_first")
        # Without VAD stamps (a hand-driven turn) the turn's own start is the only anchor there is.
        anchor = self._voiced if self._voiced is not None else self._started
        return TurnLatency(
            turn_id=self.turn_id,
            status=status,
            recorded_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
            eou_ms=self.eou_ms,
            stt_ms=_delta_ms(self._decided, marks.get("stt_done")),
            llm_first_ms=_delta_ms(final, llm_first),
            tts_first_ms=_delta_ms(final, first_audio),
            total_ms=_delta_ms(anchor, first_audio),
            tts_synth_ms=_delta_ms(llm_first, synth),
            playback_start_ms=_delta_ms(synth, first_audio),
            detail=detail,
        )


def _delta_ms(start: float | None, end: float | None) -> float | None:
    """``end - start`` in milliseconds (rounded to 0.1), or ``None`` if either side is missing."""
    if start is None or end is None:
        return None
    return round((end - start) * 1_000.0, 1)


@dataclass(frozen=True, slots=True)
class LatencyStats:
    """The rolling window, as ``GET /voice/latency`` reports it."""

    #: Turns counted in the percentiles (``status == "ok"`` inside the window).
    count: int
    #: Every turn in the window, counted or not.
    recorded: int
    #: Ring capacity (how many turns the window holds).
    window: int
    #: ``recordedAt`` of the newest turn, or ``None`` before the first one.
    updated_at: str | None
    #: How many turns each outcome accounts for; a status that did not occur is absent.
    statuses: dict[str, int]
    #: One entry per :data:`LATENCY_METRICS` name, always present (an empty one has count 0).
    metrics: dict[str, MetricStats]
    #: Newest first.
    turns: tuple[TurnLatency, ...]
    detail: str | None = None

    @classmethod
    def empty(cls, *, detail: str | None = None, window: int = 0) -> LatencyStats:
        """A well-formed empty series (the route must answer before the first turn)."""
        return cls(
            count=0,
            recorded=0,
            window=window,
            updated_at=None,
            statuses={},
            metrics={name: MetricStats() for name in LATENCY_METRICS},
            turns=(),
            detail=detail,
        )


class LatencyRecorder:
    """Opens, marks and closes turns; keeps the bounded rolling window.

    One instance per process. :meth:`begin` is called by the loop when a turn starts,
    :meth:`mark` by whoever crosses a boundary (loop, speak pipeline, player — possibly on the
    device thread) and :meth:`finish` by the loop when the turn ends. A mark for a turn that is
    not open (a typed chat, a voice preview, a late device callback after the turn was closed) is
    a silent no-op, which is what keeps correlation by ``turnId`` from needing a second registry.
    """

    def __init__(
        self,
        *,
        window: int = LATENCY_WINDOW,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if window < 1:
            raise ValueError("window must be positive")
        self._clock = clock
        self._window = window
        self._records: deque[TurnLatency] = deque(maxlen=window)
        self._open: dict[str, TurnStopwatch] = {}
        self._lock = threading.RLock()

    @property
    def window(self) -> int:
        """How many finished turns the rolling window keeps."""
        return self._window

    @property
    def open_turns(self) -> int:
        """How many turns are currently being measured."""
        with self._lock:
            return len(self._open)

    def begin(
        self,
        turn_id: str,
        *,
        voiced_at: float | None = None,
        decided_at: float | None = None,
    ) -> TurnStopwatch:
        """Start measuring ``turn_id`` (replacing a previous open stopwatch with the same id)."""
        watch = TurnStopwatch(
            turn_id, clock=self._clock, voiced_at=voiced_at, decided_at=decided_at
        )
        with self._lock:
            self._open[turn_id] = watch
        return watch

    def mark(self, turn_id: str, mark: LatencyMark) -> None:
        """Stamp one boundary of the open turn ``turn_id`` (no-op when it is not open)."""
        with self._lock:
            watch = self._open.get(turn_id)
            if watch is not None:
                watch.mark(mark)

    def finish(
        self,
        turn_id: str,
        *,
        status: LatencyStatus,
        detail: str | None = None,
    ) -> TurnLatency | None:
        """Close the turn and add it to the window; ``None`` if it was not open."""
        with self._lock:
            watch = self._open.pop(turn_id, None)
            if watch is None:
                return None
            record = watch.resolve(status=status, detail=detail)
            self._records.append(record)
            return record

    def finish_all(
        self,
        *,
        status: LatencyStatus,
        detail: str | None = None,
    ) -> tuple[TurnLatency, ...]:
        """Close every open turn (shutdown, or a turn the loop lost track of)."""
        with self._lock:
            pending = tuple(self._open)
        records: list[TurnLatency] = []
        for turn_id in pending:
            record = self.finish(turn_id, status=status, detail=detail)
            if record is not None:
                records.append(record)
        return tuple(records)

    def reset(self) -> None:
        """Forget every turn and every record (tests, and "start over" diagnostics)."""
        with self._lock:
            self._records.clear()
            self._open.clear()

    def stats(self, limit: int = LATENCY_TURNS_DEFAULT) -> LatencyStats:
        """Summarise the window and return the newest ``limit`` turns with it."""
        with self._lock:
            records = tuple(self._records)
        counted = tuple(record for record in records if record.status == "ok")
        metrics: dict[str, MetricStats] = {
            name: MetricStats.of(
                [value for record in counted if (value := record.metric(name)) is not None]
            )
            for name in LATENCY_METRICS
        }
        statuses = Counter(record.status for record in records)
        wanted = max(0, min(limit, len(records)))
        ordered_statuses: tuple[LatencyStatus, ...] = ("ok", "failed", "cancelled", "barged-in")
        return LatencyStats(
            count=len(counted),
            recorded=len(records),
            window=self._window,
            updated_at=records[-1].recorded_at if records else None,
            statuses={status: statuses[status] for status in ordered_statuses if statuses[status]},
            metrics=metrics,
            turns=tuple(reversed(records))[:wanted],
        )
