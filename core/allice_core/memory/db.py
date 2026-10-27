"""The memory database: one connection, one lock, WAL, and a version-gated schema.

Design rules, all of them consequences of how the sidecar is deployed:

* **One connection per process.** The event loop writes (a turn just ended) and
  ``asyncio.to_thread`` reads (retrieval), so the connection is opened with
  ``check_same_thread=False`` and every statement batch runs under one :class:`threading.RLock`.
* **WAL, foreign keys, a busy timeout.** ``PRAGMA journal_mode=WAL`` returns a row and has to run
  outside a transaction, before the schema script. WAL is what lets the HTTP handlers read while
  the agent is writing.
* **Migrations by ``PRAGMA user_version``.** Version 0 applies ``schema.sql`` and bumps to 1.
  A database written by a newer version is *refused* (:class:`MemoryUnavailable`) rather than
  touched: guessing at an unknown schema is how data is lost.
* **Nothing buffered for shutdown.** The shell kills the sidecar with a job object
  (``src-tauri/src/sidecar.rs``), so a lifespan hook may never run. Every write commits on its
  own, and episodes close on a time gap instead of at exit.
* **Degrade, never raise into chat.** A missing ``sqlite-vec``, an unreadable file or a newer
  schema all surface as :class:`MemoryUnavailable`, which the service turns into
  ``available: false``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, TypeAlias

import numpy as np
import sqlite_vec
from numpy.typing import NDArray

from allice_core.memory import episodes as episode_store
from allice_core.memory.embedder import EMBEDDING_DIM, Embedder, EmbeddingDimensionError
from allice_core.paths import db_path

__all__ = [
    "BUSY_TIMEOUT_MS",
    "SCHEMA_VERSION",
    "Counts",
    "Episode",
    "Fact",
    "FactMatch",
    "MemoryStore",
    "MemoryUnavailable",
    "Message",
    "MessageModality",
    "MessageRole",
    "MessageStatus",
    "ResetReport",
    "Vector",
    "load_vector_extension",
    "open_db",
]

logger = logging.getLogger(__name__)

#: The schema version this build writes and understands.
SCHEMA_VERSION: Final = 1

#: How long a writer waits for the lock before SQLite answers ``database is locked``.
BUSY_TIMEOUT_MS: Final = 3000

_SCHEMA_PATH: Final = Path(__file__).with_name("schema.sql")

#: SQL text with the vector width substituted from :data:`~.embedder.EMBEDDING_DIM`.
SCHEMA_SQL: Final = _SCHEMA_PATH.read_text(encoding="utf-8").format(embedding_dim=EMBEDDING_DIM)

MessageRole: TypeAlias = Literal["user", "assistant", "system"]
"""Checked by SQLite as well; the alias keeps the agent and the store in step."""

MessageModality: TypeAlias = Literal["chat", "voice"]
"""A typed turn is ``chat``; a spoken turn is ``voice``."""

MessageStatus: TypeAlias = Literal["ok", "error", "cancelled"]
"""How the turn actually ended — persisted for cancel and error too."""

Vector: TypeAlias = Sequence[float] | NDArray[np.float32]
"""An embedding: any float sequence, or the float32 row the embedder returns."""


class MemoryUnavailable(RuntimeError):
    """Memory cannot be used in this run; the service reports ``available: false``."""


@dataclass(frozen=True, slots=True)
class Fact:
    """One row of ``semantic_facts``."""

    id: int
    text: str
    created_at: float
    updated_at: float
    last_used_at: float | None
    scope: str
    confidence: float
    source_msg_ids: tuple[int, ...]
    deleted: bool


@dataclass(frozen=True, slots=True)
class FactMatch:
    """A fact and its cosine distance to the query (0.0 = identical)."""

    fact: Fact
    distance: float


@dataclass(frozen=True, slots=True)
class Message:
    """One row of ``messages``: the raw chronology of both modalities."""

    id: int
    turn_id: str
    ts: float
    role: str
    text: str
    modality: str
    status: str
    mood: str | None
    episode_id: int | None


@dataclass(frozen=True, slots=True)
class Episode:
    """One row of ``episodes``."""

    id: int
    started_at: float
    ended_at: float | None
    summary: str | None
    message_count: int = 0


@dataclass(frozen=True, slots=True)
class Counts:
    """How much memory holds, for ``GET /memory/status``."""

    facts: int = 0
    episodes: int = 0
    messages: int = 0


@dataclass(frozen=True, slots=True)
class ResetReport:
    """What a full reset removed."""

    messages: int = 0
    episodes: int = 0
    facts: int = 0

    @property
    def total(self) -> int:
        """Rows removed across the three tables (vectors follow their facts)."""
        return self.messages + self.episodes + self.facts


def load_vector_extension(conn: sqlite3.Connection) -> None:
    """Register ``vec0`` on ``conn``.

    The supported path is ``enable_load_extension(True)`` → ``sqlite_vec.load(conn)``. A
    locked-down interpreter can refuse the first call, so the packaged shared library is tried
    next; if both fail the exception is normalised to :class:`MemoryUnavailable`.

    Raises:
        MemoryUnavailable: the extension could not be loaded at all.
    """
    conn.enable_load_extension(True)
    try:
        try:
            sqlite_vec.load(conn)
        except (sqlite3.Error, OSError) as exc:
            logger.warning(
                "sqlite-vec did not load through sqlite_vec.load (%s); trying the packaged path",
                exc,
            )
            conn.load_extension(sqlite_vec.loadable_path())
    except (sqlite3.Error, OSError, AttributeError) as exc:
        raise MemoryUnavailable(f"sqlite-vec could not be loaded: {exc}") from exc
    finally:
        conn.enable_load_extension(False)


def open_db(
    path: Path | None = None,
    *,
    loader: Callable[[sqlite3.Connection], None] | None = None,
) -> sqlite3.Connection:
    """Open (creating if needed) and migrate the memory database.

    Args:
        path: Database file. Defaults to :func:`allice_core.paths.db_path`.
        loader: Vector-extension loader; tests inject a failing one. Defaults to
            :func:`load_vector_extension`.

    Returns:
        A connection in autocommit mode (``isolation_level=None``) with WAL, foreign keys and a
        busy timeout already configured. Statements commit on their own.

    Raises:
        MemoryUnavailable: the file cannot be opened, ``sqlite-vec`` cannot be loaded, or the
            database was written by a newer schema version.
    """
    target = path if path is not None else db_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MemoryUnavailable(
            f"the memory directory {target.parent} is not writable: {exc}"
        ) from exc

    try:
        conn = sqlite3.connect(target, check_same_thread=False, isolation_level=None)
    except sqlite3.Error as exc:
        raise MemoryUnavailable(f"the memory database {target} could not be opened: {exc}") from exc

    conn.row_factory = sqlite3.Row
    try:
        # WAL must be set outside a transaction, before the schema script creates anything.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise MemoryUnavailable(
                f"the memory database uses schema version {version}, "
                f"newer than this build's {SCHEMA_VERSION}"
            )
        # Always register vec0: without it an *existing* fact_vecs table cannot even be queried.
        (loader if loader is not None else load_vector_extension)(conn)
        if version < 1:
            # executescript commits implicitly — it is the schema, not a unit of work with the
            # version bump, which is a separate statement on purpose.
            conn.executescript(SCHEMA_SQL)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            logger.info("memory database %s migrated to schema %d", target, SCHEMA_VERSION)
    except Exception:
        conn.close()
        raise
    return conn


class MemoryStore:
    """All SQL the memory subsystem runs, serialised through one lock.

    The store knows nothing about models or scheduling: it takes vectors, not text, so an
    embedding failure can never leave a half-written fact row behind. Cost of that rule: callers
    embed first — an embed of a few short strings is microseconds for the test embedder and a few
    milliseconds on CPU for the real one.
    """

    def __init__(self, conn: sqlite3.Connection, *, lock: threading.RLock | None = None) -> None:
        self._conn = conn
        self._lock = lock if lock is not None else threading.RLock()

    # ------------------------------------------------------------------ lifecycle

    @classmethod
    def open(cls, path: Path | None = None) -> MemoryStore:
        """Open the database and wrap it (see :func:`open_db`)."""
        return cls(open_db(path))

    def close(self) -> None:
        """Close the connection (idempotent; the store is unusable afterwards)."""
        with self._lock:
            self._conn.close()

    @property
    def connection(self) -> sqlite3.Connection:
        """The underlying connection — for migrations in tests; don't write through it."""
        return self._conn

    # ------------------------------------------------------------------ writes

    @contextlib.contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One serialised, atomic batch: ``BEGIN IMMEDIATE`` … ``COMMIT``/``ROLLBACK``.

        Re-entrant: a nested call joins the transaction already open on this thread (the lock is
        a :class:`threading.RLock`), so a caller can compose several of the write methods into one
        unit of work — that is how the extraction ``apply_ops`` stays all-or-nothing.
        """
        with self._lock:
            if self._conn.in_transaction:
                yield self._conn
                return
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except Exception:
                self._conn.rollback()
                raise
            else:
                self._conn.commit()

    def add_message(
        self,
        turn_id: str,
        role: MessageRole,
        text: str,
        *,
        modality: MessageModality = "chat",
        status: MessageStatus = "ok",
        mood: str | None = None,
        ts: float | None = None,
    ) -> int:
        """Append one message to the open episode and return its id.

        The episode is resolved *inside* the same transaction, so the row can never point at an
        episode that a concurrent turn closed in between.
        """
        stamp = time.time() if ts is None else ts
        with self.transaction() as conn:
            episode_id = episode_store.ensure_episode(conn, stamp)
            cursor = conn.execute(
                "INSERT INTO messages (turn_id, ts, role, text, modality, status, mood, episode_id)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (turn_id, stamp, role, text, modality, status, mood, episode_id),
            )
            return int(cursor.lastrowid or 0)

    def add_fact(
        self,
        text: str,
        vector: Vector,
        *,
        source_msg_ids: Sequence[int] = (),
        scope: str = "user",
        confidence: float = 1.0,
        now: float | None = None,
    ) -> int:
        """Insert a fact and its vector row in one transaction; returns the fact id.

        Raises:
            EmbeddingDimensionError: ``vector`` is not :data:`EMBEDDING_DIM` long (nothing is
                written; the check happens before the transaction opens).
        """
        blob = _vector_blob(vector)
        stamp = time.time() if now is None else now
        with self.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO semantic_facts"
                " (text, created_at, updated_at, scope, confidence, source_msg_ids)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (text, stamp, stamp, scope, confidence, _ids_json(source_msg_ids)),
            )
            fact_id = int(cursor.lastrowid or 0)
            conn.execute(
                "INSERT INTO fact_vecs (rowid, embedding) VALUES (?, ?)", (fact_id, blob)
            )
            return fact_id

    def update_fact(
        self,
        fact_id: int,
        text: str,
        vector: Vector,
        *,
        source_msg_ids: Sequence[int] | None = None,
        now: float | None = None,
    ) -> bool:
        """Rewrite a live fact's text and vector in one transaction.

        Returns:
            ``False`` when no live fact has that id (nothing is written).
        """
        blob = _vector_blob(vector)
        stamp = time.time() if now is None else now
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT source_msg_ids FROM semantic_facts WHERE id = ? AND deleted = 0",
                (fact_id,),
            ).fetchone()
            if row is None:
                return False
            sources = (
                str(row["source_msg_ids"])
                if source_msg_ids is None
                else _ids_json(source_msg_ids)
            )
            conn.execute(
                "UPDATE semantic_facts SET text = ?, updated_at = ?, source_msg_ids = ?"
                " WHERE id = ?",
                (text, stamp, sources, fact_id),
            )
            # vec0 has no UPDATE of a vector in place: delete then insert, same transaction.
            conn.execute("DELETE FROM fact_vecs WHERE rowid = ?", (fact_id,))
            conn.execute(
                "INSERT INTO fact_vecs (rowid, embedding) VALUES (?, ?)", (fact_id, blob)
            )
            return True

    def forget_fact(self, fact_id: int, *, now: float | None = None) -> bool:
        """Soft-delete a fact: keep the row, drop its vector so kNN can never return it.

        Returns:
            ``False`` when no live fact has that id (nothing is written).
        """
        stamp = time.time() if now is None else now
        with self.transaction() as conn:
            cursor = conn.execute(
                "UPDATE semantic_facts SET deleted = 1, updated_at = ?"
                " WHERE id = ? AND deleted = 0",
                (stamp, fact_id),
            )
            if cursor.rowcount == 0:
                return False
            conn.execute("DELETE FROM fact_vecs WHERE rowid = ?", (fact_id,))
            return True

    def rebuild_index(self, embedder: Embedder, *, batch_size: int = 32) -> int:
        """Recreate ``fact_vecs`` if needed and re-embed every live fact.

        The supported recovery path after ``DROP TABLE fact_vecs`` (or a model swap): the schema
        script is idempotent, so re-applying it brings the virtual table back, and the rows are
        rebuilt from ``semantic_facts``.

        Embedding happens outside the write transaction — it is slow and must not hold the lock
        while the event loop is trying to record a turn. Returns the number of facts re-embedded.
        """
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
        facts = self.facts()
        vectors: list[Vector] = []
        for start in range(0, len(facts), batch_size):
            batch = facts[start : start + batch_size]
            matrix = embedder.embed([fact.text for fact in batch])
            vectors.extend(row for row in matrix)
        with self.transaction() as conn:
            conn.execute("DELETE FROM fact_vecs")
            for fact, vector in zip(facts, vectors, strict=True):
                conn.execute(
                    "INSERT INTO fact_vecs (rowid, embedding) VALUES (?, ?)",
                    (fact.id, _vector_blob(vector)),
                )
        logger.info("memory vector index rebuilt from %d facts", len(facts))
        return len(facts)

    def set_episode_summary(self, episode_id: int, summary: str) -> bool:
        """Store an episode summary (the post-turn summariser's write)."""
        with self.transaction() as conn:
            return episode_store.set_summary(conn, episode_id, summary)

    def reset(self) -> ResetReport:
        """Erase every message, episode and fact (the Memory tab's "Forget everything").

        The schema and ``PRAGMA user_version`` stay exactly as they are: this empties memory, it
        does not reinitialise the database, so the next turn reuses the same file and the same
        vector table. ``fact_vecs`` is deleted explicitly — ``vec0`` rows have no foreign key to
        follow.
        """
        with self.transaction() as conn:
            messages = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
            episodes = int(conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0])
            facts = int(conn.execute("SELECT COUNT(*) FROM semantic_facts").fetchone()[0])
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM episodes")
            conn.execute("DELETE FROM semantic_facts")
            conn.execute("DELETE FROM fact_vecs")
        logger.info(
            "memory reset: %d messages, %d episodes, %d facts removed", messages, episodes, facts
        )
        return ResetReport(messages=messages, episodes=episodes, facts=facts)

    # ------------------------------------------------------------------ reads

    def counts(self) -> Counts:
        """Row counts for the three tables (live facts only — a forgotten fact is gone)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT (SELECT COUNT(*) FROM semantic_facts WHERE deleted = 0) AS facts,"
                " (SELECT COUNT(*) FROM episodes) AS episodes,"
                " (SELECT COUNT(*) FROM messages) AS messages"
            ).fetchone()
        return Counts(
            facts=int(row["facts"]), episodes=int(row["episodes"]), messages=int(row["messages"])
        )

    def messages(
        self, *, turn_id: str | None = None, episode_id: int | None = None
    ) -> list[Message]:
        """The chronology, oldest first (optionally one turn's or one episode's rows)."""
        clauses: list[str] = []
        params: list[object] = []
        if turn_id is not None:
            clauses.append("turn_id = ?")
            params.append(turn_id)
        if episode_id is not None:
            clauses.append("episode_id = ?")
            params.append(episode_id)
        sql = "SELECT id, turn_id, ts, role, text, modality, status, mood, episode_id FROM messages"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [
            Message(
                id=int(row["id"]),
                turn_id=str(row["turn_id"]),
                ts=float(row["ts"]),
                role=str(row["role"]),
                text=str(row["text"]),
                modality=str(row["modality"]),
                status=str(row["status"]),
                mood=None if row["mood"] is None else str(row["mood"]),
                episode_id=None if row["episode_id"] is None else int(row["episode_id"]),
            )
            for row in rows
        ]

    def episode_messages(self, episode_id: int, *, limit: int = 0) -> list[Message]:
        """One episode's messages, oldest first.

        Args:
            episode_id: The episode to read.
            limit: Keep only the newest ``limit`` messages (``0`` = all of them). The summariser
                uses this so a long session cannot make one prompt unbounded.
        """
        rows = self.messages(episode_id=episode_id)
        if limit > 0:
            return rows[-limit:]
        return rows

    def episodes(self) -> list[Episode]:
        """Every episode, oldest first, with how many messages it holds."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT e.id AS id, e.started_at AS started_at, e.ended_at AS ended_at,"
                " e.summary AS summary, COUNT(m.id) AS message_count"
                " FROM episodes e LEFT JOIN messages m ON m.episode_id = e.id"
                " GROUP BY e.id ORDER BY e.id"
            ).fetchall()
        return [
            Episode(
                id=int(row["id"]),
                started_at=float(row["started_at"]),
                ended_at=None if row["ended_at"] is None else float(row["ended_at"]),
                summary=None if row["summary"] is None else str(row["summary"]),
                message_count=int(row["message_count"]),
            )
            for row in rows
        ]

    def summary_candidates(self, *, limit: int = 4) -> list[episode_store.SummaryCandidate]:
        """Closed, unsummarised episodes with at least one message (for the summariser)."""
        with self._lock:
            return episode_store.summary_candidates(self._conn, limit=limit)

    def facts(self, *, include_deleted: bool = False) -> list[Fact]:
        """Every fact, oldest first."""
        sql = f"SELECT {_FACT_COLUMNS} FROM semantic_facts f"
        if not include_deleted:
            sql += " WHERE f.deleted = 0"
        sql += " ORDER BY f.id"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [_fact(row) for row in rows]

    def get_fact(self, fact_id: int) -> Fact | None:
        """One fact by id (including a soft-deleted one), or ``None``."""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_FACT_COLUMNS} FROM semantic_facts f WHERE f.id = ?", (fact_id,)
            ).fetchone()
        return None if row is None else _fact(row)

    def search_facts(self, vector: Vector, *, k: int = 8) -> list[FactMatch]:
        """kNN over the live facts, nearest first.

        The predicate is ``MATCH``; ``embedding = ?`` is not a kNN query and returns nothing.
        Soft-deleted facts have no vector row, and are filtered again here so a stale row can
        never surface.
        """
        blob = _vector_blob(vector)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {_FACT_COLUMNS}, v.distance AS distance"
                " FROM fact_vecs v JOIN semantic_facts f ON f.id = v.rowid"
                " WHERE v.embedding MATCH ? AND k = ? AND f.deleted = 0"
                " ORDER BY v.distance",
                (blob, max(1, int(k))),
            ).fetchall()
        return [FactMatch(fact=_fact(row), distance=float(row["distance"])) for row in rows]

    def find_facts(self, text: str, *, limit: int = 50) -> list[Fact]:
        """Live facts containing ``text``, newest first (the Memory tab's search box).

        A literal, case-insensitive substring search rather than a kNN: an admin looking for a
        fact types words from it, and kNN would always answer with *something*, however
        unrelated. Folding happens in Python (``casefold``) because SQLite's ``lower()`` is
        ASCII-only and this app is used in Spanish too.
        """
        needle = text.strip().casefold()
        if not needle:
            return []
        matches = [fact for fact in self.facts() if needle in fact.text.casefold()]
        return list(reversed(matches))[: max(1, limit)]

    def find_episodes(self, text: str, *, limit: int = 50) -> list[Episode]:
        """Episodes whose summary or messages contain ``text``, newest first."""
        needle = text.strip().casefold()
        if not needle:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT episode_id, text FROM messages WHERE episode_id IS NOT NULL"
            ).fetchall()
        hits = {
            int(row["episode_id"])
            for row in rows
            if needle in str(row["text"]).casefold()
        }
        matches = [
            episode
            for episode in self.episodes()
            if episode.id in hits or needle in (episode.summary or "").casefold()
        ]
        return list(reversed(matches))[: max(1, limit)]


