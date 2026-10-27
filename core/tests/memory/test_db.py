"""Nodes 1-3: the database, its schema, episode boundaries and the sqlite-vec index.

Everything here runs without a model download: the embedder is :class:`HashingEmbedder` unless a
test is marked ``embedding`` (deselected by default, run with ``uv run pytest -m embedding``).
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from allice_core import paths
from allice_core.agent import ChatAgent
from allice_core.ipc.bus import EventBus
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.memory import (
    EMBEDDING_DIM,
    FastEmbedder,
    HashingEmbedder,
    MemoryStore,
    MemoryUnavailable,
    open_db,
)
from allice_core.memory.db import MessageModality, MessageStatus
from allice_core.memory.embedder import EmbeddingDimensionError


@pytest.fixture()
def db_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A database path inside the test's own data home (never the real ``%APPDATA%``)."""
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


class StoreMemory:
    """The ``TurnMemory`` shape the agent needs, backed by the real store.

    This is the seam node 4 fills in (extraction, retrieval); here it is only what node 2
    promises: the user row before the model call and an assistant row whatever happens.
    """

    def __init__(self, store: MemoryStore) -> None:
        self.store = store
        self.user_ids: list[int] = []

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        message_id = self.store.add_message(
            turn_id, "user", text, modality=_as_modality(modality)
        )
        self.user_ids.append(message_id)
        return message_id

    def record_assistant(
        self, turn_id: str, text: str, *, modality: str, status: str, mood: str | None
    ) -> None:
        self.store.add_message(
            turn_id,
            "assistant",
            text,
            modality=_as_modality(modality),
            status=_as_status(status),
            mood=mood,
        )

    def context_block(self, query: str) -> str:
        return ""


def _as_modality(value: str) -> MessageModality:
    return "voice" if value == "voice" else "chat"


def _as_status(value: str) -> MessageStatus:
    if value == "ok":
        return "ok"
    return "cancelled" if value == "cancelled" else "error"


def _routed(model: Model) -> RoutedModel:
    """Wrap a local model the way ``build_model`` would (inert client, no I/O)."""
    base = "https://gateway.example.test/v1"
    return RoutedModel(
        info=ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url=base,
        client=AsyncOpenAI(api_key="test-key", base_url=base),
    )


def _agent(bus: EventBus, memory: StoreMemory, model: Model) -> ChatAgent:
    routed = _routed(model)
    return ChatAgent(bus, model_provider=lambda _modality: routed, memory=memory)


def _vector(embedder: HashingEmbedder, text: str) -> np.ndarray:
    return np.asarray(embedder.embed([text])[0], dtype=np.float32)


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# --------------------------------------------------------------------------- schema & connection


def test_a_fresh_database_has_the_documented_schema(store: MemoryStore) -> None:
    names = _table_names(store.connection)

    assert {"episodes", "messages", "semantic_facts", "procedural_skills", "fact_vecs"} <= names
    assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 1
    # The vec0 width comes from the single Python constant, never a second literal.
    ddl = str(
        store.connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'fact_vecs'"
        ).fetchone()[0]
    )
    assert f"float[{EMBEDDING_DIM}]" in ddl
    assert "distance_metric=cosine" in ddl.replace(" ", "")


def test_the_connection_is_wal_with_foreign_keys_and_a_busy_timeout(store: MemoryStore) -> None:
    journal_mode = store.connection.execute("SELECT journal_mode FROM pragma_journal_mode")
    assert journal_mode.fetchone()[0] == "wal"
    assert store.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert store.connection.execute("PRAGMA busy_timeout").fetchone()[0] == 3000


