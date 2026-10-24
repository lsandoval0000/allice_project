# Sub-Plan: Allice Memory — SQLite + sqlite-vec + Fact Extraction
> Slug: allice-memory · Parent index: .aiw/global-plan.md · Status: Draft · Created 2026-10-23

## Why
Phase 3: continuity. Gives Allice persistent episodic, semantic, and procedural memory in a single SQLite database at `%APPDATA%\Allice` with sqlite-vec vector search and mem0-style fact extraction after each turn (approved decision 6). Exit: "Allice remembers X from a previous session" without the user re-telling.

## Success Criteria
- [ ] Every chat turn (text or voice) is persisted with timestamps; after each assistant turn, structured memory ops are extracted and applied to `semantic_facts`.
- [ ] New turns automatically retrieve the top-k relevant facts + episode summaries and inject them into the chat agent's context — demonstrated by a session-boundary test ("tell me X" in session 2, asked about in session 3).
- [ ] Single DB file `%APPDATA%\Allice\allice.db` with WAL; all tables documented in schema.sql; sqlite-vec index rebuilt-able from scratch.
- [ ] Memory tab in Settings: search across facts/episodes, view, edit, delete ("forget"), and full reset with confirmation.
- [ ] Embeddings run locally on CPU (fastembed bge-small) — no embedding network calls.
- [ ] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` pass.

## What
- `memory/db.py`: opens/initializes the DB, loads the sqlite-vec extension, applies schema + migrations.
- Tables: `messages` (raw chronology, both modalities), `episodes` (session groupings + summaries), `semantic_facts` (atomic extracted facts w/ embedding BLOB + scope), `procedural_skills` (pointer rows for the skills sub-plan — created here, populated there), plus sqlite-vec virtual table `fact_vecs`.
- `memory/extractor.py`: after each assistant turn, one structured PydanticAI call (utility modality model) emits `MemoryOps(add/update/delete facts, episode_summary?)`; ops applied transactionally with provenance (source message ids).
- `memory/retriever.py`: kNN over sqlite-vec + recency weighting + dedupe; returns a context block injected into the chat agent's instructions.
- `memory/embedder.py`: fastembed `BGE-small-en-v1.5` int8 on CPU (32 GB RAM machine, trivial); single global instance.
- Settings → Memory tab UI + endpoints (`GET /memory/search`, `DELETE /memory/facts/{id}`, `POST /memory/reset`).

## Context & References

### Documentation & References
```yaml
- url: https://github.com/asg017/sqlite-vec
  why: sqlite-vec load_extension usage, vec0 virtual tables, kNN queries (`WHERE k = :k`); pure-C extension loadable from Python sqlite3 via enable_load_extension
- url: https://qdrant.tech/documentation/embeddings/fastembed/  (or https://github.com/qdrant/fastembed)
  why: fastembed TextEmbedding API — model name "BGE-small-en-v1.5", .embed(list[str]) → numpy; int8-onnx on CPU
- doc: https://ai.pydantic.dev/output/ (Context7-verified earlier)
  critical: structured extraction: Agent(model, output_type=MemoryOps); use agent.run(...) not streaming — it's a background write, not user-facing
- url: https://www.sqlite.org/wal.html
  why: WAL mode for concurrent reader (UI) + writer (extraction)
- file: .aiw/plans/allice-core-chat.md
  why: agent.py + config.py patterns to mirror; memory injection point is the chat agent's instructions assembly
- file: .aiw/plans/allice-skeleton-shell.md
  why: settings schema (memory.enabled), %APPDATA%\Allice data home decision
- file: .aiw/research/options-report.md
  why: §2e recommended write-ahead pipeline + table design (messages/episodes/semantic_facts/procedural_skills)
