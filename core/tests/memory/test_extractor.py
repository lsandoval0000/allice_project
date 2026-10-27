"""Node 4(a)(b)(c): structured extraction — the operations, the validation and the apply.

No network and no model: the batch is a canned :class:`MemoryOps`, and the only thing that
touches a model is the ``utility``-slot assertion, which raises before any request is built.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from allice_core import paths
from allice_core.config import Modality
from allice_core.llm.opencode import NoKeyError, RoutedModel
from allice_core.memory import HashingEmbedder, MemoryStore
from allice_core.memory.embedder import Embedder
from allice_core.memory.extractor import (
    MAX_FACT_CHARS,
    EpisodeDigest,
    EpisodeSummary,
    EpisodeTranscript,
    FactOp,
    MemoryOpRejected,
    MemoryOps,
    TurnSnapshot,
    UtilityExtractor,
    apply_ops,
    apply_summaries,
    turn_prompt,
)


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


def _turn(
    store: MemoryStore,
    *,
    turn_id: str = "turn-1",
    user: str = "Me llamo Luis.",
    assistant: str = "Encantada, Luis.",
    modality: str = "chat",
) -> TurnSnapshot:
    """Record one turn the way the agent does, and return the snapshot extraction sees."""
    store.add_message(turn_id, "user", user)
    store.add_message(turn_id, "assistant", assistant)
    rows = store.messages(turn_id=turn_id)
    return TurnSnapshot(
        turn_id=turn_id,
        user_text=user,
        assistant_text=assistant,
        modality=modality,
        message_ids=tuple(row.id for row in rows),
        known_facts=tuple(store.facts()),
    )


def test_a_canned_batch_adds_updates_and_forgets_exactly_once(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)
    keep = store.add_fact("Trabaja en Allice.", embedder.embed(["Trabaja en Allice."])[0])
    stale = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    ops = MemoryOps(
        ops=[
            FactOp(op="add", text="Odia el café.", source_msg_ids=list(turn.message_ids)),
            FactOp(op="update", fact_id=keep, text="Trabaja en Allice, en el equipo de voz."),
            FactOp(op="delete", fact_id=stale),
        ]
    )

    result = apply_ops(store, embedder, ops, turn)

    assert (result.added, result.updated, result.forgotten) == (1, 1, 1)
    assert result.total == 3
    live = {fact.id: fact.text for fact in store.facts()}
    assert live[keep] == "Trabaja en Allice, en el equipo de voz."
    assert "Odia el café." in live.values()
    # Soft-deleted: the row stays (with deleted=1), the vector row is gone, kNN cannot return it.
    forgotten = store.get_fact(stale)
    assert forgotten is not None and forgotten.deleted is True
    nearby = store.search_facts(embedder.embed(["Vive en Madrid"])[0], k=5)
    assert all(match.fact.id != stale for match in nearby)


def test_an_update_of_an_unknown_fact_is_rejected_and_nothing_is_written(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)
    ops = MemoryOps(
        ops=[
            FactOp(op="add", text="Se llama Luis."),
            FactOp(op="update", fact_id=999, text="Inventado."),
        ]
    )

    with pytest.raises(MemoryOpRejected, match="unknown fact 999"):
        apply_ops(store, embedder, ops, turn)

    assert store.facts() == []


def test_a_delete_of_an_unknown_fact_is_rejected_and_nothing_is_written(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)
    existing = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])

    with pytest.raises(MemoryOpRejected, match="unknown fact 12345"):
        apply_ops(
            store,
            embedder,
            MemoryOps(
                ops=[
                    FactOp(op="add", text="Se llama Luis."),
                    FactOp(op="delete", fact_id=12345),
                ]
            ),
            turn,
        )

    assert [fact.id for fact in store.facts()] == [existing]
    assert store.get_fact(existing).deleted is False  # type: ignore[union-attr]


def test_a_hallucinated_source_message_id_is_rejected(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)

    with pytest.raises(MemoryOpRejected, match="not written by turn"):
        apply_ops(
            store,
            embedder,
            MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.", source_msg_ids=[999])]),
            turn,
        )

    assert store.facts() == []


def test_provenance_defaults_to_the_turn_and_is_stored_on_the_fact(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)

    apply_ops(store, embedder, MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]), turn)

    (fact,) = store.facts()
    assert fact.source_msg_ids == turn.message_ids
    assert set(fact.source_msg_ids) <= set(turn.message_ids)


def test_a_fact_text_is_trimmed_and_bounded(store: MemoryStore, embedder: Embedder) -> None:
    turn = _turn(store)

    apply_ops(
        store,
        embedder,
        MemoryOps(ops=[FactOp(op="add", text="  Odia\n el   café.\t")]),
        turn,
    )

    (fact,) = store.facts()
    assert fact.text == "Odia el café."

    apply_ops(
        store, embedder, MemoryOps(ops=[FactOp(op="add", text="x" * (MAX_FACT_CHARS + 40))]), turn
    )
    assert max(len(item.text) for item in store.facts()) == MAX_FACT_CHARS


def test_an_operation_without_text_is_rejected(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)

    with pytest.raises(MemoryOpRejected, match="has no text"):
        apply_ops(store, embedder, MemoryOps(ops=[FactOp(op="add", text="   ")]), turn)


def test_an_empty_batch_writes_nothing(store: MemoryStore, embedder: Embedder) -> None:
    turn = _turn(store)

    result = apply_ops(store, embedder, MemoryOps(ops=[]), turn)

    assert result.total == 0
    assert store.facts() == []


def test_a_turn_with_no_recorded_messages_cannot_own_a_fact(
    store: MemoryStore, embedder: Embedder
) -> None:
    orphan = TurnSnapshot(
        turn_id="ghost", user_text="hola", assistant_text="hola", modality="chat", message_ids=()
    )

    with pytest.raises(MemoryOpRejected, match="no recorded messages"):
        apply_ops(
            store, embedder, MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]), orphan
        )

    assert store.facts() == []


def test_the_prompt_carries_the_known_facts_and_the_turn_ids(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store, user="Me llamo Luis.", assistant="Encantada, Luis.")
    fact = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    snapshot = TurnSnapshot(
        turn_id=turn.turn_id,
        user_text=turn.user_text,
        assistant_text=turn.assistant_text,
        modality=turn.modality,
        message_ids=turn.message_ids,
        known_facts=tuple(store.facts()),
    )

    prompt = turn_prompt(snapshot)

    assert f"[{fact}] Vive en Madrid." in prompt
    for message_id in turn.message_ids:
        assert str(message_id) in prompt
    assert "Me llamo Luis." in prompt


def test_summaries_for_an_episode_that_was_not_offered_are_rejected(
    store: MemoryStore,
) -> None:
    store.add_message("turn-1", "user", "hola")

    with pytest.raises(MemoryOpRejected, match="not a summary candidate"):
        apply_summaries(
            store,
            EpisodeDigest(summaries=[EpisodeSummary(episode_id=404, summary="Inventada.")]),
            [],
        )


def test_a_summary_is_written_for_a_closed_episode(store: MemoryStore) -> None:
    store.add_message("turn-1", "user", "hola", ts=1_000.0)
    store.add_message("turn-2", "user", "hola otra vez", ts=10_000.0)  # closes the first episode
    (closed,) = store.summary_candidates()
    transcript = EpisodeTranscript(
        id=closed.id,
        started_at=closed.started_at,
        ended_at=closed.ended_at,
        messages=tuple(store.episode_messages(closed.id)),
    )

    written = apply_summaries(
        store,
        EpisodeDigest(summaries=[EpisodeSummary(episode_id=closed.id, summary="  Saludo.  ")]),
        [transcript],
    )

    assert written == 1
    assert store.episodes()[0].summary == "Saludo."


async def test_the_extractor_asks_the_utility_slot_and_never_falls_back() -> None:
    """R-002: housekeeping calls use ``utility``; a failure there is the caller's to handle."""
    seen: list[Modality] = []

    def provider(modality: Modality) -> RoutedModel:
        seen.append(modality)
        raise NoKeyError("utility is not configured")

    extractor = UtilityExtractor(provider)
    turn = TurnSnapshot(
        turn_id="turn-1", user_text="hola", assistant_text="hola", modality="chat", message_ids=(1,)
    )

    with pytest.raises(NoKeyError):
        await extractor.extract(turn)

    assert seen == ["utility"]
