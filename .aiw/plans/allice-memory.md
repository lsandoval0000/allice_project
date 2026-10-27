# Sub-Plan: Allice Memory — SQLite + sqlite-vec + Fact Extraction
> Slug: allice-memory · Parent index: .aiw/global-plan.md · Status: Done · Created 2026-10-23

## Why
Phase 3: continuity. Gives Allice persistent episodic, semantic, and procedural memory in a single SQLite database at `%APPDATA%\Allice` with sqlite-vec vector search and mem0-style fact extraction after each turn (approved decision 6). Exit: "Allice remembers X from a previous session" without the user re-telling.

## Success Criteria
- [x] Every chat turn (text or voice) is persisted with timestamps; after each assistant turn, structured memory ops are extracted and applied to `semantic_facts`.
- [x] New turns automatically retrieve the top-k relevant facts + episode summaries and inject them into the chat agent's context — demonstrated by a session-boundary test ("tell me X" in session 2, asked about in session 3).
- [x] Single DB file `%APPDATA%\Allice\allice.db` with WAL; all tables documented in schema.sql; sqlite-vec index rebuilt-able from scratch.
- [x] Memory tab in Settings: search across facts/episodes, view, edit, delete ("forget"), and full reset with confirmation.
- [x] Embeddings run locally on CPU (fastembed bge-small) — no embedding network calls.
- [x] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` pass.

## What
- `allice_core/paths.py` (new): the single `%APPDATA%\Allice` computation — `app_base()`, `data_dir()`, `db_path()`, `ALLICE_DATA_DIR` override. `config.settings_path()` and `voice/assets.py` are refactored onto it (no fourth copy of the path logic).
- `memory/db.py` (new): one connection per process (`check_same_thread=False` + `threading.RLock`), `PRAGMA journal_mode=WAL`, `PRAGMA foreign_keys=ON`, `busy_timeout`, `sqlite_vec.load(conn)`, `PRAGMA user_version` migration runner that applies `schema.sql` at version 0 and refuses an unknown higher version by degrading (`available: false`), never by writing.
- `memory/schema.sql` (new, canonical v1 DDL): `episodes`, `messages` (raw chronology, both modalities, with per-turn `status`), `semantic_facts` (atomic facts + provenance), `procedural_skills` (schema-only; SP-7 populates it), and the `vec0` virtual table `fact_vecs(embedding float[384] distance_metric=cosine)` whose `rowid` is `semantic_facts.id`.
- `memory/embedder.py` (new): `Embedder` protocol + `FastEmbedder` (fastembed `TextEmbedding`, forced `providers=["CPUExecutionProvider"]`, `cache_dir=<data_dir>/models/fastembed`) + `HashingEmbedder` (deterministic 384-d token-hash vectors) used by every default-gate test. `EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"`, `EMBEDDING_DIM = 384` live here and are the only place the dimension is spelled.
- `memory/episodes.py` (new): 30-minute-gap episode boundaries computed from `MAX(messages.ts)` — no reliance on a shutdown hook — plus summary generation on the utility modality.
- `memory/extractor.py` (new): one structured PydanticAI call (`Agent(model, output_type=MemoryOps)`) on the utility modality, few-shot ops, then a transactional `apply()` that rejects hallucinated fact ids and enforces provenance (`source_msg_ids` ⊆ ids written this turn).
- `memory/retriever.py` (new): `context_block(query)` — sqlite-vec kNN (`MATCH ? AND k = ?`), recency weighting, cosine dedupe, hard character budget; returns `""` on any failure.
- `memory/service.py` (new): `MemoryService` implements the `TurnMemory` protocol the agent needs (`record_user`, `record_assistant`, `context_block`) and owns the bounded single-flight extraction/summary scheduler.
- `agent.py` (modified): `ChatAgent` gains an optional `memory` collaborator and a keyword-only `modality` argument; the reply instructions become `SYSTEM_PROMPT + block`; user row written before the model call, assistant row written in a `finally` so cancel and error are covered.
- `app.py` (modified): `create_app(memory: MemoryService | None = None)` plus eight route closures (`/memory/*`) in the same style as `/voice/*`; all mutations are `POST` so the CORS method list at `app.py:469` is untouched; no memory SSE events.
- `config.py` (modified): `Settings` gains `memory: MemorySettings` (`enabled: bool = True` — GR-011), matching the TS `MemorySettings` at `src/shared/settings.ts:134-136`, whose document default moves to `true` in the same change.
- Settings tab: `src/pages/settings/memoryApi.ts` (new, mirrors `voiceApi.ts`) + `src/pages/settings/tabs/memory.ts` (new) + `shell.ts` import/branch + the placeholder test rewritten.

## Context & References

### Documentation & References
```yaml
# MUST READ — include these in context window
- url: https://github.com/asg017/sqlite-vec/blob/main/site/using/python.md
  why: exact Python load sequence — `db.enable_load_extension(True)`, `sqlite_vec.load(db)`, `db.enable_load_extension(False)`. Also `sqlite_vec.loadable_path()` when the auto-load path fails on Windows.
  critical: kNN is `WHERE embedding MATCH ? AND k = ? ORDER BY distance` — NOT `WHERE embedding = ?`. The 2026-10-23 draft had `=` and would have returned nothing.

- url: https://github.com/asg017/sqlite-vec/blob/main/site/features/knn.md
  why: vec0 declaration with `distance_metric=cosine`; `k = :k` vs `LIMIT` (LIMIT needs SQLite ≥ 3.41); joining kNN results back to the base table.
  critical: pass the vector as `sqlite_vec.serialize_float32(vec)` (a BLOB); a raw numpy array or a Python list is not a valid binding for `MATCH`.

- url: https://github.com/qdrant/fastembed/blob/main/fastembed/text/text_embedding.py
  why: `TextEmbedding(model_name, cache_dir=..., providers=..., local_files_only=...)`; `embed(list[str]) -> Iterable[np.ndarray]`; `embedding_size`.
  critical: `providers` is mutually exclusive with `cuda`/`device_ids`. Do NOT use the default `Device.AUTO` — in this venv it resolves CUDA and would run the embedder on the same GPU as Kokoro.

- url: https://github.com/qdrant/fastembed/blob/main/docs/examples/Supported_Models.ipynb
  why: the supported-model list (dimension + size) for `BAAI/bge-small-en-v1.5` and the multilingual fallback.
  critical: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` is a supported 384-d model, so a Spanish upgrade is a one-constant change with no schema migration (see Risks).

- doc: https://ai.pydantic.dev/output/
  section: structured output / output_type
  critical: `Agent(model, output_type=MemoryOps)` and `agent.run(prompt)` — not streaming. Extraction is a background write, so the non-streaming call is correct.

- url: https://www.sqlite.org/wal.html
  why: WAL semantics; a reader (the HTTP handlers) and a writer (the agent) coexist; `PRAGMA journal_mode=WAL` must run outside a transaction.

- file: core/allice_core/app.py
  why: `create_app` factory at `:402`, collaborators at `:402-409`, CORS at `:466-474`, `/health` + `/chat` at `:478-524`, route-closure end + `return app` at `:638`. Every route is a closure over `settings_provider`/`agent`/`event_bus`/`voice_runtime` — there is no `APIRouter`.

- file: core/allice_core/agent.py
  why: `run_turn` at `:117-166`; `SYSTEM_PROMPT` module constant at `:58-70` passed verbatim at `:139`; `text = await result.get_output()` at `:149` (still carries the mood tag); `parse_mood(text).text` at `:161`; `reply.done` at `:162`, `reply.mood` at `:163-166`; `_fail` at `:171-174`; `except Exception` at `:150` does NOT catch `CancelledError`.

- file: core/allice_core/voice/speech.py
  why: `TurnRunner` protocol at `:95-102`; the voice call site `await self._runner.run_turn(...)` at `:397`; `_run_turn` re-raises `CancelledError` at `:398-399`.

- file: core/allice_core/config.py
  why: `Settings` at `:206-217` with `extra="ignore"` and no `memory` field; `settings_path()` at `:220-227`; `load_settings()` never raises and is called once per turn (`agent.py:190`).

- file: core/allice_core/voice/assets.py
  why: the second `%APPDATA%` computation — `_app_base()` at `:132-139`, `_cache_assets_dir()` at `:142-144`, `models_root()` at `:147-152`, `MODELS_DIR_ENV = "ALLICE_MODELS_DIR"` at `:61`.

- file: core/tests/test_app_ipc.py
  why: `test_the_ipc_routes_are_registered` at `:119-131`; `test_cors_answers_the_app_origins_only` at `:227-255` pins `allow_methods` to POST/GET; `create_app(settings_provider=Settings)` at `:120` (the class itself is the zero-arg callable — do not add a required `Settings` argument).

- file: core/tests/conftest.py
  why: `:17-20` autouse fixture closes PydanticAI's request gate — every test must work with no network.