```

### Current Codebase Structure
```bash
core/allice_core/{app.py, agent.py, config.py}   # FastAPI app, chat agent (run_turn), settings reader
src/pages/settings/tabs/placeholder.ts           # Memory tab placeholder to replace
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/memory/
├── __init__.py
├── db.py            # connection mgmt, sqlite-vec load, migrations, WAL
├── schema.sql       # canonical DDL (v1)
├── embedder.py      # fastembed wrapper, model name from settings/env
├── extractor.py     # MemoryOps structured extraction + application
├── retriever.py     # kNN + recency + dedupe → context block
├── episodes.py      # session grouping + summarization calls
└── api.py           # FastAPI router: /memory/* endpoints
core/tests/memory/{test_db.py, test_extractor.py, test_retriever.py, test_api.py}
src/pages/settings/tabs/memory.ts        # CREATE (replace placeholder section)
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (sqlite-vec): it is a run-time loadable extension — on Windows the .dll must ship next to the app (or come from the sqlite-vec pip package which bundles it); sqlite3.enable_load_extension(True) then conn.load_extension(path). The `sqlite-vec` PyPI package provides loadable_path().
# GOTCHA (sqlite-vec): vec0 virtual tables do NOT support partial index updates per-row conveniently — insert/delete rows into the vec table in the same transaction as the fact row; dim must match the embedder exactly (384 for BGE-small-en-v1.5) — changing embedder later requires a full re-embed migration.
# GOTCHA (sqlite3 Python): by default check_same_thread=True — the audio thread, API handlers, and extractor may all touch memory; use a single connection guarded by a lock or connection-per-thread with WAL.
# GOTCHA (fastembed): first run downloads model files — do it at sidecar boot (like STT), not on first turn; cache dir under %APPDATA%\Allice\models.
# GOTCHA (extraction LLM): extraction must NEVER use the user's chat model setting silently costing tokens — it targets the "utility" modality picker (approved decision 3) and can be disabled via memory.enabled.
# PATTERN: every extractor prompt includes few-shot examples of ops JSON; hallucinated refs (message ids not in DB) are rejected on apply.
```

## Task Tree
## 1. Database layer  [ ]  owner: builder
### 1.1. Schema + connection management  [ ]  owner: builder
- accept: fresh DB init creates all tables + vec index; reopening a v1 DB is a no-op; WAL enabled; pytest roundtrip insert/select incl. vec search
- how: CREATE core/allice_core/memory/db.py + schema.sql — MIRROR config.py conventions; sqlite-vec loaded via its pip package loadable_path(); db path %APPDATA%\Allice\allice.db (overridable via env for tests)
### 1.2. Message + episode recording hooks  [ ]  owner: builder
- accept: every run_turn writes user + assistant messages and links to the current episode; pytest proves linkage
- how: MODIFY core/allice_core/agent.py — call memory.record_turn(...) before/after streaming; CREATE memory/episodes.py (open new episode after 30 min gap)

## 2. Embedding + extraction  [ ]  owner: builder
### 2.1. Local embedder  [ ]  owner: builder
- accept: embedder.embed(["hola"]) returns float32[1,384]; model warm at boot; dim constant shared with schema
- how: CREATE core/allice_core/memory/embedder.py — fastembed TextEmbedding("BGE-small-en-v1.5"); singleton; boot warmup event on backend.status
### 2.2. Mem0-style fact extractor  [ ]  owner: builder
- accept: pytest with TestModel canned JSON: add/update/delete ops applied correctly; invalid ops rejected; provenance message ids enforced
- how: CREATE core/allice_core/memory/extractor.py — PydanticAI Agent(output_type=MemoryOps) on utility model; prompt with few-shot ops; apply() transactional
### 2.3. Post-turn pipeline  [ ]  owner: builder
- accept: a full simulated turn produces: messages rows, ≥1 fact row + vector, extraction latency <2 s and non-blocking (async task)
- how: MODIFY agent.py — schedule extraction task after reply.done; failures logged, never break chat

## 3. Retrieval into conversation  [ ]  owner: builder
### 3.1. Retriever  [ ]  owner: builder
- accept: given a query, returns top-k facts (kNN) merged with recency boost and dedupe; pure function, table-driven pytest
- how: CREATE core/allice_core/memory/retriever.py — vec kNN (k=12) + recency weight + fact-level dedupe
### 3.2. Context injection  [ ]  owner: builder
- accept: injected block appears in the agent's instructions for every turn when memory.enabled; pytest asserts the instruction contains retrieved facts
- how: MODIFY agent.py — build system context = base prompt + "Known facts:" block from retriever.query(latest user message)
### 3.3. Episode summaries  [ ]  owner: builder
- accept: episode summarized on close (≤120 words) and stored; summaries retrievable
- how: MODIFY episodes.py — summarize via utility model on episode close + on app exit

## 4. Memory UI  [ ]  owner: builder
### 4.1. Memory tab  [ ]  owner: builder
- accept: search box queries backend; facts/episodes listed with dates; delete works; "Forget everything" requires typed confirmation
- how: REPLACE src/pages/settings/tabs/placeholder.ts (memory section) — CREATE tabs/memory.ts; CREATE core/allice_core/memory/api.py router (search/list/delete/reset)

## 5. Memory validation  [ ]  owner: tester
### 5.1. Test suite  [ ]  owner: tester
- accept: all pytest memory suites green without GPU/network (TestModel + fixture embeddings)
- how: CREATE core/tests/memory/{test_db.py, test_extractor.py, test_retriever.py, test_api.py}
### 5.2. Persistence exit check (Phase 3 exit criterion)  [ ]  owner: tester
- accept: "remembers X from last session" demonstrated: restart app, ask about a fact from prior session, answer references it
- how: manual protocol: tell Allice a fact, restart, ask; record transcript excerpt in test report

## Implementation Blueprint

### Data Models
```sql
-- core/allice_core/memory/schema.sql (v1)
CREATE TABLE messages (id INTEGER PRIMARY KEY, ts REAL NOT NULL, role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
  text TEXT NOT NULL, modality TEXT NOT NULL DEFAULT 'chat', episode_id INTEGER REFERENCES episodes(id));