def test_a_second_connection_can_read_while_the_first_writes(
    store: MemoryStore, db_file: Path
) -> None:
    """WAL is what keeps the HTTP handlers answering during an agent write."""
    store.connection.execute("BEGIN IMMEDIATE")
    store.connection.execute("INSERT INTO episodes (started_at) VALUES (1.0)")

    reader = sqlite3.connect(db_file, timeout=0.0)
    reader.row_factory = sqlite3.Row
    try:
        assert reader.execute("SELECT journal_mode FROM pragma_journal_mode").fetchone()[0] == "wal"
        # Its own snapshot: the uncommitted episode is invisible, and the read does not block.
        assert reader.execute("SELECT COUNT(*) FROM episodes").fetchone()[0] == 0
        assert reader.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        reader.close()
        store.connection.rollback()

    assert _count(store.connection, "episodes") == 0


def test_reopening_a_database_changes_nothing(db_file: Path) -> None:
    first = MemoryStore.open(db_file)
    before = _table_names(first.connection)
    first.add_message("turn-1", "user", "hola", ts=100.0)
    first.close()

    second = MemoryStore.open(db_file)
    try:
        assert second.connection.execute("PRAGMA user_version").fetchone()[0] == 1
        assert _table_names(second.connection) == before
        assert [message.text for message in second.messages()] == ["hola"]
        # The extension is registered on every open, not only on migration.
        assert second.search_facts(_vector(HashingEmbedder(), "hola"), k=3) == []
    finally:
        second.close()