- file: core/pyproject.toml
  why: `dependencies` at `:7-28` (`numpy` `:13`, `onnxruntime-gpu[cuda,cudnn]>=1.26,<1.27` `:23`); `[tool.uv] exclude-dependencies = ["onnxruntime"]` at `:50-51`; mypy strict + overrides at `:64-90`; pytest `addopts`/markers at `:92-102`.

- file: .aiw/worklogs/planning.md
  why: entry 2026-10-26 09:10, decision (2) — the in-repo `%TEMP%` probe showing that with `exclude-dependencies = ["onnxruntime"]` `uv lock` resolves `onnxruntime-gpu` alone, and that without it both distributions land and the CPU build wins. This is the evidence for decision 1 below.

- file: src/shared/settings.ts
  why: `MemorySettings` at `:134-136`, document default at `:211` (`false` today; GR-011 moves it to `true` — SP-1's file, a set-level change), parse at `:378`, write at `:404` — the TS shape is already complete; only Python and the tab are missing.

- file: src/pages/settings/shell.ts
  why: imports at `:13-16`; `TABS` at `:18-25` already contains `{id:"memory", label:"Memory"}`; `selectTab` chain at `:49-74` ends in the generic `renderPlaceholderTab` fallback at `:73`.

- file: src/pages/settings/voiceApi.ts
  why: the exact precedent for a sidecar client — `invoke("get_sidecar_port")` at `:255-263`, plain `fetch` to `http://127.0.0.1:<port>` at `:282-285`, `{ok:false,detail}` instead of throwing, `deps.discoverPort`/`deps.fetch` injectable at `:103-107`.

- file: src/pages/settings/settings.ui.test.ts
  why: `:306-315` is the placeholder test that must be rewritten — it clicks tab index 3 (Memory) and asserts `PLACEHOLDER_MESSAGE`.

- file: src-tauri/src/sidecar.rs
  why: `ENTRY_ARGS = ["run","python","-m","allice_core.main"]` at `:50`; termination is a job object + `Child::kill()` (`:436-448`), so uvicorn's lifespan shutdown is not guaranteed — nothing may depend on an exit hook.

- file: src/shared/api.ts
  why: `CHAT_EVENT_NAMES` at `:98-108` is a strict allow-list — an unlisted event name is dropped silently by the frontend (this sub-plan adds none).
```

### Current Codebase Structure
```bash
core/allice_core/
├── app.py                 # create_app factory (:402); route closures (:478-636); CORS (:466-474)
├── agent.py               # ChatAgent.run_turn (:117-166); SYSTEM_PROMPT (:58); reply.* events (:134-166)
├── config.py              # Settings (:206-217, extra="ignore"); settings_path() (:220-227)
├── main.py                # uvicorn entrypoint; no shutdown hook beyond lifespan
└── voice/
    ├── assets.py          # second %APPDATA% computation (:132-152); ALLICE_MODELS_DIR
    └── speech.py          # TurnRunner protocol (:95-102); run_turn call (:397)
core/tests/
├── conftest.py            # autouse: model requests forbidden (:17-20)
├── test_app_ipc.py        # route registration (:119) + CORS (:227)
└── voice/__init__.py      # subpackage marker required by strict mypy
src/pages/settings/
├── shell.ts               # TABS (:18) + selectTab chain (:49-74), placeholder fallback (:73)
├── voiceApi.ts            # sidecar client precedent (port + fetch, never throws)
├── settings.ui.test.ts    # placeholder assertion for the Memory tab (:306-315)
└── tabs/placeholder.ts    # one-message panel — NOT to be deleted (Skills/Permissions still use it)
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/
├── paths.py               # NEW  app_base()/data_dir()/db_path(); ALLICE_DATA_DIR override
├── config.py              # MOD  Settings.memory; settings_path() -> paths.data_dir()
├── agent.py               # MOD  modality kwarg; memory before/after; SYSTEM_PROMPT + block
├── app.py                 # MOD  memory collaborator + 8 /memory/* closures
├── voice/
│   └── assets.py          # MOD  _app_base/_cache_assets_dir/models_root -> paths
└── memory/
    ├── __init__.py        # NEW  exports MemoryService, MemoryOps
    ├── db.py              # NEW  connection, WAL, sqlite_vec.load, user_version migrations
    ├── schema.sql         # NEW  canonical v1 DDL (tables + vec0)
    ├── embedder.py        # NEW  Embedder protocol, FastEmbedder, HashingEmbedder
    ├── episodes.py        # NEW  30-min gap boundaries + summary generation
    ├── extractor.py       # NEW  MemoryOps schema + transactional apply
    ├── retriever.py       # NEW  kNN + recency + dedupe -> bounded context block
    └── service.py         # NEW  MemoryService: record_*, context_block, scheduler
core/tests/
├── test_paths.py          # NEW  data-home invariants (settings/models/db share one root)
├── memory/
│   ├── __init__.py        # NEW  required for strict mypy on a test subpackage
│   ├── test_db.py         # NEW
│   ├── test_extractor.py  # NEW
│   ├── test_retriever.py  # NEW
│   ├── test_service.py    # NEW  scheduling + cancel + episode boundaries
│   └── test_api.py        # NEW  /memory/* over ASGITransport
└── test_agent_stream.py   # MOD  add memory/modality cases (existing cases unchanged)
src/pages/settings/
├── memoryApi.ts           # NEW  sidecar client (mirrors voiceApi.ts)
├── tabs/memory.ts         # NEW  search / view / edit / forget / reset
├── shell.ts               # MOD  import (:16) + branch before the fallback (:73)
└── settings.ui.test.ts    # MOD  rewrite :306-315
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (sqlite-vec kNN): the predicate is `WHERE embedding MATCH ? AND k = ?`. `embedding = ?`
#   is not a kNN query and returns no rows. The 2026-10-23 draft had `=` — do not copy it.
# GOTCHA (sqlite-vec binding): vectors are BLOBs. Bind `sqlite_vec.serialize_float32(vec)`;
#   a numpy array binds as an error, a JSON string only works for literals in docs.
# GOTCHA (sqlite-vec loading): `sqlite_vec.load(conn)` after `conn.enable_load_extension(True)`.
#   On a locked-down Python build that raises, fall back to
#   `conn.load_extension(sqlite_vec.loadable_path())`; if both fail, memory degrades to
#   `available: false` — chat must still work.
# GOTCHA (vec0): rowids are integers and must equal `semantic_facts.id`. Update = DELETE then
#   INSERT inside the same transaction (no partial row updates). Dimension is compiled into the
#   table: 384. Changing the model means dropping and re-embedding (that path is required anyway).
# GOTCHA (sqlite3 threading): the event loop thread writes, an `asyncio.to_thread` retrieval
#   reads. Use `check_same_thread=False` with one `threading.RLock` around every statement batch,
#   or the retrieval call will raise `ProgrammingError`.
# GOTCHA (WAL): `PRAGMA journal_mode=WAL` returns a row and must run before the schema script,
#   outside a transaction. `executescript` commits implicitly — do not rely on it for atomicity.
# GOTCHA (fastembed + this venv): fastembed requires the `onnxruntime` distribution, which
#   `[tool.uv] exclude-dependencies` already removes globally — the GPU build provides the
#   `onnxruntime` import path (this is exactly how kokoro-onnx already works). Do not add
#   `onnxruntime` to `dependencies`, and do not touch the exclusion. Force
#   `providers=["CPUExecutionProvider"]`: the default `Device.AUTO` resolves CUDA here.
# GOTCHA (fastembed cache): default cache is `<tempdir>/fastembed_cache`, which is wiped by
#   Windows cleanup. Pass `cache_dir=<data_dir>/models/fastembed`. First run downloads (~130 MB);
#   afterwards pass `local_files_only=True` when the directory is non-empty so an offline start
#   never blocks on a network timeout.
# GOTCHA (extraction model): the utility modality is a network call to opencode-go. Per GR-009
#   the utility slot is `mimo-v2.6-flash`, and per R-002 extraction must target `utility` — never
#   fall back to the chat slot when utility resolution fails; skip and cool down instead.
# GOTCHA (no exit hook): the shell kills the sidecar (`sidecar.rs:436-448`), so lifespan shutdown
#   may never run. Every write must commit on its own; episode closing is gap-based, not hook-based.
# GOTCHA (CORS): `allow_methods=["GET","POST","OPTIONS"]` (app.py:469) — `DELETE`/`PATCH` would be
#   refused by the browser before the request leaves. All mutations are POST.
# GOTCHA (settings): `Settings` is re-read per turn and never cached (agent.py:190). `extra="ignore"`
#   means a `memory` key in settings.json is silently dropped until the field is added to the model.
# PATTERN: every extractor prompt includes few-shot ops JSON; ops referencing a fact id not in the
#   DB or a message id not written this turn are rejected on apply, and the transaction rolls back.
# PATTERN: "degrade as data" — `available: false, detail: "…"` (app.py:533-541), never a 5xx for a
#   feature that is merely off or cold.
```

## Task Tree
> Flat by design: **eight nodes = eight delegations**. Each node is a leaf with its own lettered acceptance; there are no sub-nodes to re-plan at execution time.

## 1. Data home, schema and connection  [x]  owner: builder
- accept:
  - a) `allice_core/paths.py` exposes `app_base()`, `data_dir()`, `db_path()`; `config.settings_path()` and `voice/assets.py::_app_base()/_cache_assets_dir()/models_root()` all resolve through it, so the tree contains exactly one `"Allice"` path computation in Python.
  - b) `settings_path().parent == data_dir()`, `models_root() == data_dir() / "models"`, `db_path() == data_dir() / "allice.db"`; setting `ALLICE_DATA_DIR` moves all three together (new `core/tests/test_paths.py`, monkeypatched `APPDATA`/`XDG_CONFIG_HOME`).
  - c) A fresh DB creates `episodes`, `messages`, `semantic_facts`, `procedural_skills` and the virtual `fact_vecs`, and reports `PRAGMA user_version == 1`; reopening it is a no-op (no duplicate DDL, no version bump).
  - d) `PRAGMA journal_mode` answers `wal`; a second connection can read while the first writes.
  - e) `db.py` degrades instead of raising when sqlite-vec cannot load: `MemoryUnavailable` is raised to the service, which reports `available: false`.
- how: CREATE `core/allice_core/paths.py` (`DATA_DIR_ENV = "ALLICE_DATA_DIR"`, `app_base()` = `%APPDATA%` fallback `~/AppData/Roaming`, `data_dir()` = override or `app_base()/"Allice"`, `db_path()`), CREATE `core/allice_core/memory/{__init__.py,db.py,schema.sql}`, MODIFY `core/allice_core/config.py:220-227` (`settings_path` → `paths.data_dir() / SETTINGS_FILE_NAME`) and `core/allice_core/voice/assets.py:132-152` (`_app_base` → `paths.app_base()`, `_cache_assets_dir` → `paths.data_dir()/"assets"`, `models_root` keeps `ALLICE_MODELS_DIR` as the higher-priority override on top of `paths.data_dir()/"models"`). In `db.py` mirror the module style of `config.py` (module logger, `__all__`, no globals mutated at import). CREATE `core/tests/test_paths.py`.

## 2. Turn recording at the seam (chat + voice + cancel + error)  [x]  owner: builder
- accept:
  - a) A chat turn writes a `user` row before the model call and an `assistant` row when the turn ends, both linked to the episode open at that moment, `modality='chat'`, and the assistant text has no mood tag (`parse_mood(text).text`).
  - b) A voice turn writes `modality='voice'` — proven by a recording `TurnRunner` fake that captures the keyword `VoiceSpeechPipeline` passes at `speech.py:397`.
  - c) A cancelled turn (barge-in) still writes its assistant row with `status='cancelled'` and `text` equal to the deltas that were actually published; an upstream failure writes `status='error'` and returns normally (only cancellation propagates, as today).
  - d) `modality` is a keyword-only parameter defaulting to `"chat"`; every implementer of `TurnRunner` compiles under strict mypy.
  - e) The published event sequence is byte-identical to today's for: happy path, missing key (`backend.status`, `reply.error`, `reply.done` — no `reply.start`), upstream failure, and cancel (cancelled turn publishes nothing after its last delta).
  - f) A gap since `MAX(messages.ts)` of ≥1800 s closes the previous episode (`ended_at` set) and opens a new one; under 1800 s it reuses the open episode.
- how: MODIFY `core/allice_core/agent.py:113-166` — add `memory: TurnMemory | None = None` to `__init__`; change the signature to `run_turn(self, turn_id, message, history=(), *, modality: Literal["chat","voice"] = "chat")`; wrap the existing body in `try/except asyncio.CancelledError/except Exception/finally` as sketched in the Blueprint (the two prepare-time `except` branches at `:126-132` and the stream `except` at `:150-153` keep their existing `_fail` details — `test_agent_stream.py:170-186` and `:219` pin them). MODIFY `core/allice_core/voice/speech.py:95-102` (protocol gains `*, modality: Literal["chat","voice"] = "chat"`) and `:397` (`modality="voice"`). Fix the five fake runners the protocol now rejects: `core/tests/voice/test_barge_in.py:80`, `test_latency.py:523` and `:540`, `test_speak.py:74`, `test_voice_runtime.py:494`. CREATE `core/allice_core/memory/episodes.py` (`EPISODE_GAP_SECONDS = 1800`, `ensure_episode(conn, now)`, `summary_candidates(...)`).

## 3. Embedder and the vector index  [x]  owner: builder
- accept:
  - a) `FastEmbedder.embed(["hola"])` returns a `float32` array of shape `(1, 384)`, L2-normalized, using `providers=["CPUExecutionProvider"]` and `cache_dir=data_dir()/"models"/"fastembed"`.
  - b) `HashingEmbedder` is deterministic, 384-d, needs no model file, and is the default in tests — the default gate performs no download.
  - c) Adding a fact inserts the fact row and its `fact_vecs` row in one transaction; a kNN query for a near-identical text returns that fact first.
  - d) Soft-deleting a fact removes its `fact_vecs` row and excludes it from kNN; the fact row stays with `deleted=1`.
  - e) `rebuild_index()` after `DROP TABLE fact_vecs` recreates the table and re-embeds every `deleted=0` fact; a kNN query returns the same top result afterwards.
  - f) `EMBEDDING_DIM` is referenced by both `schema.sql`'s declared width and `embedder.py`; a mismatched vector is rejected before the INSERT with a clear error.
- how: CREATE `core/allice_core/memory/embedder.py` and put fact/vector writes in `core/allice_core/memory/db.py` (`add_fact`, `update_fact`, `forget_fact`, `search_facts`, `rebuild_index`). Use `sqlite_vec.serialize_float32` for every binding and `INSERT INTO fact_vecs(rowid, embedding) VALUES (?, ?)`. ADD to `core/pyproject.toml:7-28`: `sqlite-vec` and `fastembed` (no other change; leave `[tool.uv] exclude-dependencies` at `:50-51` untouched) — run `uv lock`/`uv sync`, then pin both to the versions `uv lock` resolved in the same commit. Add `fastembed` (and `sqlite_vec` if it ships no stubs) to the mypy override list at `pyproject.toml:75-90`. Register the marker at `pyproject.toml:100-102` (`"embedding: needs the downloaded fastembed ONNX model (deselected by default)"`) and change `addopts` at `:99` to `-ra -m "not gpu and not embedding" --strict-markers` — without this, `--strict-markers` fails collection on the L3 command.

## 4. Extraction and application (bounded, non-blocking)  [x]  owner: builder
- accept:
  - a) A canned `MemoryOps` (add / update / delete) is applied exactly once; `update`/`delete` with an unknown `fact_id` are rejected and nothing is written (transaction rolled back).
  - b) `source_msg_ids` on every written fact is a subset of the message ids written for that turn; a hallucinated id is rejected.
  - c) The extractor agent is built from the `utility` slot only; a resolver failure for `utility` logs once, sets a 60 s cooldown and never falls back to `chat`.
  - d) Extraction is scheduled only after `reply.done`; a test with an extractor that sleeps 5 s still sees `POST /chat` return and `reply.done` publish immediately.
  - e) At most 4 turns are pending extraction; a fifth is dropped and counted (`/memory/status.droppedExtractions`); the scheduler is single-flight and every failure is swallowed with one log line.
  - f) `memory.enabled=false` ⇒ no rows are written at all (no user row, no episode) and no extraction is scheduled.
- how: CREATE `core/allice_core/memory/extractor.py` (`FactOp`, `MemoryOps`, `ExtractTurn`, `apply_ops`) and `core/allice_core/memory/service.py` (`MemoryService.schedule_extraction`, `_sem = asyncio.Semaphore(1)`, `_pending`/`_dropped`, `EXTRACT_TIMEOUT_SECONDS = 20`, `EXTRACT_COOLDOWN_SECONDS = 60`, one retry after 2 s). The service must export the same `TurnMemory` protocol surface `agent.py` imports (no import from `agent` into `memory`, to keep the import graph acyclic). Cancel the scheduler's tasks in `create_app`'s lifespan shutdown (`app.py:448-455`) alongside `turns`.

## 5. Retrieval and instruction injection  [x]  owner: builder
- accept:
  - a) `context_block(query)` returns at most 8 facts, each ≤160 chars, total ≤600 chars, prefixed `"\n\nKnown facts about the user (use only if relevant; never mention this list):\n- "`; empty input returns `""`.
  - b) Recency weighting and cosine dedupe (>0.92 collapse) are pure functions tested table-driven, with no DB and no model.
  - c) When memory is disabled, the DB is empty, the embedder is cold, or retrieval raises/times out (>300 ms), `await agent._instructions(msg) == SYSTEM_PROMPT` byte-for-byte.
  - d) With a fake memory returning a sentinel fact, `await agent._instructions(msg)` contains it — and that string is what is passed to `Agent(...)` at `agent.py:139`.
  - e) The embedder is warmed by a background task in `create_app`'s lifespan (only when `memory.enabled`), and a warmup failure logs without failing startup.
- how: CREATE `core/allice_core/memory/retriever.py`; MODIFY `core/allice_core/agent.py:139` to `instructions=await self._instructions(message)` and add `_instructions()` + `RETRIEVAL_TIMEOUT_SECONDS = 0.3` + `MEMORY_CONTEXT_MAX_CHARS = 600`; MODIFY `core/allice_core/app.py:439-456` (lifespan) to start the warmup task after `voice_runtime.start()` and to cancel it in the `finally`. `_instructions` uses `asyncio.wait_for(asyncio.to_thread(self._memory.context_block, message), ...)` and catches `Exception` — never `BaseException`, so cancellation still propagates.

## 6. HTTP surface and the Memory tab  [x]  owner: builder
- accept:
  - a) Eight routes exist as closures inside `create_app` — `GET /memory/status`, `GET /memory/search`, `GET /memory/facts`, `GET /memory/episodes`, `POST /memory/facts/{fact_id}`, `POST /memory/facts/{fact_id}/forget`, `POST /memory/reset`, `POST /memory/rebuild` — and `test_the_ipc_routes_are_registered` (`test_app_ipc.py:119`) still passes unchanged.
  - b) CORS is untouched: `test_cors_answers_the_app_origins_only` (`test_app_ipc.py:227-255`) passes with `allow_methods` still `["GET","POST","OPTIONS"]`; no route needs `DELETE` or `PATCH`.
  - c) With memory off or the DB unopenable, every route — reset included — answers 200 with `available: false` and a `detail`; when memory is enabled, `/memory/reset` without `{"confirm":"FORGET"}` answers 409 and erases nothing.
  - d) Search → edit → forget → reset roundtrip through `ASGITransport`; reset empties `messages`, `episodes`, `semantic_facts`, `fact_vecs` and leaves `user_version` at 1.
  - e) `src/pages/settings/tabs/memory.ts` renders the enable switch, a search box, facts/episodes with dates, inline edit, per-fact Forget, and "Forget everything" gated by a typed `FORGET`; the switch persists through `session.persist` (never the sidecar) and the panel shows the `available:false` detail as data. The default is on: a fresh `Settings()` reports `memory.enabled is True`, and a settings document with no `memory` key normalises to `memory.enabled === true` (`src/shared/settings.ts:211` after GR-011), so the switch renders enabled on first run.
  - f) `shell.ts` imports and dispatches the new tab before the `renderPlaceholderTab` fallback; `settings.ui.test.ts:306-315` is rewritten (Memory asserts its own panel; the placeholder assertion moves to the Skills tab, index 4).
  - g) `memoryApi.ts` never throws: `{ok:false,detail}` / `available:false` on a missing port, HTTP error, or malformed payload; port and fetch are injectable for vitest; no Tauri HTTP capability is added.
- how: MODIFY `core/allice_core/app.py` — add `memory: MemoryService | None = None` to `create_app` at `:402-409` (build the default from `settings_provider` only when `settings.memory.enabled`, mirroring the `voice_runtime` construction at `:425-430`), add the eight closures after `/voice/cancel` (`:627-636`) and before `return app` (`:638`). MODIFY `core/allice_core/config.py:206-217` — add `class MemorySettings(BaseModel)` with `enabled: bool = True` (GR-011) and `memory: MemorySettings = MemorySettings()`. CREATE `src/pages/settings/memoryApi.ts` + `src/pages/settings/tabs/memory.ts`, MIRROR `voiceApi.ts` (`SIDECAR_PORT_COMMAND`, `VoiceApiDeps`-style injection, `getJson` shape) and `tabs/voice.ts` (immediate-persist controls, `panel__header`/`hint`/`button` classes). MODIFY `src/pages/settings/shell.ts:13-16` (import) and `:69-73` (branch before the fallback). MODIFY `src/pages/settings/settings.ui.test.ts:306-315`. Do not delete `tabs/placeholder.ts` — Skills and Permissions still use it.

## 7. Verification and the persistence exit check  [x]  owner: tester
- accept:
  - a) `uv run ruff check .` → clean; `uv run mypy .` → clean (strict, including the new `tests/memory/` package which has an `__init__.py`).
  - b) `uv run pytest -q` → 0 failed; every one of the 398 tests that passed before still passes (the total grows by the new memory tests); the deselected count grows from 5 to 5 + N, where N is the number of new `embedding`-marked tests.
  - c) `pnpm biome check .`, `pnpm typecheck`, `pnpm test`, `pnpm build` → clean; the vitest baseline of 345 tests / 22 files grows only by the new memory tests and the rewritten shell test.
  - d) `cd src-tauri && cargo test` → 60 passed, and `git status --porcelain src-tauri/` is empty (no Rust edit was needed).
  - e) Persistence exit check on the shipped default: with a `settings.json` that carries no `memory` key, memory must run enabled (`memory.enabled` true, GR-011 — no enable step), and with `mimo-v2.6-flash` in both chat and utility, tell Allice a fact in one turn (e.g. "me llamo Luis y trabajo en Allice"), kill the app without a clean shutdown, relaunch, ask "¿cómo me llamo?" → the reply states the fact; record the transcript, the `messages` rows (both `modality` values exercised), the `semantic_facts` row and a kNN hit in the report.
  - f) Rebuild proof on the live DB: `DROP TABLE fact_vecs`, call `POST /memory/rebuild`, re-ask → the fact is retrieved again; record the before/after row counts.
- how: Manual/live protocol plus the gates above. Use `%APPDATA%\Allice\allice.db` and read it back with `sqlite3`/`uv run python -c` — never copy it into the repo. Do not mark `[x]` on a criterion whose evidence is a stub; label each witness `witnessed` / `driven programmatically` / `not run` as SP-3's node 6.2 does.

## 8. Legacy `memory.enabled` default migration at boot (Rust)  [x]  owner: builder
- accept:
  - a) A document whose `memory` value is exactly `{"enabled": false}` — the shipped SP-1 default, still present on the reference machine's `%APPDATA%\Allice\settings.json` on 2026-10-27 — is rewritten to `{"enabled": true}` and persisted once, inside `setup`, **before** `sidecar::Sidecar::start` (`main.rs:81`) spawns the Python side.
  - b) A document already carrying `{"enabled": true}` is left byte-identical and the migration reports "unchanged": no write, no reformat.
  - c) A `memory` section carrying **any** other key or value — `{"enabled": false, "retentionDays": 30}`, `{"enabled": 0}`, `{"enabled": "false"}`, `{}`, `false`, `null` — is left untouched; the whole-value match is what makes "never chosen" defensible (SP-9's `migrateModelDefaults` rule, applied to one key).
  - d) A document with **no** `memory` key gains none: Python's `MemorySettings.enabled = True` (`config.py:217`) and `src/shared/settings.ts:217-219` already answer `true`, so writing the key would be churn, not migration.
  - e) A second boot performs no write and the document's bytes are unchanged (hash equal) — idempotent by construction, because `{"enabled": true}` cannot match again and there is no marker key.
  - f) An unreadable or non-JSON document is left byte-identical: one log line, no write, no `.corrupt` copy, and no error propagated out of `setup`, so the app boots with memory on its defaults (`load_settings()` falls back to `Settings()` on any read, parse or validation failure — `config.py:247-271`). Recovery stays the existing `settings_quarantine` path, which `loadSettings()` runs the next time the settings window opens and which still reports "preserved as …"; quarantining from `setup` would pre-empt that message and leave a silent copy.
  - g) `src-tauri/src/settings.rs`'s `#[cfg(test)] mod tests` covers (a)–(f) against temp files built from `settings_file_in()`/`data_dir_in()` and cleaned up (`std::env::temp_dir()` + process id + a per-test name, the pattern at `sidecar.rs:962-987`; no `tempfile` dev-dependency — GR-010), plus a source-order test asserting `migrate_legacy_memory_default` appears before `sidecar::Sidecar::start` in `include_str!("main.rs")` (the idiom at `sidecar.rs:1023-1030`).
  - h) `cd src-tauri && cargo test` stays green: 60 passed + N (N = node 8's new tests), no existing test edited. Nothing outside the `memory` key moves — the avatar projection, the quarantine name, `SETTINGS_FILE_NAME`, the document's key order and every unknown key survive the write, and no JSON value changes; the only global effect is the `serde_json` `preserve_order` feature named in `how:`, which is what keeps that order. This supersedes node 7(d)'s "60 passed + empty `git status --porcelain src-tauri/` (no Rust edit was needed)": expect 60 + N and a `src-tauri/` diff limited to `settings.rs`, `main.rs`, `Cargo.toml`, `Cargo.lock`. Node 7(d) is deliberately **not** edited — its correction needs the user's approval (R-005).
- how: MODIFY `src-tauri/src/settings.rs` — CREATE below `settings_quarantine` (`:109-124`): `pub fn migrate_legacy_memory_default(app: &AppHandle) -> Result<bool, String>` (thin wrapper: `settings_file(app)?`, then the path form), `pub fn migrate_legacy_memory_default_in(path: &Path) -> Result<bool, String>` (no Tauri types, so it is testable against a temp file), and a private `fn is_legacy_memory_default(section: &serde_json::Value) -> bool` = `section.as_object().is_some_and(|object| object.len() == 1 && object.get("enabled") == Some(&serde_json::Value::Bool(false)))` — `len() == 1` *is* the whole-value match. Read exactly like `avatar_config_from_json` (`:238-243`): absent file ⇒ `Ok(false)`; `std::fs::read` + `String::from_utf8` + `trim_start_matches('\u{feff}')` + `serde_json::from_str::<Value>`, any failure ⇒ one `eprintln!` naming the path and `Ok(false)` — never an `Err` for "not JSON" (that is the quarantine path's job); `Err` is reserved for a real I/O failure, which `setup` only logs. Flip via `document.get_mut("memory").and_then(Value::as_object_mut)` + `insert("enabled".to_owned(), Value::Bool(true))`; serialize with `serde_json::to_vec_pretty` — the store plugin's own default serializer (`tauri-plugin-store-2.5.0/src/lib.rs:332-336`), so a plugin-written file differs only by the flipped value; write to a sibling temp name (`with_file_name(format!("{name}.migrate.tmp"))`, mirroring `corrupt_file_in:44-50`), then `std::fs::rename` over the original (`MoveFileExW` with replace on Windows) and `remove_file` the temp on failure, so a crash cannot leave a truncated `settings.json`; return `Ok(true)`. PRESERVE `data_dir_in`, `settings_file_in`, `corrupt_file_in`, `settings_snapshot`, `settings_quarantine`, `AvatarConfig`, `avatar_config_from`, `avatar_config_from_json`, every `AVATAR_*` constant and the whole existing test module. MODIFY `src-tauri/Cargo.toml:16` — `serde_json = { version = "1", features = ["preserve_order"] }`: with the feature off, `serde_json::Value`'s object is a `BTreeMap` and re-serializing would alphabetise the sections (`avatar, memory, models, …`), breaking (h); the feature swaps it for `indexmap::IndexMap` (2.14.2 is already in `Cargo.lock` as a Tauri dependency, so the lock gains a dependency edge only — no new version, nothing to fetch), and feature unification also reaches `tauri-plugin-store`, which then preserves the frontend's insertion order instead of sorting — ordering only, no value changes, proved by `cargo test`. MODIFY `src-tauri/src/main.rs:72-83` — in `setup`, after the `triggers::install` block and immediately before `app.manage(sidecar::Sidecar::start(…))` at `:81`, insert the call with a comment citing R-005 and the ordering constraint: `if let Err(error) = settings::migrate_legacy_memory_default(app.handle()) { eprintln!("allice: the legacy memory default could not be migrated: {error}"); }` — never `?`. PRESERVE `tray::init`, the hotkey block, the `Sidecar::start` line and every other statement. MIRROR the reasoning of SP-9 node 2 / `migrateModelDefaults` (`src/shared/settings.ts:48-73`): whole-value match, one-shot by construction, idempotent, no marker key, a customised document left alone.

## Implementation Blueprint

### Data Models
```sql
-- core/allice_core/memory/schema.sql — v1 (db.py sets PRAGMA user_version = 1 after applying it)
CREATE TABLE IF NOT EXISTS episodes (
  id         INTEGER PRIMARY KEY,
  started_at REAL NOT NULL,
  ended_at   REAL,
  summary    TEXT
);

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

-- Schema-only here: SP-7 owns every write. Do not populate.
CREATE TABLE IF NOT EXISTS procedural_skills (
  id           INTEGER PRIMARY KEY,
  name         TEXT NOT NULL UNIQUE,
  path         TEXT NOT NULL,
  trust        TEXT NOT NULL DEFAULT 'draft',
  last_run_at  REAL,
  success_count INTEGER NOT NULL DEFAULT 0,
  fail_count    INTEGER NOT NULL DEFAULT 0
);

-- rowid == semantic_facts.id. Dimension is part of the table definition.
CREATE VIRTUAL TABLE IF NOT EXISTS fact_vecs
  USING vec0(embedding float[384] distance_metric=cosine);
```

```python
# core/allice_core/agent.py — the collaborator contract (no import of the memory package)
class TurnMemory(Protocol):
    def record_user(self, turn_id: str, text: str, *, modality: str) -> int: ...
    def record_assistant(
        self, turn_id: str, text: str, *, modality: str, status: str, mood: str | None
    ) -> None: ...
    def context_block(self, query: str) -> str: ...
```

### Pseudocode (with CRITICAL details)
```python
# 1) paths.py — the only %APPDATA% computation left in Python
DATA_DIR_ENV = "ALLICE_DATA_DIR"

def app_base() -> Path:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        return Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")

def data_dir() -> Path:
    override = os.environ.get(DATA_DIR_ENV)
    return Path(override).expanduser() if override else app_base() / "Allice"

def db_path() -> Path:
    return data_dir() / "allice.db"

# config.settings_path()      -> data_dir() / SETTINGS_FILE_NAME
# assets._app_base()          -> paths.app_base()
# assets._cache_assets_dir()  -> paths.data_dir() / "assets"
# assets.models_root()        -> ALLICE_MODELS_DIR or paths.data_dir() / "models"
```

```python
# 2) db.py — open once, migrate by version, never write on an unknown future version
def open_db(path: Path | None = None) -> sqlite3.Connection:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")        # returns a row; must be outside a transaction
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=3000")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise MemoryUnavailable(f"database version {version} is newer than {SCHEMA_VERSION}")
    if version < 1:
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)                  # fallback: conn.load_extension(sqlite_vec.loadable_path())
        except sqlite3.OperationalError as exc:
            raise MemoryUnavailable(f"sqlite-vec could not load: {exc}") from exc
        finally:
            conn.enable_load_extension(False)
        conn.executescript(SCHEMA_SQL)             # commits implicitly — run it once, then bump
        conn.execute("PRAGMA user_version = 1")
    return conn
```

```python
# 3) agent.py — persistence covers cancel and error; event order unchanged
async def run_turn(self, turn_id, message, history=(), *, modality="chat"):
    memory = self._memory
    if memory is not None:
        memory.record_user(turn_id, message, modality=modality)   # CRITICAL: before the model call
    status, detail, mood, emitted = "error", None, None, []

    try:
        routed = self._model_provider("chat")        # NoKeyError -> plain detail (test pins it)
        await self._bus.publish(REPLY_START, ReplyStart(turnId=turn_id, model=routed.info.id))
        ...
        agent = Agent(routed.model, instructions=await self._instructions(message))
        async with agent.run_stream(message, message_history=to_model_messages(history)) as result:
            async for delta in result.stream_text(delta=True, debounce_by=None):
                visible = stream.feed(delta)
                if visible:
                    emitted.append(visible)
                    await self._publish_delta(turn_id, visible)
            text = await result.get_output()
        ...
        mood = parse_mood(text)
        await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
        await self._bus.publish(REPLY_MOOD, ReplyMood(...))
        status = "ok"
    except asyncio.CancelledError:                   # barge-in: NOT caught by `except Exception`
        status = "cancelled"
        raise
    except Exception as exc:
        detail = _describe_failure(exc)
        await self._fail(turn_id, detail)            # publishes status/error/done exactly as today
        return
    finally:
        # CRITICAL: sync, cannot raise, cannot be cancelled. `text` for a cancelled turn is what
        # the user actually saw — never the untagged buffer (the mood tag never reached the UI).
        if memory is not None:
            body = text if status == "ok" else "".join(emitted)
            memory.record_assistant(
                turn_id, parse_mood(body).text if status == "ok" else body,
                modality=modality, status=status, mood=mood.mood if mood else None,
            )
```

```python
# 5) retriever.py — sqlite-vec kNN (MATCH, not `=`), bounded output
def context_block(self, query: str, k: int = 12) -> str:
    if not query.strip() or not self.enabled or not self.embedder.ready:
        return ""
    vec = self.embedder.embed([query])[0]
    rows = self.conn.execute(
        "SELECT f.id, f.text, f.last_used_at, v.distance "
        "FROM fact_vecs v JOIN semantic_facts f ON f.id = v.rowid "
        "WHERE v.embedding MATCH ? AND k = ? AND f.deleted = 0 "
        "ORDER BY v.distance",
        (sqlite_vec.serialize_float32(vec), k),
    ).fetchall()
    facts = dedupe(recency_rank(rows))[:8]
    if not facts:
        return ""
    lines = [f"- {f.text[:160]}" for f in facts]
    block = "\n\nKnown facts about the user (use only if relevant; never mention this list):\n" + "\n".join(lines)
    return block[:MEMORY_CONTEXT_MAX_CHARS]
```

```python
# 4) service.py — single-flight, bounded, never in the reply's path
def schedule_extraction(self, turn: TurnSnapshot) -> None:
    if not self.enabled or self._cooling_down():
        return
    if len(self._pending) >= MAX_PENDING_EXTRACTIONS:      # 4
        self.dropped += 1
        return
    task = asyncio.create_task(self._extract(turn), name=f"memory-extract-{turn.turn_id}")
    self._pending.add(task)
    task.add_done_callback(self._pending.discard)

async def _extract(self, turn: TurnSnapshot) -> None:
    async with self._sem:                                   # asyncio.Semaphore(1)
        try:
            ops = await asyncio.wait_for(self.extractor.run(turn), EXTRACT_TIMEOUT_SECONDS)
            self.store.apply_ops(ops, turn)                 # one transaction, provenance enforced
        except Exception:                                   # never re-raise into the turn
            self._failures += 1
            logger.warning("memory extraction failed for %s", turn.turn_id, exc_info=True)
```

```python
# 6) routes — closures, all POST for mutations, "degrade as data"
@app.get("/memory/status")
async def memory_status() -> MemoryStatusResponse:
    return _memory_status(memory)      # available=False + detail when memory is None/unopenable

@app.post("/memory/reset")
async def memory_reset(request: MemoryResetRequest) -> MemoryResetResponse:
    if memory is None:
        return MemoryResetResponse(available=False, detail="memory is disabled", deleted=0)
    if request.confirm != "FORGET":
        raise HTTPException(status_code=409, detail='send {"confirm": "FORGET"} to erase all memory')
    return MemoryResetResponse(available=True, deleted=memory.reset(), detail=None)
```

```ts
// src/pages/settings/memoryApi.ts — same failure shape as voiceApi.ts
export interface MemoryApiDeps {
  readonly discoverPort?: () => Promise<number | null>;
  readonly fetch?: VoiceFetchLike;          // reuse the minimal Response subset
}
export async function loadMemoryStatus(deps: MemoryApiDeps = {}): Promise<MemoryStatus> { /* never throws */ }
export async function searchMemory(query: string, deps: MemoryApiDeps = {}): Promise<MemorySearch> { /* ... */ }
export async function editFact(id: number, text: string, deps: MemoryApiDeps = {}): Promise<MemoryActionResult> { /* ... */ }
export async function forgetFact(id: number, deps: MemoryApiDeps = {}): Promise<MemoryActionResult> { /* ... */ }
export async function resetMemory(deps: MemoryApiDeps = {}): Promise<MemoryActionResult> { /* posts {confirm:"FORGET"} */ }
```

## Validation Loop
All commands run from the directory named; baselines are the pre-change values measured on this tree.

```bash
# L1 — syntax, style, types
cd core && uv run ruff check .            # baseline: clean
cd core && uv run mypy .                  # baseline: clean, strict
pnpm biome check .                        # baseline: clean
pnpm typecheck                            # baseline: clean

# L2 — unit / integration (no model download, no network)
cd core && uv run pytest -q               # baseline: 398 passed, 5 deselected, 0 failed
pnpm test                                 # baseline: 345 tests / 22 files, 0 failed
pnpm build                                # typecheck + vite build
cd src-tauri && cargo test                # baseline: 60 passed; must stay 60 and the diff empty

# L3 — opt-in, needs the downloaded embedding model (never part of the default gate)
cd core && uv run pytest -q -m embedding  # real FastEmbedder: shape, normalization, kNN ordering

# L3 (manual) — persistence exit check (node 7)
#   memory on by default (GR-011) → tell a fact → hard-kill → relaunch → ask → fact is recalled
```

**What runs without the embedding model present.** Everything in L1 and L2. Every memory test injects
`HashingEmbedder`; the only test that touches fastembed is marked `embedding` and deselected by the
default `addopts`. The sidecar itself must also work model-less: `FastEmbedder.ready` stays `False`,
retrieval returns `""`, chat is unaffected (that is criterion 6's real content).

**Gate → criterion map**

| Criterion | Proved by |
|---|---|
| 1. every turn persisted (both modalities) | `tests/memory/test_service.py` + `test_db.py`; live turn in node 7(e) |
| 2. top-k retrieval injected | `tests/memory/test_retriever.py` + `agent._instructions` tests; node 7(e) across a restart |
| 3. one WAL DB, documented schema, rebuildable index | `tests/test_paths.py`, `test_db.py` (WAL, `user_version`, rebuild); node 7(f) on the live DB |
| 4. Memory tab (search/view/edit/delete/reset) | `src/pages/settings/settings.ui.test.ts` + `tests/memory/test_api.py` |
| 5. local CPU embeddings, no network | `conftest.py` request gate + `-m embedding` shape test + `providers=["CPUExecutionProvider"]` assertion |
| 6. the three Python gates | L1/L2 `cd core` commands above |

## Anti-Patterns
- ❌ No cloud embedding APIs (approved decision 6: local CPU embeddings only).
- ❌ Don't store embeddings as separate files/pickle — SQLite BLOB + vec table only.
- ❌ Don't run extraction inline in the reply stream — it is a post-turn background task.
- ❌ Don't let extraction silently use the chat model — always the utility modality, and honor memory.enabled.
- ❌ Don't create a new DB elsewhere (project dir) — `%APPDATA%\Allice` is approved.
- ❌ Don't add a fourth `%APPDATA%\Allice` computation — `paths.py` is the only one.
- ❌ Don't use `DELETE`/`PATCH` or widen the CORS method list; mutations are POST.
- ❌ Don't emit memory SSE events (adding a name to `CHAT_EVENT_NAMES` is a frontend-contract change this sub-plan does not need).
- ❌ Don't hook episode closing or summarising to process exit — the shell kills the sidecar.
- ❌ Don't add `onnxruntime` to `dependencies` or change `exclude-dependencies`; the GPU build is the only distribution that may land.
- ❌ Don't let a slow/cold embedder delay a reply — retrieval is timeout-bounded and may return nothing.
- ❌ Don't delete `tabs/placeholder.ts`; two tabs still use it.
- ❌ Don't bump unrelated dependencies — GR-010 defers hygiene to SP-8; only `sqlite-vec` and `fastembed` are added.

## Assumptions
- `sqlite-vec` ships a Windows wheel for CPython 3.13 and its `sqlite_vec.load()` works here; the fallback (`loadable_path()` + `load_extension`) is the second attempt and `available:false` is the third (unverified until node 1 runs).
- `fastembed`'s `onnxruntime` requirement is satisfied by the already-installed `onnxruntime-gpu`, exactly as `kokoro-onnx`'s is today (evidence: `pyproject.toml:46-51` + the SP-3 `%TEMP%` probe in `planning.md`, 2026-10-26 09:10).
- The utility slot (`mimo-v2.6-flash` since GR-009) returns valid `MemoryOps` JSON often enough; PydanticAI's validation retry absorbs the rest, and a failure is skipped, never retried forever.
- `memory.enabled` **defaults to `true` in both mirrors** (GR-011), so criterion 1 holds on a fresh install with no enable step. Python: `MemorySettings.enabled = True` in `config.py`. TypeScript: `src/shared/settings.ts` moves both its `MemorySettings` default and its `:211` document default from `false` to `true` — that file is SP-1's, so this is a recorded set-level change (GR-011), not a scope expansion of this sub-plan. A persisted document that already carries an explicit `false` keeps it: normalisation honours explicit values, so the change governs what a fresh or repaired document gets, not what an existing user's choice means.

## Risks
- **Embedder choice (residual).** `BAAI/bge-small-en-v1.5` is English-centric; Spanish facts embed worse (criterion 5 names bge-small, so the model was not changed). Mitigation: `EMBEDDING_MODEL` is one constant, `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` is fastembed-supported and also 384-d, so the swap needs no schema change — only `POST /memory/rebuild`.
- **First-run download.** ~130 MB into `%APPDATA%\Allice\models\fastembed`; offline first start leaves memory unavailable (chat unaffected) until a network is available. `local_files_only=True` is used only once the cache is non-empty.
- **GPU/CPU contention.** If `providers` is omitted, fastembed picks CUDA and competes with Kokoro's session. The acceptance for node 3(a) pins CPU explicitly.
- **No exit hook.** A session that ends by quit is summarised on the next start, not at exit; the last episode's summary can lag by one session. Writes commit per statement, so a hard kill loses at most the in-flight turn.
- **Disk growth.** `messages` is unbounded by design in this sub-plan (full reset exists). At ~1 KB/turn this is ~2 MB per 2 000 turns — acceptable, recorded here so SP-8 can decide on retention.
- **Lock contention.** A single connection + RLock serialises writes; a long rebuild blocks the loop because it runs on the event-loop thread. Rebuild must run via `asyncio.to_thread` in the route.
- **A deliberate pre-migration `false` is indistinguishable from "never chosen".** A user who turned memory off *before* this migration shipped will find it on after the upgrade; the switch turns it off again and that explicit `false` then sticks, because the migration only ever matches the exact legacy value `{"enabled": false}` and finds nothing to do once the document says `true`. Accepted on the user's decision (R-005); the alternative — a marker key or a first-run timestamp — was rejected because it would put migration state in a document the user owns.

## Implementation Notes
- **Shape of the sidecar is fixed**: no `APIRouter`, no new required `Settings` argument (`test_app_ipc.py:120` passes the class), no envelope on success, `HTTPException` for hard failures, `available:false` for "off".
- **R-002 stands**: extraction targets `utility`; the utility default is `mimo-v2.6-flash` per GR-009, so live extraction calls in the exit check use that model and no catalog sync is required (GR-009 retired that precondition).
- **Privacy**: storage is opt-out, not opt-in — memory is on by default (GR-011). The tab subtitle must say what is stored locally and that the switch stops it; the exit check runs on the shipped default, with no enable step.
- **Criterion 5 wording is unchanged** — `BAAI/bge-small-en-v1.5` is shipped, so the parenthetical stays true. If the user prefers Spanish-first retrieval, that is a model swap plus a criterion wording change, and needs approval first.
- **`procedural_skills`** is created and never written; SP-7 owns it.
- **No SSE events**: the Memory tab refreshes on open and after each action. If live push is ever wanted, `src/shared/api.ts:98-108` must gain the names in the same change.
- **`ALLICE_DATA_DIR` is a test/tooling override.** The Rust shell still computes `%APPDATA%\Allice` itself (`settings.rs:26-75`); do not set the variable for the spawned sidecar or the two processes will read different settings documents.
- **Node 8's migration is Rust *because* it must run before the sidecar exists — do not "simplify" it into `loadSettings()`.** In `setup`, `main.rs:81` spawns the Python sidecar, and that happens before any WebView loads and therefore before any JS runs; `create_app` then decides once, at construction, whether to build the memory collaborator at all (`app.py:653-662`: `boot_settings.memory.enabled` false ⇒ `memory_service` stays `None`, `app.state.memory` is `None`, and no turn is recorded, extracted or retrieved for the life of that process). A TypeScript migration — the shape SP-9 used for the model trio — would land *after* the decision it is meant to change: the first launch after the upgrade would run memory-less for its whole lifetime, so the user's "it remembered nothing" would be answered by a restart rather than by the migration. Rust is the only layer that runs before the sidecar, so the flip lives there, reusing `settings_file`/`data_dir_in`/`corrupt_file_in` rather than computing a second path. The same rule applies to any future setting the sidecar reads at boot: if `create_app` acts on it during construction, the migration belongs in `setup`, ahead of `Sidecar::start`.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:18] Sub-plan created — by: planner — basis: options-report.md §2e + approved decision 6 · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:18] Ruling: extraction calls target the "utility" modality picker (not the chat model) so users can assign a cheap model for housekeeping — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-27 14:40] **SP-5 refreshed against the tree as it exists today; the six criteria, the Why and R-001/R-002 stand unchanged.** A 2026-10-27 survey found sixteen assumptions in the 2026-10-23 draft that no longer hold: (i) there is no `APIRouter` anywhere — every route is a closure inside `create_app` (`app.py:402`, routes `:478-636`, `return app` `:638`), so `memory/api.py` is replaced by eight closures and an injectable `memory` collaborator mirroring `voice`/`model_provider`; (ii) CORS admits only `GET, POST, OPTIONS` (`app.py:469`, pinned by `test_app_ipc.py:227-255`), so `DELETE /memory/facts/{id}` becomes `POST /memory/facts/{id}/forget` and edit becomes `POST /memory/facts/{id}`; (iii) `ChatRequest` is `{message, history}` (`app.py:125-129`) and `run_turn`/`TurnRunner` carry no modality, so `modality` is now an explicit keyword-only parameter; (iv) `ChatAgent.run_turn` catches `Exception` but not `CancelledError` (`agent.py:150`), so persistence moved into a `finally` with an explicit `except asyncio.CancelledError` — the draft's "write after `reply.done`" missed barge-in and every error; (v) the shell kills the sidecar (`sidecar.rs:436-448`), so the draft's "summarize on app exit" (`3.3`) had no hook and is re-scoped to a 30-minute gap boundary plus next-boot catch-up; (vi) Python's `Settings` has no `memory` field (`config.py:206-217`, `extra="ignore"`), so a `memory: MemorySettings` model had to be added before any setting could be read; (vii) `%APPDATA%\Allice` is computed three times (Rust `settings.rs:26-75`, `config.py:220-227`, `assets.py:132-152`) with no `ALLICE_DATA_DIR`, so a fourth copy was rejected in favour of `allice_core/paths.py`; (viii) `sqlite-vec` and `fastembed` are absent from `core/pyproject.toml`, and `onnxruntime-gpu` + `exclude-dependencies = ["onnxruntime"]` are already in place; (ix) the draft's kNN was `WHERE embedding = ? AND k = ?`, which sqlite-vec does not answer — the predicate is `MATCH`; (x) the Memory tab is a generic placeholder (`shell.ts:73`) with no `tabs/memory.ts`, and `settings.ui.test.ts:306-315` asserts the placeholder; (xi) `src/pages/settings/voiceApi.ts` is the real sidecar-client precedent (port + plain fetch, never throws); (xii) `exclude-dependencies` already covers fastembed's CPU `onnxruntime` requirement, so no guard change is needed; (xiii) `addopts` uses `--strict-markers`, so a new `embedding` marker must be registered; (xiv) `mimo-v2.6-flash` is now seeded and default (GR-009), so the testing model needs no catalog sync; (xv) `Settings` is re-read per turn (`agent.py:190`) and must not be cached; (xvi) `tabs/placeholder.ts` is still needed by Skills and Permissions and must not be deleted.
  **Decisions taken (evidence → named risk).** (1) **Embedder: `fastembed` + `BAAI/bge-small-en-v1.5`, forced `providers=["CPUExecutionProvider"]`, cache under `<data_dir>/models/fastembed`; `[tool.uv] exclude-dependencies = ["onnxruntime"]` is left exactly as is.** fastembed requires the plain `onnxruntime` distribution; that name is already excluded globally and `onnxruntime-gpu` supplies the `onnxruntime` import path — the identical mechanism that keeps `kokoro-onnx` working today (`pyproject.toml:46-51` + the `%TEMP%` probe recorded in `planning.md`, 2026-10-26 09:10, which showed the GPU build alone resolves with the guard and both land without it). Rejected: (b) driving `onnxruntime-gpu` directly needs hand-rolled download + mean pooling (more failure modes for no dependency saving), and (c) a non-ONNX library (e.g. model2vec) changes quality/dimension assumptions without evidence. Risk: Spanish retrieval is weaker than a multilingual encoder — mitigated by a one-constant, dimension-compatible swap to `paraphrase-multilingual-MiniLM-L12-v2` (fastembed-supported, 384-d) plus `POST /memory/rebuild`. Residual accepted: ~130 MB first-run download; offline first start leaves memory unavailable, chat unaffected. (2) **One data home: new `allice_core/paths.py` with `ALLICE_DATA_DIR`, with `config.settings_path()` and `voice/assets.py` (`_app_base`/`_cache_assets_dir`/`models_root`) refactored onto it.** No test currently pins those functions directly (grep: only locals named `settings_path` in tests), so `core/tests/test_paths.py` is added to pin `settings_path().parent == models_root().parent == db_path().parent` and that the env override moves all three. Risk: the env var can split Python from the Rust-written `settings.json` — documented as test/tooling-only. (3) **Modality is an explicit keyword-only `Literal["chat","voice"] = "chat"` on `ChatAgent.run_turn` and the `TurnRunner` protocol.** Call sites: `app.py:519` (default), `speech.py:397` (`modality="voice"`); five fake runners must gain the parameter (`tests/voice/test_barge_in.py:80`, `test_latency.py:523,540`, `test_speak.py:74`, `test_voice_runtime.py:494`). Rejected a contextvar: hidden state, untestable. Risk: mechanical mypy churn in five test files. (4) **Persistence placement: user row before model resolution; assistant row in `finally`; `status ∈ {ok, error, cancelled}`; a cancelled turn records the deltas actually published.** Event order and `turnId` are untouched (memory publishes nothing). Risk: one synchronous INSERT+commit (~0.2 ms) sits in front of the first token. (5) **Extraction: post-turn background task, `asyncio.Semaphore(1)`, max 4 pending (dropped count exposed), 20 s timeout, one 2 s retry, 60 s cooldown after failure, cancelled in the lifespan shutdown; no fallback to the chat model.** Risk: a dropped/failed extraction is silent apart from `droppedExtractions`/logs. (6) **Retrieval: before the model call, on the latest user message, `asyncio.wait_for(to_thread(context_block), 0.3)`; ≤8 facts, ≤600 chars; `""` on cold/disabled/error, in which case `instructions` is byte-identical to `SYSTEM_PROMPT`.** Proven by `ChatAgent._instructions()` unit tests (sentinel fact present; raising/slow memory absent) — no network, no model. Risk: a cold embedder silently yields memory-less replies until warmed at boot. (7) **Episode life: 1800 s gap measured from `MAX(messages.ts)` at write time, plus a boot catch-up that closes and summarises stale open episodes; no exit hook.** What is lost: a session ended by quit is summarised on the next start, and the final episode's summary lags until then. Risk: none for data — every statement commits, so a hard kill loses at most the in-flight turn. (8) **API: eight closures inside `create_app` with `memory: MemoryService | None = None`; all mutations POST (`/forget`, `/facts/{id}`, `/reset` with `{"confirm":"FORGET"}`, `/rebuild`); CORS unchanged; no memory SSE events, so `src/shared/api.ts:98-108` is untouched.** Tests pinning: `test_app_ipc.py:119-131` (registration) and `:227-255` (methods). Risk: the open tab does not live-update — refresh-on-action only. (9) **Schema determinism: shipped `schema.sql` applied once when `PRAGMA user_version = 0`, then bumped to 1; `fact_vecs` is `vec0(embedding float[384] distance_metric=cosine)` with `rowid = semantic_facts.id`; rebuild = `DROP TABLE fact_vecs`, recreate, re-embed every `deleted=0` fact; `procedural_skills` stays schema-only for SP-7; a higher `user_version` degrades memory instead of writing.** Risk: an unknown future schema disables memory until the code catches up — chosen over corrupting a newer DB. (10) **Memory tab scope: enable toggle via `session.persist`; search (`GET /memory/search`), list facts/episodes, edit (`POST /memory/facts/{id}`), forget (`POST …/forget`), full reset with typed `FORGET` (`POST /memory/reset`), rebuild (`POST /memory/rebuild`); every sidecar call degrades to `available:false, detail`.** Risk: eight client functions to keep in contract with eight routes; the `memoryApi` parsing tests are the guard.
  Rewritten sections: `What`, `Context & References` (all four sub-sections), `Task Tree` (5 branches/9 leaves → 7 flat executable nodes), `Implementation Blueprint`, `Validation Loop`, `Anti-Patterns`, `Assumptions`, `Risks`, `Implementation Notes`, `CONFIDENCE`. Corrected stale non-ruling text: the `Current Codebase Structure` file list (named `tabs/placeholder.ts` as "to replace" and omitted `speech.py`/`paths`/tests) and node 4.1's "REPLACE `placeholder.ts`" instruction (the file stays for Skills/Permissions). `Why`, all six `Success Criteria` (including criterion 5's `fastembed bge-small`), and R-001/R-002 are byte-identical. — by: planner — basis: 2026-10-27 survey of `app.py`, `agent.py`, `speech.py`, `config.py`, `voice/assets.py`, `core/pyproject.toml`, `tests/conftest.py`, `test_app_ipc.py`, `src/shared/settings.ts`, `src/shared/api.ts`, `shell.ts`, `voiceApi.ts`, `settings.ui.test.ts`, `sidecar.rs`, `main.py`; Context7 for sqlite-vec (`MATCH … k = ?`, `serialize_float32`, `distance_metric=cosine`) and fastembed (`providers`, `cache_dir`, `local_files_only`, supported 384-d models); GR-002/GR-009/GR-010 · supersedes: SP-5's 2026-10-23 draft body (nodes, blueprint, references, validation) only — its Why, criteria, R-001 and R-002 are retained verbatim · approved-by: n/a (draft, not yet indexed by the orchestrator)