CREATE TABLE episodes (id INTEGER PRIMARY KEY, started_at REAL NOT NULL, ended_at REAL, summary TEXT);
CREATE TABLE semantic_facts (id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  scope TEXT NOT NULL DEFAULT 'user', confidence REAL NOT NULL DEFAULT 1.0, source_msg_ids TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE procedural_skills (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, path TEXT NOT NULL, trust TEXT NOT NULL DEFAULT 'draft',
  last_run_at REAL, success_count INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0);
CREATE VIRTUAL TABLE fact_vecs USING vec0(embedding float[384]);   -- rowid = semantic_facts.id
```
```python
# core/allice_core/memory/extractor.py — ops model
class FactOp(BaseModel): kind: Literal["add","update","delete"]; text: str | None = None; fact_id: int | None = None; confidence: float = 1.0
class MemoryOps(BaseModel): facts: list[FactOp] = []; episode_summary: str | None = None
```

### Pseudocode (with CRITICAL details)
```python
# retrieval + injection shape (retriever.py)
def query(text: str, k: int = 12) -> str:
    qv = embedder.embed([text])[0]
    rows = db.execute("SELECT rowid, distance FROM fact_vecs WHERE embedding = ? AND k = ?", (qv, k))  # sqlite-vec kNN
    facts = hydrate(rows)             # join semantic_facts WHERE deleted=0
    facts = recency_boost(facts) + dedupe(facts)   # cosine dup > 0.92 collapse
    return "Known facts about the user:\n- " + "\n- ".join(f.text for f in facts[:8]) if facts else ""
```

## Validation Loop
L1: `uv run ruff check . && uv run mypy .` (in core/) · `pnpm biome check . && pnpm exec tsc --noEmit` (root)
L2: `uv run pytest -q` (in core/) · `pnpm vitest run` (root, if any TS touched)
L3 (manual): persistence protocol above; memory tab search returns a known fact; delete removes it from future retrieval

## Anti-Patterns
- ❌ No cloud embedding APIs (approved decision 6: local CPU embeddings only).
- ❌ Don't store embeddings as separate files/pickle — SQLite BLOB + vec table only.
- ❌ Don't run extraction inline in the reply stream — it is a post-turn background task.
- ❌ Don't let extraction silently use the chat model — always the utility modality, and honor memory.enabled.
- ❌ Don't create a new DB elsewhere (project dir) — %APPDATA%\Allice is approved.

## Assumptions
- sqlite-vec Windows wheel loads from the pip package (verified pattern; if the machine's Python build rejects the extension, pin the bundled dll path explicitly).
- The utility-modality model handles structured JSON output reliably (PydanticAI retries on validation failure).

## Risks
- Embedding model language coverage: BGE-small-en is English-centric; Spanish facts may embed worse — mitigation: note in settings that retrieval quality for es is best-effort; bge-m3 is the drop-in upgrade (still CPU-viable) recorded as a future ruling.
- sqlite-vec API evolution — pin the package version in pyproject.toml.

## Implementation Notes
- `procedural_skills` table is created here but managed by the skills sub-plan — do not populate it beyond the schema.
- Keep extraction prompts small; they run after every turn for the life of the app.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:18] Sub-plan created — by: planner — basis: options-report.md §2e + approved decision 6 · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:18] Ruling: extraction calls target the "utility" modality picker (not the chat model) so users can assign a cheap model for housekeeping — by: planner — supersedes: none · approved-by: n/a

CONFIDENCE: 9/10 — simple, well-understood stack (SQLite + sqlite-vec + fastembed); only mild risk is Spanish embedding quality (documented upgrade path).