def test_a_newer_schema_version_is_refused_instead_of_touched(db_file: Path) -> None:
    MemoryStore.open(db_file).close()
    conn = sqlite3.connect(db_file)
    try:
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(MemoryUnavailable, match="newer than this build"):
        open_db(db_file)

    conn = sqlite3.connect(db_file)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 99
        assert "messages" in {str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")}
    finally:
        conn.close()


def test_a_vector_extension_that_cannot_load_degrades_without_writing(db_file: Path) -> None:
    def refuse(_conn: sqlite3.Connection) -> None:
        raise MemoryUnavailable("sqlite-vec could not be loaded: no such module")

    with pytest.raises(MemoryUnavailable, match="sqlite-vec"):
        open_db(db_file, loader=refuse)

    conn = sqlite3.connect(db_file)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert {"episodes", "messages", "semantic_facts"} & {
            str(row[0]) for row in conn.execute("SELECT name FROM sqlite_master")
        } == set()
    finally:
        conn.close()


# --------------------------------------------------------------------------- episodes


def test_an_episode_is_reused_under_thirty_minutes_and_closed_at_the_gap(
    store: MemoryStore,
) -> None:
    store.add_message("turn-1", "user", "hola", ts=0.0)
    store.add_message("turn-1", "assistant", "hey", ts=60.0)
    store.add_message("turn-2", "user", "¿y ahora?", ts=60.0 + 1799.0)

    episodes = store.episodes()
    assert len(episodes) == 1
    assert episodes[0].ended_at is None
    assert {message.episode_id for message in store.messages()} == {episodes[0].id}

    # Exactly 30 minutes since the newest message: the session is over.
    store.add_message("turn-3", "user", "buenas", ts=60.0 + 1799.0 + 1800.0)

    first, second = store.episodes()
    assert first.ended_at == 60.0 + 1799.0
    assert second.started_at == 60.0 + 1799.0 + 1800.0
    assert second.ended_at is None
    assert [message.episode_id for message in store.messages()] == [
        first.id,
        first.id,
        first.id,
        second.id,
    ]


def test_a_closed_episode_becomes_a_summary_candidate(store: MemoryStore) -> None:
    store.add_message("turn-1", "user", "hola", ts=0.0)
    assert store.summary_candidates() == []

    store.add_message("turn-2", "user", "tarde", ts=2 * 1800.0)
    assert len(store.episodes()) == 2

    candidates = store.summary_candidates()
    assert [candidate.id for candidate in candidates] == [store.episodes()[0].id]
    assert candidates[0].message_count == 1
    assert store.set_episode_summary(candidates[0].id, "Saludo inicial.") is True
    assert store.summary_candidates() == []
    assert store.episodes()[0].summary == "Saludo inicial."


def test_a_message_records_every_field_the_seam_passes(store: MemoryStore) -> None:
    message_id = store.add_message(
        "turn-voice",
        "assistant",
        "No pude terminar.",
        modality="voice",
        status="cancelled",
        mood="sad",
        ts=42.0,
    )

    (message,) = store.messages()
    assert message.id == message_id
    assert (message.turn_id, message.role, message.text) == (
        "turn-voice",
        "assistant",
        "No pude terminar.",
    )
    assert (message.modality, message.status, message.mood) == ("voice", "cancelled", "sad")
    assert message.ts == 42.0
    assert message.episode_id is not None


def test_a_transaction_composes_writes_and_rolls_back_together(store: MemoryStore) -> None:
    """``transaction()`` is what lets the extractor apply a whole turn's ops atomically."""
    with pytest.raises(RuntimeError, match="boom"), store.transaction():
        store.add_message("turn-1", "user", "hola", ts=1.0)
        raise RuntimeError("boom")

    assert store.messages() == []
    assert store.episodes() == []

    with store.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
        store.add_message("turn-1", "user", "hola", ts=1.0)

    assert len(store.messages()) == 1


# --------------------------------------------------------------------------- facts & vectors


def test_a_fact_and_its_vector_are_written_together_and_found_first(
    store: MemoryStore, embedder: HashingEmbedder
) -> None:
    luis = store.add_fact(
        "Luis works at Allice", _vector(embedder, "Luis works at Allice"), source_msg_ids=(7,)
    )
    store.add_fact("The cat is called Mochi", _vector(embedder, "The cat is called Mochi"))

    hits = store.search_facts(_vector(embedder, "Luis works at Allice"), k=5)

    assert hits[0].fact.id == luis
    assert hits[0].distance == pytest.approx(0.0, abs=1e-6)
    assert hits[0].fact.source_msg_ids == (7,)


def test_a_near_identical_phrase_still_returns_the_fact_first(
    store: MemoryStore, embedder: HashingEmbedder
) -> None:
    target = store.add_fact(
        "Luis trabaja en Allice", _vector(embedder, "Luis trabaja en Allice")
    )
    store.add_fact("Luis tiene un gato", _vector(embedder, "Luis tiene un gato"))

    hits = store.search_facts(_vector(embedder, "Luis trabaja en Allice."), k=5)

    assert hits[0].fact.id == target
    assert hits[0].distance < 0.001


def test_forgetting_a_fact_drops_its_vector_and_keeps_the_row(
    store: MemoryStore, embedder: HashingEmbedder
) -> None:
    fact_id = store.add_fact("Luis vive en Madrid", _vector(embedder, "Luis vive en Madrid"))

    assert store.forget_fact(fact_id) is True

    assert store.search_facts(_vector(embedder, "Luis vive en Madrid"), k=5) == []
    kept = store.get_fact(fact_id)
    assert kept is not None
    assert kept.deleted is True
    assert store.facts() == []
    assert [fact.id for fact in store.facts(include_deleted=True)] == [fact_id]
    assert _count(store.connection, "fact_vecs") == 0
    # Forgetting twice is a no-op, not an error.
    assert store.forget_fact(fact_id) is False


def test_updating_a_fact_replaces_its_vector(
    store: MemoryStore, embedder: HashingEmbedder
) -> None:
    fact_id = store.add_fact("Luis vive en Madrid", _vector(embedder, "Luis vive en Madrid"))
    moved = _vector(embedder, "Luis vive en Barcelona")

    assert store.update_fact(fact_id, "Luis vive en Barcelona", moved) is True

    hits = store.search_facts(moved, k=5)
    assert hits[0].fact.id == fact_id
    assert hits[0].fact.text == "Luis vive en Barcelona"
    assert _count(store.connection, "fact_vecs") == 1
    assert store.update_fact(999, "nada", _vector(embedder, "nada")) is False


def test_a_mismatched_vector_is_rejected_before_anything_is_written(
    store: MemoryStore,
) -> None:
    with pytest.raises(EmbeddingDimensionError, match=str(EMBEDDING_DIM)):
        store.add_fact("demasiado corto", [0.1, 0.2, 0.3])

    assert _count(store.connection, "semantic_facts") == 0
    assert _count(store.connection, "fact_vecs") == 0

    fact_id = store.add_fact("correcto", [0.0] * (EMBEDDING_DIM - 1) + [1.0])
    with pytest.raises(EmbeddingDimensionError):
        store.update_fact(fact_id, "roto", [1.0])
    with pytest.raises(EmbeddingDimensionError):
        store.search_facts([1.0], k=3)

    unchanged = store.get_fact(fact_id)
    assert unchanged is not None
    assert unchanged.text == "correcto"


def test_a_non_finite_vector_is_rejected(store: MemoryStore) -> None:
    vector = [0.0] * EMBEDDING_DIM
    vector[3] = float("nan")

    with pytest.raises(EmbeddingDimensionError, match="non-finite"):
        store.add_fact("nan", vector)


def test_rebuild_index_recreates_the_table_and_re_embeds_every_live_fact(
    store: MemoryStore, embedder: HashingEmbedder
) -> None:
    luis = store.add_fact("Luis works at Allice", _vector(embedder, "Luis works at Allice"))
    mog = store.add_fact("Allice lives in Madrid", _vector(embedder, "Allice lives in Madrid"))
    gone = store.add_fact("Luis hates coffee", _vector(embedder, "Luis hates coffee"))
    store.forget_fact(gone)
    query = _vector(embedder, "Luis works at Allice")
    before = store.search_facts(query, k=5)

    store.connection.execute("DROP TABLE fact_vecs")
    assert "fact_vecs" not in _table_names(store.connection)

    assert store.rebuild_index(embedder) == 2

    after = store.search_facts(query, k=5)
    assert [hit.fact.id for hit in after] == [hit.fact.id for hit in before]
    assert after[0].fact.id == luis
    assert {hit.fact.id for hit in after} == {luis, mog}


# --------------------------------------------------------------------------- the agent seam


async def test_a_turn_through_the_agent_seam_writes_both_rows_with_its_modality(
    store: MemoryStore,
) -> None:
    memory = StoreMemory(store)
    bus = EventBus()
    agent = _agent(bus, memory, TestModel(custom_output_text="Hola. [mood:happy:0.6]"))

    await agent.run_turn("turn-chat", "me llamo Luis")
    await agent.run_turn("turn-voice", "¿y tú?", modality="voice")

    rows = store.messages()
    assert [(row.turn_id, row.role, row.modality, row.status) for row in rows] == [
        ("turn-chat", "user", "chat", "ok"),
        ("turn-chat", "assistant", "chat", "ok"),
        ("turn-voice", "user", "voice", "ok"),
        ("turn-voice", "assistant", "voice", "ok"),
    ]
    # The stored reply is what the user read: no mood tag, and the mood itself is a column.
    assert rows[1].text == "Hola."
    assert (rows[1].mood, rows[3].mood) == ("happy", "happy")
    assert rows[0].text == "me llamo Luis"
    # Both turns are in the one open episode, and the user row precedes the model call.
    episode_ids = {row.episode_id for row in rows}
    assert len(store.episodes()) == 1
    assert episode_ids == {store.episodes()[0].id}
    assert memory.user_ids == [rows[0].id, rows[2].id]


async def test_a_cancelled_and_a_failed_turn_are_persisted_with_their_status(
    store: MemoryStore,
) -> None:
    memory = StoreMemory(store)
    bus = EventBus()
    gate = asyncio.Event()  # never set: the turn is still streaming when barge-in arrives

    async def stalled(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "La historia empieza. "
        await gate.wait()
        yield "y nunca termina. "

    async def explode(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        yield "Hola "
        raise RuntimeError("gateway said no")

    cancelled = _agent(bus, memory, FunctionModel(stream_function=stalled))
    with bus.subscribe() as queue:
        task = asyncio.create_task(cancelled.run_turn("turn-cancel", "cuéntame un cuento"))
        for _ in range(3):  # reply.start, backend.status, the first delta
            await asyncio.wait_for(queue.get(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    failed = _agent(bus, memory, FunctionModel(stream_function=explode))
    await failed.run_turn("turn-error", "hola")

    rows = store.messages()
    assert [(row.turn_id, row.role, row.status) for row in rows] == [
        ("turn-cancel", "user", "ok"),
        ("turn-cancel", "assistant", "cancelled"),
        ("turn-error", "user", "ok"),
        ("turn-error", "assistant", "error"),
    ]
    # Only the text that actually reached the user is persisted for the cancelled turn.
    assert rows[1].text == "La historia empieza. "
    assert rows[3].text == "Hola "


# --------------------------------------------------------------------------- embedders


def test_the_test_embedder_is_deterministic_and_unit_length() -> None:
    first = HashingEmbedder().embed(["Luis trabaja en Allice"])[0]
    second = HashingEmbedder().embed(["Luis trabaja en Allice"])[0]

    assert first.shape == (EMBEDDING_DIM,)
    assert first.dtype == np.float32
    assert np.array_equal(first, second)
    assert float(np.linalg.norm(first)) == pytest.approx(1.0, abs=1e-6)
    # Punctuation is not a token: the same phrase with a full stop is (nearly) the same vector.
    assert float(np.dot(first, HashingEmbedder().embed(["Luis trabaja en Allice."])[0])) > 0.99


def test_embedding_an_empty_batch_keeps_the_declared_width() -> None:
    matrix = HashingEmbedder().embed([])

    assert matrix.shape == (0, EMBEDDING_DIM)
    assert matrix.dtype == np.float32


def test_a_whitespace_only_text_still_yields_a_usable_vector() -> None:
    vector = HashingEmbedder().embed(["   "])[0]

    assert float(np.linalg.norm(vector)) == pytest.approx(1.0)


def test_the_real_embedder_cache_lives_in_the_data_home_not_the_temp_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No download: construction must not touch the model, only resolve the cache path."""
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    built = FastEmbedder()

    assert built.cache_dir == tmp_path / "models" / "fastembed"
    assert built.ready is False
    assert built.dimension == EMBEDDING_DIM


@pytest.mark.embedding
def test_the_real_embedder_returns_normalized_float32_vectors_on_the_cpu(tmp_path: Path) -> None:
    built = FastEmbedder(cache_dir=tmp_path / "fastembed")
    cold = built.ready
    assert cold is False

    assert built.warmup() is True

    vectors = built.embed(["hola", "Luis trabaja en Allice"])
    assert vectors.shape == (2, EMBEDDING_DIM)
    assert vectors.dtype == np.float32
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-5)
    assert built.ready is True

    model = built._model
    assert model is not None
    session: Any = model.model
    assert session.model.get_providers() == ["CPUExecutionProvider"]


@pytest.mark.embedding
def test_a_fact_embedded_by_the_real_model_is_retrieved_by_its_own_text(
    tmp_path: Path, db_file: Path
) -> None:
    built = FastEmbedder(cache_dir=tmp_path / "fastembed")
    assert built.warmup() is True
    kept = MemoryStore.open(db_file)
    try:
        fact_id = kept.add_fact(
            "Luis trabaja en Allice", built.embed(["Luis trabaja en Allice"])[0]
        )
        kept.add_fact("El gato se llama Mochi", built.embed(["El gato se llama Mochi"])[0])

        hits = kept.search_facts(built.embed(["Luis trabaja en Allice"])[0], k=5)
    finally:
        kept.close()

    assert hits[0].fact.id == fact_id
    assert hits[0].distance < 0.001
