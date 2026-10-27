"""Episode boundaries, computed from the message chronology.

An *episode* is a conversation session: a run of turns with no long silence between them. The
sidecar is killed by the shell's job object, so there is no exit hook to close a session — the
boundary is a **gap in the data**, not a lifecycle event. The rule: the gap since the newest
message of the open episode is measured, and at :data:`EPISODE_GAP_SECONDS` (30 min) that episode
is closed and a new one opened by the next turn.

This is why the functions here take a raw connection and do no locking: they are called from
inside :meth:`~allice_core.memory.db.MemoryStore.add_message`'s write transaction, so the
episode a message lands in is decided atomically with the message itself.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from typing import Final

__all__ = [
    "EPISODE_GAP_SECONDS",
    "SummaryCandidate",
    "ensure_episode",
    "set_summary",
    "summary_candidates",
]

#: Silence that ends a session: 30 minutes. Also the summariser's "this episode is over" signal.
EPISODE_GAP_SECONDS: Final = 1800.0


@dataclass(frozen=True, slots=True)
class SummaryCandidate:
    """A closed episode that still needs a summary line."""

    id: int
    started_at: float
    ended_at: float
    message_count: int


def ensure_episode(conn: sqlite3.Connection, now: float | None = None) -> int:
    """Return the episode ``now`` belongs to, opening (and closing) episodes as needed.

    Reuses the open episode while the gap since its newest message is under
    :data:`EPISODE_GAP_SECONDS`; otherwise closes it at that newest message — the silence belongs
    to neither session, so the old episode must not stretch across it — and inserts a new one.

    Args:
        conn: The store's connection, already inside a write transaction.
        now: Timestamp of the message about to be written. Defaults to :func:`time.time`.

    Returns:
        The id of the episode the message belongs to.
    """
    stamp = time.time() if now is None else now
    open_episode = conn.execute(
        "SELECT id, started_at FROM episodes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if open_episode is None:
        return _open(conn, stamp)

    newest = conn.execute(
        "SELECT MAX(ts) FROM messages WHERE episode_id = ?", (int(open_episode["id"]),)
    ).fetchone()[0]
    # An episode with no messages yet is anchored at its own start.
    last_seen = float(newest) if newest is not None else float(open_episode["started_at"])
    if stamp - last_seen < EPISODE_GAP_SECONDS:
        return int(open_episode["id"])

    conn.execute(
        "UPDATE episodes SET ended_at = ? WHERE id = ?", (last_seen, int(open_episode["id"]))
    )
    return _open(conn, stamp)


def _open(conn: sqlite3.Connection, started_at: float) -> int:
    cursor = conn.execute("INSERT INTO episodes (started_at) VALUES (?)", (started_at,))
    return int(cursor.lastrowid or 0)


def summary_candidates(conn: sqlite3.Connection, *, limit: int = 4) -> list[SummaryCandidate]:
    """Closed episodes without a summary that actually contain messages, oldest first.

    Empty episodes are skipped: a session that never produced a message has nothing to summarise
    and would otherwise sit in the queue forever.
    """
    rows = conn.execute(
        "SELECT e.id AS id, e.started_at AS started_at, e.ended_at AS ended_at,"
        " COUNT(m.id) AS message_count"
        " FROM episodes e JOIN messages m ON m.episode_id = e.id"
        " WHERE e.summary IS NULL AND e.ended_at IS NOT NULL"
        " GROUP BY e.id"
        " ORDER BY e.ended_at"
        " LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    return [
        SummaryCandidate(
            id=int(row["id"]),
            started_at=float(row["started_at"]),
            ended_at=float(row["ended_at"]),
            message_count=int(row["message_count"]),
        )
        for row in rows
    ]


def set_summary(conn: sqlite3.Connection, episode_id: int, summary: str) -> bool:
    """Attach a summary to a closed episode; ``False`` when it is not a closable candidate."""
    cursor = conn.execute(
        "UPDATE episodes SET summary = ? WHERE id = ? AND ended_at IS NOT NULL",
        (summary, episode_id),
    )
    return cursor.rowcount > 0
