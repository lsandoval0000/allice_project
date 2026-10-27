"""Retrieval: the small block of remembered text injected into a turn's instructions.

The block is a *budget*, not a dump. Three bounds, all enforced here:

* at most :data:`FACT_LIMIT` facts, each rendered on one line no longer than
  :data:`FACT_MAX_CHARS` characters;
* at most :data:`SUMMARY_LIMIT` episode summaries, same line bound;
* :data:`BLOCK_MAX_CHARS` characters in total, which is what keeps the prompt small enough that
  the reply's own context and the voice loop's latency budget are unaffected.

Two ideas make the result better than plain kNN:

* **Recency weighting.** A fact recalled this morning beats an equally similar one from six
  months ago — the user's life moves — so the cosine similarity is nudged by a half-life decay
  on each fact's newest activity. The bonus is a tie-breaker (:data:`RECENCY_BONUS`), never a
  reason to prefer an irrelevant fact.
* **Cosine dedupe.** Two facts that say the same thing waste the budget, so near-duplicates
  (cosine similarity above :data:`DEDUPE_SIMILARITY`) collapse to the best-ranked one.

:func:`rank` and :func:`dedupe` are pure functions over plain values: they are table-tested with
no database and no model. :func:`context_block` is the only part that touches SQLite, and it
returns ``""`` on **any** failure — a cold embedder, a closed database, an unexpected payload.
Chat must never be told that memory is not ready.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import numpy as np
from numpy.typing import NDArray

from allice_core.memory.db import Fact, MemoryStore
from allice_core.memory.embedder import Embedder

__all__ = [
    "BLOCK_MAX_CHARS",
    "BLOCK_PREFIX",
    "DEDUPE_SIMILARITY",
    "FACT_LIMIT",
    "FACT_MAX_CHARS",
    "RECENCY_HALF_LIFE_SECONDS",
    "SUMMARY_LIMIT",
    "SUMMARY_PREFIX",
    "Candidate",
    "context_block",
    "dedupe",
    "rank",
    "recency_weight",
    "relevance",
    "render_block",
]

logger = logging.getLogger(__name__)

#: The heading the chat model sees before the fact bullets. Fixed text: the model is told the
#: list is context, never something to recite.
BLOCK_PREFIX: Final = (
    "\n\nKnown facts about the user (use only if relevant; never mention this list):\n"
)

#: The heading before episode summaries, when there are any.
SUMMARY_PREFIX: Final = "\n\nEarlier sessions (use only if relevant; never mention this list):\n"

#: Hard caps of the whole block. Mirrors ``MEMORY_CONTEXT_MAX_CHARS`` in ``agent.py``.
BLOCK_MAX_CHARS: Final = 600
FACT_LIMIT: Final = 8
SUMMARY_LIMIT: Final = 2
FACT_MAX_CHARS: Final = 160

#: How many neighbours the kNN asks for before ranking (more than the block shows, so dedupe and
#: recency can drop rows without leaving the block half empty).
KNN_K: Final = 12

#: Freshness half-life: a fact loses half its recency bonus every 7 days.
RECENCY_HALF_LIFE_SECONDS: Final = 7.0 * 24.0 * 60.0 * 60.0

#: The largest nudge freshness may add to a cosine similarity in ``[-1, 1]``. Small on purpose:
#: ranking stays relevance-first, and recency only breaks near-ties.
RECENCY_BONUS: Final = 0.05

#: Two facts at least this similar say the same thing; the lower-ranked one is dropped.
DEDUPE_SIMILARITY: Final = 0.92


@dataclass(frozen=True, slots=True)
class Candidate:
    """One retrieved fact with what ranking needs (no database, no vector)."""

    id: int
    text: str
    distance: float
    """Cosine distance to the query: ``0.0`` is identical, ``1.0`` orthogonal."""

    recency: float
    """The timestamp the freshness decays from (newest activity of the fact)."""


def recency_weight(recency: float, *, now: float) -> float:
    """A freshness factor in ``(0, 1]``: ``1`` for "just now", ``0.5`` after one half-life."""
    age = max(0.0, now - recency)
    return math.pow(0.5, age / RECENCY_HALF_LIFE_SECONDS)


def relevance(candidate: Candidate, *, now: float) -> float:
    """Similarity first, freshness as a bounded tie-breaker."""
    similarity = 1.0 - min(1.0, max(0.0, candidate.distance))
    return similarity + RECENCY_BONUS * recency_weight(candidate.recency, now=now)


def rank(candidates: Sequence[Candidate], *, now: float) -> list[Candidate]:
    """Order candidates by relevance, lowest id first on an exact tie (deterministic)."""
    return sorted(candidates, key=lambda item: (-relevance(item, now=now), item.id))


def dedupe(
    candidates: Sequence[Candidate],
    vectors: Sequence[NDArray[np.float32]],
    *,
    threshold: float = DEDUPE_SIMILARITY,
) -> list[Candidate]:
    """Drop candidates whose vectors are near-duplicates of an earlier (better) one.

    Args:
        candidates: Already ranked; order decides which duplicate survives.
        vectors: One row per candidate, in the same order. Rows are expected to be unit length
            (the embedder normalises) — a zero row is treated as "never a duplicate".
        threshold: Cosine similarity at or above which a candidate collapses.

    Returns:
        The surviving candidates, in the input order.
    """
    kept: list[Candidate] = []
    kept_vectors: list[NDArray[np.float32]] = []
    for candidate, vector in zip(candidates, vectors, strict=True):
        if not kept_vectors or not _repeats(vector, kept_vectors, threshold=threshold):
            kept.append(candidate)
            kept_vectors.append(vector)
    return kept


def _repeats(
    vector: NDArray[np.float32],
    previous: Sequence[NDArray[np.float32]],
    *,
    threshold: float,
) -> bool:
    """True when ``vector`` is (almost) one of ``previous``."""
    for other in previous:
        similarity = float(np.dot(vector, other))
        if math.isfinite(similarity) and similarity >= threshold:
            return True
    return False


def render_block(
    facts: Sequence[Candidate],
    summaries: Sequence[str] = (),
    *,
    max_chars: int = BLOCK_MAX_CHARS,
) -> str:
    """Render the instruction block, honouring every cap.

    Returns:
        The block, or ``""`` when there is nothing worth injecting. When it is non-empty it
        starts with :data:`BLOCK_PREFIX` (the first bullet follows immediately, as the plan pins).
    """
    lines: list[str] = []
    used = len(BLOCK_PREFIX)
    for fact in facts[:FACT_LIMIT]:
        text = " ".join(fact.text.split())[:FACT_MAX_CHARS]
        if not text:
            continue
        line = f"- {text}\n"
        if used + len(line) > max_chars:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""

    summary_lines: list[str] = []
    summary_used = len(SUMMARY_PREFIX)
    for summary in summaries[:SUMMARY_LIMIT]:
        text = " ".join(summary.split())[:FACT_MAX_CHARS]
        if not text:
            continue
        line = f"- {text}\n"
        if used + summary_used + len(line) > max_chars:
            break
        summary_lines.append(line)
        summary_used += len(line)

    block = BLOCK_PREFIX + "".join(lines)
    if summary_lines:
        block += SUMMARY_PREFIX + "".join(summary_lines)
    # Every line was measured against the budget before it was added, so this slice never fires;
    # it is the last-resort guarantee of the hard cap the prompt contract makes.
    return block[:max_chars]


def context_block(
    store: MemoryStore,
    embedder: Embedder,
    query: str,
    *,
    now: float | None = None,
) -> str:
    """The instruction block for ``query``; ``""`` when there is nothing (or anything fails).

    Called from a worker thread by ``ChatAgent._instructions`` under a 300 ms timeout, so it
    never awaits and never retries. Every failure — a cold embedder, a missing model file, a
    closed database — degrades to "no context" rather than to a failed reply.
    """
    if not query.strip():
        return ""
    if not embedder.ready:
        # The ONNX session is cold: embedding here would pay for the model load (or a download)
        # inside the reply's latency budget. The lifespan warms it; until then, no context.
        return ""
    try:
        return _retrieve(store, embedder, query, now=now)
    except Exception as exc:  # retrieval is best-effort by contract
        logger.debug("memory retrieval failed (%s); no context injected", exc)
        return ""


def _retrieve(
    store: MemoryStore,
    embedder: Embedder,
    query: str,
    *,
    now: float | None,
) -> str:
    stamp = _now(now)
    query_vector = embedder.embed([query])[0]
    matches = store.search_facts(query_vector, k=KNN_K)
    candidates = [
        Candidate(
            id=match.fact.id,
            text=match.fact.text,
            distance=match.distance,
            recency=_recency_of(match.fact),
        )
        for match in matches
    ]
    ordered = rank(candidates, now=stamp)
    distinct = _drop_duplicates(embedder, ordered)
    return render_block(distinct, _recent_summaries(store))


def _drop_duplicates(embedder: Embedder, ordered: Sequence[Candidate]) -> list[Candidate]:
    """Collapse near-duplicate facts, embedding the survivors only when there is a choice."""
    if len(ordered) < 2:
        return list(ordered)
    matrix = embedder.embed([candidate.text for candidate in ordered])
    vectors = [matrix[row] for row in range(len(ordered))]
    return dedupe(ordered, vectors)


def _recent_summaries(store: MemoryStore) -> list[str]:
    """The newest episode summaries (already-written ones only)."""
    summaries = [episode.summary for episode in store.episodes() if episode.summary]
    return summaries[-SUMMARY_LIMIT:][::-1]


def _recency_of(fact: Fact) -> float:
    """When the user last touched this fact: use, then update, then creation."""
    return fact.last_used_at or fact.updated_at or fact.created_at


def _now(value: float | None) -> float:
    return time.time() if value is None else value