- R-004 [2026-10-27 15:20] **`memory.enabled` ships `true` in both mirrors on the user's explicit decision; nothing else in this plan moved.** The default flips from `false` to `true` in the Python `MemorySettings` (`config.py`, added by node 6's `how:`) and in `src/shared/settings.ts` — both its `MemorySettings` default and its `:211` document default. The set-level record is **GR-011** (2026-10-27 15:05), which also owns the consequence: a persisted document that already carries an explicit `false` keeps it, because normalisation honours explicit values, so this governs what a fresh or repaired document gets, not what an existing user's choice means. The `settings.ts` half is SP-1's file and is therefore a recorded set-level change, not a scope expansion of this sub-plan. The embedder question was asked at the same time and answered "keep `BAAI/bge-small-en-v1.5` at 384 dims", so Success Criterion 5 and every embedder decision (R-003 decision 1, the Risks residual, the documented swap path) stand unchanged. Text amended to match: Status `Draft`→`Active`; the `config.py` lines in `## What` and node 6's `how:`; the `settings.ts` reference entry; node 6 accept (e) and node 7 accept (e), both now asserting the shipped default is `true` and the exit check starting from a `settings.json` with no `memory` key; the L3 manual note; the Assumptions entry (now carrying both consequences); the Privacy note. `Why`, all six Success Criteria (including "fastembed bge-small"), the node set and numbering (7 nodes), every other `how:`/`accept:`, `## What`'s `paths.py` bullet, the anti-patterns, the Validation Loop commands and baselines, R-001–R-003 and CONFIDENCE 8/10 are unchanged. — by: planner — basis: user decision 2026-10-27 15:05 (GR-011) + planner escalation items A (embedder) and B (default toggle) · supersedes: none — corrects a value, not a prior ruling · approved-by: user
- R-005 [2026-10-27 17:20] **The legacy `memory.enabled: false` default is migrated once, in Rust at boot, on the user's decision of 2026-10-27.** GR-011 (2026-10-27 15:05) made `true` the default in both mirrors and kept "a persisted document that already carries an explicit `false` keeps it". That consequence is now narrowed: a document whose `memory` section is *exactly* the value this app shipped (SP-1's `{"enabled": false}` — still present on the reference machine's `%APPDATA%\Allice\settings.json` when this ruling was written) counts as "never chosen" and flips to `true` once. This is SP-9's `migrateModelDefaults` reasoning applied to a single key (`src/shared/settings.ts:48-73`, SP-9 node 2): whole-value match, one-shot by construction, idempotent, no marker key, anything customised left alone. **Why Rust and not TypeScript:** the shell spawns the Python sidecar inside `setup` (`src-tauri/src/main.rs:81`), before any WebView loads, and `create_app` decides once at construction whether to build the memory collaborator (`core/allice_core/app.py:653-662`); a `loadSettings()` migration would therefore land after the decision it exists to change, and the first post-upgrade launch would still run memory-less. So the flip lives in `src-tauri/src/settings.rs` next to `load`/`save`, reusing `settings_file`/`data_dir_in`/`corrupt_file_in`, and is added as builder leaf **node 8**; nodes 1–7 keep their numbers, markers and text. **GR-011 is superseded in one clause only, by reference:** "an explicit `false` is honoured" becomes "an explicit `false` that is not the exact legacy default is honoured". Consequence recorded rather than hidden: a user who deliberately turned memory off *before* this shipped cannot be distinguished from one who never chose and will find it on; toggling it off again writes an explicit `false`, which sticks because the migration matches only the exact legacy value. Text amended in this change: node 8 added; the Task Tree count line (7 → 8 nodes); one paragraph in `## Implementation Notes` on the ordering constraint; one line in `## Risks` on the indistinguishable case. `Why`, all six `Success Criteria`, nodes 1–7 and their markers, R-001–R-004 and CONFIDENCE 8/10 are byte-identical. Two follow-ups this ruling deliberately does **not** perform, both needing approval: (1) node 7(d) still expects "60 passed + empty `git status --porcelain src-tauri/` (no Rust edit was needed)" and is now stale — the honest expectation is 60 + N and a diff limited to `settings.rs`, `main.rs`, `Cargo.toml`, `Cargo.lock`; (2) the "aim for zero Rust edits" line in the planning entry of 2026-10-27 14:45 is historical — this node is a one-file migration, not a scope expansion, and GR-010 still holds: `preserve_order` adds no crate version (indexmap 2.14.2 is already locked), and nothing is bumped. — by: planner — basis: user decision 2026-10-27 (this brief) + the ordering constraint (`main.rs:72-83`, `app.py:653-662`, `sidecar.rs:179`) + SP-9 node 2 / `migrateModelDefaults` + the live `%APPDATA%\Allice\settings.json` read on 2026-10-27 carrying exactly `{"memory": {"enabled": false}}` · supersedes: GR-011's "an explicit `false` keeps it" clause only, by reference (GR-011's `true`-default decision and the embedder decision stand) · approved-by: user

CONFIDENCE: 8/10 — the two honest residuals are the embedder path (fastembed sharing the `onnxruntime` namespace with the GPU build; first-run download and Spanish quality) and the absence of an exit hook (episode summaries lag one session). Both have named fallbacks; closing them needs the node-3 and node-7 runs, not more planning.