_FACT_COLUMNS: Final = (
    "f.id, f.text, f.created_at, f.updated_at, f.last_used_at, f.scope, f.confidence,"
    " f.source_msg_ids, f.deleted"
)


def _fact(row: sqlite3.Row) -> Fact:
    """Build a :class:`Fact` from a ``semantic_facts`` row."""
    return Fact(
        id=int(row["id"]),
        text=str(row["text"]),
        created_at=float(row["created_at"]),
        updated_at=float(row["updated_at"]),
        last_used_at=None if row["last_used_at"] is None else float(row["last_used_at"]),
        scope=str(row["scope"]),
        confidence=float(row["confidence"]),
        source_msg_ids=_ids_from_json(str(row["source_msg_ids"])),
        deleted=bool(row["deleted"]),
    )


def _ids_json(ids: Sequence[int]) -> str:
    """Provenance column: a JSON array of ``messages.id``."""
    return json.dumps([int(value) for value in ids])


def _ids_from_json(raw: str) -> tuple[int, ...]:
    """Read the provenance column back, tolerating a hand-edited row."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(parsed, list):
        return ()
    return tuple(int(value) for value in parsed if isinstance(value, int))


def _vector_blob(vector: Vector) -> bytes:
    """Validate a vector and bind it as the BLOB vec0 expects.

    Raises:
        EmbeddingDimensionError: wrong length or a non-finite value. Raised *before* any INSERT,
            so a mismatched embedding can never leave a fact with no vector behind.
    """
    values = [float(value) for value in vector]
    if len(values) != EMBEDDING_DIM:
        raise EmbeddingDimensionError(
            f"embedding has {len(values)} values; the fact index expects {EMBEDDING_DIM}"
        )
    if not all(math.isfinite(value) for value in values):
        raise EmbeddingDimensionError("embedding contains a non-finite value")
    return bytes(sqlite_vec.serialize_float32(values))
