"""Node 5(a)(b): the retrieval block, its budget, and the two pure ranking functions.

The ranking and dedupe tests are table-driven over plain values — no database, no model, no
network. The integration tests below them use the real store with :class:`HashingEmbedder`, which
is deterministic and downloads nothing.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import cast

import numpy as np
import pytest
from numpy.typing import NDArray

from allice_core import paths
from allice_core.memory import HashingEmbedder, MemoryStore
from allice_core.memory.embedder import Embedder, EmbeddingDimensionError
from allice_core.memory.retriever import (
    BLOCK_MAX_CHARS,
    BLOCK_PREFIX,
    FACT_LIMIT,
    FACT_MAX_CHARS,
    RECENCY_HALF_LIFE_SECONDS,
    SUMMARY_PREFIX,
    Candidate,
    context_block,
    dedupe,
    rank,
    recency_weight,
    render_block,
)

#: A fixed clock for every pure-function assertion.
NOW = 1_800_000_000.0


def _candidate(
    *,
    id: int = 1,
    text: str = "Se llama Luis.",
    distance: float = 0.1,
    age_seconds: float = 0.0,
) -> Candidate:
    return Candidate(id=id, text=text, distance=distance, recency=NOW - age_seconds)


def _unit(*values: float) -> NDArray[np.float32]:
    vector = np.array(values, dtype=np.float32)
    return np.asarray(vector / np.linalg.norm(vector), dtype=np.float32)


# --------------------------------------------------------------------------- pure functions


@pytest.mark.parametrize(
    ("age_seconds", "expected"),
    [
        (0.0, 1.0),
        (RECENCY_HALF_LIFE_SECONDS, 0.5),
        (2 * RECENCY_HALF_LIFE_SECONDS, 0.25),
        # A fact "from the future" (clock skew) is clamped to full freshness rather than >1.
        (-60.0, 1.0),
    ],
)
def test_recency_weight_halves_every_half_life(age_seconds: float, expected: float) -> None:
    assert recency_weight(NOW - age_seconds, now=NOW) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("distances", "ages", "expected"),
    [
        # Recency is a tie-breaker, not the criterion: a year-old but near-identical fact still
        # beats a fresh, unrelated one.
        ((0.10, 0.60), (365 * 86_400.0, 0.0), (1, 2)),
        # Tied distance: the fresher fact wins.
        ((0.20, 0.20), (30 * 86_400.0, 0.0), (2, 1)),
        # An exact tie on both goes to the lowest id, so the order is deterministic.
        ((0.20, 0.20), (0.0, 0.0), (1, 2)),
    ],
)
def test_rank_orders_by_relevance_then_freshness(
    distances: tuple[float, float],
    ages: tuple[float, float],
    expected: tuple[int, int],
) -> None:
    first = _candidate(id=1, distance=distances[0], age_seconds=ages[0])
    second = _candidate(id=2, distance=distances[1], age_seconds=ages[1])

    assert [candidate.id for candidate in rank([first, second], now=NOW)] == list(expected)


def test_rank_is_stable_for_an_empty_input() -> None:
    assert rank([], now=NOW) == []


@pytest.mark.parametrize(
    ("second", "collapses"),
    [
        ((1.0, 0.0), True),  # identical
        ((0.98, 0.19899749), True),  # ~0.98 cosine: a rephrasing
        ((0.8, 0.6), False),  # 0.8 cosine: related, but a different fact
        ((0.0, 1.0), False),  # orthogonal
        ((-1.0, 0.0), False),  # opposite
    ],
)
def test_dedupe_collapses_only_near_duplicates(
    second: tuple[float, float], collapses: bool
) -> None:
    first = _candidate(id=1, text="Vive en Madrid.")
    duplicate = _candidate(id=2, text="Reside en Madrid.")

    kept = dedupe([first, duplicate], [_unit(1.0, 0.0), _unit(*second)])

    assert [candidate.id for candidate in kept] == ([1] if collapses else [1, 2])


def test_dedupe_keeps_the_first_of_a_chain_of_duplicates() -> None:
    candidates = [_candidate(id=1), _candidate(id=2), _candidate(id=3)]
    vectors = [_unit(1.0, 0.0), _unit(0.999, 0.04), _unit(1.0, 0.0)]

    kept = dedupe(candidates, vectors)

    assert [candidate.id for candidate in kept] == [1]


# --------------------------------------------------------------------------- the block


def test_an_empty_result_renders_no_block_at_all() -> None:
    assert render_block([], []) == ""


def test_the_block_starts_with_the_exact_pinned_prefix() -> None:
    block = render_block([_candidate(text="Se llama Luis.")])

    assert block.startswith(
        "\n\nKnown facts about the user (use only if relevant; never mention this list):\n- "
    )
    assert block == BLOCK_PREFIX + "- Se llama Luis.\n"


def test_the_block_never_exceeds_eight_facts() -> None:
    facts = [_candidate(id=index, text=f"Dato {index}.") for index in range(1, 21)]

    block = render_block(facts)

    assert block.count("- ") == FACT_LIMIT


def test_the_block_never_exceeds_its_character_budget() -> None:
    facts = [_candidate(id=index, text="x" * FACT_MAX_CHARS) for index in range(1, 9)]

    block = render_block(facts)

    assert len(block) <= BLOCK_MAX_CHARS
    for line in block.splitlines():
        if line.startswith("- "):
            assert len(line) - 2 <= FACT_MAX_CHARS


def test_a_fact_is_truncated_to_one_line_of_160_characters() -> None:
    block = render_block([_candidate(text="y" * 400)])

    (line,) = [line for line in block.splitlines() if line.startswith("- ")]
    assert len(line) == FACT_MAX_CHARS + 2


def test_summaries_follow_the_facts_within_the_same_budget() -> None:
    facts = [_candidate(id=1, text="Se llama Luis.")]
    summaries = ["Hablaron del proyecto de voz.", "Pidió una lista de tareas."]

    block = render_block(facts, summaries)

    assert SUMMARY_PREFIX in block
    assert block.index("Se llama Luis.") < block.index("Hablaron del proyecto")
    assert len(block) <= BLOCK_MAX_CHARS


def test_at_most_two_summaries_are_rendered() -> None:
    block = render_block(
        [_candidate(text="Se llama Luis.")],
        ["Uno.", "Dos.", "Tres."],
    )

    assert block.count(SUMMARY_PREFIX.strip()) == 1
    assert "Tres." not in block


# --------------------------------------------------------------------------- integration


@pytest.fixture()
def db_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    return tmp_path / "allice.db"


@pytest.fixture()
def store(db_file: Path) -> Iterator[MemoryStore]:
    opened = MemoryStore.open(db_file)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture()
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


class ColdEmbedder:
    """An embedder whose model is not loaded yet (``fastembed`` before the boot warm-up)."""

    @property
    def dimension(self) -> int:
        return 384

    @property
    def ready(self) -> bool:
        return False

    def embed(self, texts: object) -> NDArray[np.float32]:
        raise AssertionError("a cold embedder must never be asked to embed")


class BrokenStore:
    """A store whose reads fail — the shape of a database closed underneath the app."""

    def search_facts(self, _vector: object, *, k: int = 8) -> list[object]:
        raise RuntimeError("database is closed")

    def episodes(self) -> list[object]:
        raise RuntimeError("database is closed")


def test_the_nearest_fact_is_rendered_first(store: MemoryStore, embedder: Embedder) -> None:
    for text in ("Vive en Madrid.", "Trabaja en Allice.", "Odia el café."):
        store.add_fact(text, embedder.embed([text])[0])

    block = context_block(store, embedder, "Odio el café", now=NOW)

    assert block.startswith(BLOCK_PREFIX)
    assert "Odia el café." in block
    assert block.index("Odia el café.") < block.index("Vive en Madrid.")


def test_an_empty_query_returns_no_block(store: MemoryStore, embedder: Embedder) -> None:
    store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])

    assert context_block(store, embedder, "   ", now=NOW) == ""


def test_an_empty_store_returns_no_block(store: MemoryStore, embedder: Embedder) -> None:
    assert context_block(store, embedder, "¿cómo me llamo?", now=NOW) == ""


def test_a_cold_embedder_returns_no_block(store: MemoryStore) -> None:
    cold = ColdEmbedder()

    assert context_block(store, cold, "¿cómo me llamo?", now=NOW) == ""


def test_a_failing_store_returns_no_block() -> None:
    broken = cast(MemoryStore, BrokenStore())

    assert context_block(broken, HashingEmbedder(), "¿cómo me llamo?", now=NOW) == ""


def test_a_mismatched_embedding_dimension_returns_no_block(
    store: MemoryStore, embedder: Embedder
) -> None:
    """A model swap with a different width must degrade, never raise into the turn."""
    store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])

    class WrongWidth(HashingEmbedder):
        def embed(self, texts: object) -> NDArray[np.float32]:
            raise EmbeddingDimensionError("384 expected, 768 provided")

    assert context_block(store, WrongWidth(), "¿dónde vivo?", now=NOW) == ""


def test_a_forgotten_fact_never_reaches_the_block(store: MemoryStore, embedder: Embedder) -> None:
    fact_id = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    store.forget_fact(fact_id)

    assert context_block(store, embedder, "Vive en Madrid", now=NOW) == ""


def test_a_closed_episode_summary_is_injected_after_the_facts(
    store: MemoryStore, embedder: Embedder
) -> None:
    store.add_message("turn-1", "user", "hola", ts=1_000.0)
    store.add_message("turn-2", "user", "hola otra vez", ts=10_000.0)  # closes the first episode
    (candidate,) = store.summary_candidates()
    store.set_episode_summary(candidate.id, "Se presentó y pidió el estado del proyecto.")
    store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])

    block = context_block(store, embedder, "¿dónde vivo?", now=NOW)

    assert SUMMARY_PREFIX in block
    assert "Se presentó y pidió el estado del proyecto." in block
    assert len(block) <= BLOCK_MAX_CHARS
