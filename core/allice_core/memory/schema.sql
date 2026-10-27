-- Canonical v1 schema for the memory database (``%APPDATA%\Allice\allice.db``).
--
-- ``db.py`` applies this whole script once, at ``PRAGMA user_version = 0``, and then bumps the
-- version to 1. Every statement is idempotent, so the script is also what
-- ``MemoryStore.rebuild_index()`` re-runs to recreate a dropped ``fact_vecs`` table.
--
-- The vector width is templated from ``embedder.EMBEDDING_DIM``: this file and the embedder are
-- the only two places the dimension is mentioned, and ``db.py`` substitutes the Python constant
-- so it is spelled exactly once. Changing the model means a new width, which SQLite cannot alter
-- in place — drop ``fact_vecs`` and call ``rebuild_index()`` (the supported re-embed path).
--
-- Writes commit per statement: the shell kills the sidecar with a job object, so nothing may be
-- buffered for a shutdown hook.

-- One conversation session. `ensure_episode()` opens one and closes it once the gap since its
-- last message reaches `EPISODE_GAP_SECONDS` (30 min); `summary` is filled in later, on the
-- utility model, by the post-turn summariser.
CREATE TABLE IF NOT EXISTS episodes (
  id         INTEGER PRIMARY KEY,
  started_at REAL NOT NULL,
  ended_at   REAL,
  summary    TEXT
);

-- Raw chronology: every turn, both modalities, with the status the turn actually ended in.
-- `text` for a cancelled turn is what the user really saw (the deltas that were published).
CREATE TABLE IF NOT EXISTS messages (
  id         INTEGER PRIMARY KEY,
  turn_id    TEXT NOT NULL,
  ts         REAL NOT NULL,
  role       TEXT NOT NULL CHECK (role IN ('user','assistant','system')),
  text       TEXT NOT NULL,
  modality   TEXT NOT NULL DEFAULT 'chat' CHECK (modality IN ('chat','voice')),
  status     TEXT NOT NULL DEFAULT 'ok'   CHECK (status IN ('ok','error','cancelled')),
  mood       TEXT,
  episode_id INTEGER REFERENCES episodes(id)
);
CREATE INDEX IF NOT EXISTS messages_ts      ON messages(ts);
CREATE INDEX IF NOT EXISTS messages_turn    ON messages(turn_id);
CREATE INDEX IF NOT EXISTS messages_episode ON messages(episode_id);

-- Atomic facts about the user, with provenance. `deleted` is a soft delete ("forget"): the row
-- stays for audit and the vector row is removed in the same transaction.
CREATE TABLE IF NOT EXISTS semantic_facts (
  id             INTEGER PRIMARY KEY,
  text           TEXT NOT NULL,
  created_at     REAL NOT NULL,
  updated_at     REAL NOT NULL,
  last_used_at   REAL,
  scope          TEXT NOT NULL DEFAULT 'user',
  confidence     REAL NOT NULL DEFAULT 1.0,
  source_msg_ids TEXT NOT NULL,              -- JSON array of messages.id
  deleted        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS facts_live ON semantic_facts(deleted);

-- Schema-only in SP-5: SP-7 owns every write. Do not populate.
CREATE TABLE IF NOT EXISTS procedural_skills (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL UNIQUE,
  path         TEXT NOT NULL,
  trust        TEXT NOT NULL DEFAULT 'draft',
  last_run_at  REAL,
  success_count INTEGER NOT NULL DEFAULT 0,
  fail_count    INTEGER NOT NULL DEFAULT 0
);

-- sqlite-vec index over the live facts. `rowid` is `semantic_facts.id`; the width is the
-- template variable above. Queries must use `embedding MATCH ? AND k = ?` — an equality
-- predicate is not a kNN query and silently returns no rows.
CREATE VIRTUAL TABLE IF NOT EXISTS fact_vecs
  USING vec0(embedding float[{embedding_dim}] distance_metric=cosine);
