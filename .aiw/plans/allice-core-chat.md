# Sub-Plan: Allice Core Sidecar & opencode-go Chat Wiring
> Slug: allice-core-chat · Parent index: .aiw/global-plan.md · Status: Done · Created 2026-10-23

## Why
Delivers Phase 0's exit criterion — "type → see streamed reply" — by running the Python AI core as a Tauri sidecar: FastAPI event bus, PydanticAI conversation agent, and the model resolver that routes each modality (chat/vision/utility) to the user's opencode-go subscription with the approved catalog (bundled 23-model default, syncable from opencode-go's `/models` endpoint). Every later sub-plan (voice, avatar, memory, control, skills) consumes this event bus and resolver.

## Success Criteria
- [x] Rust spawns the Python sidecar at app start; sidecar binds `127.0.0.1` (port printed as `ALICE_PORT=<n>` on stdout) and `GET /health` returns ok; app shows "backend: connected".
- [x] Typing in the chat window streams a token-by-token reply from the model selected in Settings → Models → chat; changing the chat model changes the used model (shown in the message footer).
- [x] Only the env var `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` is used for auth; no other vendor API is referenced anywhere in the codebase (grep-clean check).
- [x] Missing key or unreachable endpoint produces a user-visible error bubble, not a crash.
- [x] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` (in core/) and `pnpm vitest run` all pass.

## What
- Sidecar lifecycle: spawn, port handshake, health monitoring, graceful kill on app exit, restart-on-crash (max 3 attempts).
- IPC contract (canonical for the whole app): REST for commands, SSE for events.
  - `GET /health` → `{ok, version, models: {chat, vision, utility}}`
  - `POST /chat` `{message: string, history: Message[]}` → immediately returns `{turnId}`; deltas flow on `/events`
  - `GET /events` → SSE stream of JSON events: `reply.delta {turnId, text}`, `reply.mood {turnId, mood, intensity}`, `reply.done {turnId}`, `backend.status {state, detail}`, `transcript.*` (reserved for voice sub-plan), `emotion` (reserved for avatar)
- Model layer: `catalog.py` (mirror of the bundled 23 default ids + per-model endpoint-style metadata; a synced catalog from settings.json takes precedence), `resolver.py` (modality → model id from settings), `opencode.py` (PydanticAI `OpenAIChatModel` + `OpenAIProvider`; DEFAULT_BASE_URL `https://opencode.ai/inference/go/openai/v1`; per-model endpoint routing; `User-Agent: allice/1.0` + stable `x-opencode-session` headers).
- Chat agent: PydanticAI `Agent` with system prompt; streaming via `run_stream()` + `stream_text()`; mood parsed from an inline `[mood:<name>:<0..1>]` tag convention appended by prompt instruction, stripped before display/TTS.
- Settings sync: backend reads the same `settings.json` (tauri-plugin-store file) on each turn — the picker in the frontend immediately affects the backend with no extra sync protocol, including the synced model-catalog cache under `opencode.catalog`.

## Context & References

### Documentation & References
```yaml
- doc: https://ai.pydantic.dev/models/openai/
  section: OpenAI-compatible models
  critical: OpenAIProvider(base_url=..., api_key=...) + OpenAIChatModel('<model-id>', provider=...) is the verified pattern for custom gateways (Context7-confirmed). Note: changing base_url does NOT change profile selection — pass profile or use defaults for chat-completions-style endpoints.
- doc: https://ai.pydantic.dev/output/
  section: streaming text; stream_output() for structured
  critical: for plain-text chat use result.stream_text() delta stream; for structured (mood/utility) prefer stream_output() partial validation. Verified via Context7 (pydantic-ai docs).
- doc: https://opencode.ai/v2/docs/console/go/
  section: Endpoints + models
  critical: CONFIRMED production base URL `https://opencode.ai/inference/go/openai/v1` (OpenAI-compatible: `/chat/completions` + `/responses`). Some models route Anthropic-style (`https://opencode.ai/inference/go/anthropic/v1/messages`) or Google-style — the per-model endpoint style comes from catalog metadata, never hardcoded. Catalog sync: `GET https://opencode.ai/inference/go/v1/models` → `{object:"list", data:[...]}` with bare model ids (verified live 2026-10-23, 37 models). Clients MUST send `User-Agent: allice/1.0` and a stable `x-opencode-session` header per conversation session (routing/prompt-caching). Auth: Bearer `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`.
- url: https://v2.tauri.app/develop/sidecar/
  why: externalBin sidecar spawning + Rust access to stdout — the port handshake depends on reading the child's stdout lines
- file: src/shared/settings.ts
  why: settings schema + persistence location; backend MUST read the same file with identical key names (models.chat/vision/utility, opencode.baseUrl)
- file: src/shared/catalog.ts
  why: mirror its bundled default ids + endpoint-style metadata verbatim into core/allice_core/llm/catalog.py; keep one python test asserting parity with a vendored copy of the bundled list
- file: .aiw/plans/allice-skeleton-shell.md
  why: window labels, store conventions, repo layout — do not invent new ones
```

### Current Codebase Structure
```bash
core/                      # scaffolded by allice-skeleton-shell: FastAPI /health stub, uv tooling
src/pages/chat/chat.ts     # renderer with renderDelta(msgId, text) exported and unit-tested
src-tauri/src/main.rs      # tray, windows, key_status command
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/
├── app.py                 # FastAPI app, lifespan, event bus, /health /events /chat
├── config.py              # reads settings.json (same file as tauri-plugin-store), settings watcher
├── ipc/bus.py             # in-process pub-sub → SSE generator
├── llm/
│   ├── catalog.py         # bundled default 23-model list (mirrors src/shared/catalog.ts); synced catalog read from settings.json
│   ├── resolver.py        # modality → model id
│   ├── opencode.py        # provider factory: OpenAIChatModel + OpenAIProvider
│   └── mood.py            # [mood:x:y] tag parser
└── agent.py               # PydanticAI chat agent (streaming)
src/
├── shared/api.ts          # port discovery + fetch + SSE client (fetch-event-source or hand-rolled)
└── pages/chat/chat.ts     # MODIFY: wire POST /chat + SSE deltas to renderDelta
src-tauri/src/
├── sidecar.rs             # CREATE: spawn sidecar, parse ALICE_PORT, health poll, restart policy
└── main.rs                # MODIFY: startup spawn; get_sidecar_port command
```

### Known Gotchas & Library Quirks
```text
# CRITICAL (opencode-go, GR-002): DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1" (OpenAI-compatible; supports /chat/completions and /responses). Some models route Anthropic-style (https://opencode.ai/inference/go/anthropic/v1/messages) or Google-style — the endpoint style comes from per-model catalog metadata; only openai-completions-style models go through PydanticAI's OpenAIChatModel directly.
# GOTCHA (PydanticAI headers): OpenAIProvider(base_url=..., api_key=...) cannot add custom headers — build the client instead: OpenAIProvider(openai_client=AsyncOpenAI(base_url=..., api_key=..., default_headers={"User-Agent": "allice/1.0", "x-opencode-session": SESSION_ID})). AsyncOpenAI merges default_headers into every request.
# GOTCHA (opencode-go ids): catalog model ids are BARE ("glm-5.3") — never prefix with "opencode-go/" when building model instances or reading /models responses.
# SESSION: generate one x-opencode-session uuid4 at sidecar startup and reuse it for the process lifetime (one stable id per conversation session — routing/prompt-caching benefit per docs).
# CRITICAL (PydanticAI): OpenAIProvider base_url must include the version path if the gateway expects it (e.g. .../v1) — the openai SDK does not auto-append. The confirmed DEFAULT_BASE_URL already ends in /v1.
# GOTCHA (PydanticAI): TestModel exists for tests but uses its own canned outputs — for streaming tests use it with a custom output text, or mock the provider transport; never hit the network in tests.
# GOTCHA (FastAPI SSE): long-lived SSE over the httpx TestClient is awkward — test the bus with an async consumer directly; only smoke-test /events with a timeout.
# GOTCHA (Tauri sidecar): sidecars must be listed in tauri.conf.json `bundle.externalBin` and the dev-mode binary path differs from the packaged one. For MVP dev, spawn `uv run python -m allice_core.main` via std::process::Command from Rust (simpler, no externalBin yet) and defer externalBin bundling to the integration sub-plan.
# GOTCHA (Windows): spawned child console window flashes unless CREATE_NO_WINDOW (0x08000000) is set in CommandExt::creation_flags.
# PATTERN: all events go through one SSE bus — voice/avatar/memory later publish to the same bus; the frontend subscribes once.
# CONSTRAINT (approved): the ONLY auth path is ALLICE_OPEN_CODE_SUBSCRIPTION_KEY; grep the repo for "api.openai.com|anthropic|googleapis" in CI-lite and fail if found.
```

## Task Tree
## 1. Sidecar lifecycle  [x]  owner: builder
### 1.1. Sidecar entrypoint + port handshake  [x]  owner: builder
- accept: `uv run python -m allice_core.main` prints exactly one line `ALICE_PORT=<n>` then serves; SIGTERM/exit event stops uvicorn cleanly
- how: CREATE core/allice_core/main.py — bind 127.0.0.1:0, print port, run uvicorn; PRESERVE the `ALICE_PORT=` prefix (Rust parses it)
### 1.2. FastAPI endpoints  [x]  owner: builder
- accept: /health ok; /events streams events posted to the bus; POST /chat returns turnId and emits reply.delta events
- how: MODIFY core/allice_core/app.py — ADD ipc/bus.py pub-sub; routes per IPC contract above; CREATE core/allice_core/ipc/bus.py (asyncio.Queue fan-out)
### 1.3. Rust spawn + supervision  [x]  owner: builder
- accept: app boot shows "backend: connected" within 5s; killing python.exe (manual) → status flips to reconnecting and restarts (≤3 tries)
- how: CREATE src-tauri/src/sidecar.rs — Command::new("uv") args ["run","python","-m","allice_core.main"] with working_dir = repo/core, creation_flags CREATE_NO_WINDOW, stdout line parser for ALICE_PORT, health poll every 1s, expose `get_sidecar_port()` command

## 2. Model layer  [x]  owner: builder
### 2.1. Catalog + resolver  [x]  owner: builder
- accept: resolver returns the settings value per modality, falls back to defaults if unknown id; catalog carries per-model endpoint-style metadata; pytest asserts the bundled default equals the TS list (vendored fixture) and that a non-empty synced catalog in settings.json takes precedence
- how: CREATE core/allice_core/llm/catalog.py + resolver.py — MIRROR bare ids + endpoint-style metadata from src/shared/catalog.ts; resolver reads the active catalog (`settings.opencode.catalog.models` if non-empty, else the bundled default); unknown id → log + default
### 2.2. opencode provider factory  [x]  owner: builder
- accept: factory builds a model instance from (model_id, baseUrl, key from env) with `User-Agent: allice/1.0` and a stable `x-opencode-session` header on every request; raises typed NoKeyError when the env var missing; unit test asserts default_headers contents and that DEFAULT_BASE_URL == "https://opencode.ai/inference/go/openai/v1"
- how: CREATE core/allice_core/llm/opencode.py — DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1"; factory: AsyncOpenAI(base_url=settings.opencode.baseUrl or DEFAULT_BASE_URL, api_key=os.environ["ALLICE_OPEN_CODE_SUBSCRIPTION_KEY"], default_headers={"User-Agent": "allice/1.0", "x-opencode-session": session_id()}) → OpenAIChatModel(model_id, provider=OpenAIProvider(openai_client=client)); model ids stay bare (no provider prefix)
### 2.3. Mood parsing  [x]  owner: builder
- accept: `[mood:happy:0.8]` → ("happy", 0.8); text without tag → ("neutral", 0.0); tag stripped from display text; pytest table-driven
- how: CREATE core/allice_core/llm/mood.py — regex parse trailing tag; whitelist moods: happy sad angry surprised anxious excited neutral
### 2.4. Endpoint-style routing  [x]  owner: builder
- accept: routing dispatches on catalog metadata: `openai-completions` → OpenAIChatModel @ the openai base URL; `anthropic-messages` → AnthropicModel @ `https://opencode.ai/inference/go/anthropic/v1` (same Bearer key + same User-Agent / x-opencode-session headers); `google-style` or unknown style → log + fall back to the default openai-completions chat model; pytest table-driven over all style values
- how: CREATE the dispatch in core/allice_core/llm/opencode.py (factory switches on ModelInfo.endpointStyle) — PRESERVE the NoKeyError path; endpoint style always comes from catalog metadata, never hardcoded per id

## 3. Chat agent  [x]  owner: builder
### 3.1. Agent + streaming turn  [x]  owner: builder
- accept: pytest (TestModel) proves: deltas emitted in order, mood event emitted after done, no tag text leaks into deltas
- how: CREATE core/allice_core/agent.py — Agent(model, instructions=SYSTEM_PROMPT) where SYSTEM_PROMPT instructs ending each reply with `[mood:<name>:<x.x>]`; run_stream → async for delta in result.stream_text(): bus.publish(reply.delta); on completion publish mood + done

## 4. Frontend wiring  [x]  owner: builder
### 4.1. Port discovery + SSE client  [x]  owner: builder
- accept: connect flow: invoke get_sidecar_port → GET /health → open /events; reconnect with backoff; vitest for backoff logic
- how: CREATE src/shared/api.ts — module with connect(), on(event, cb), postChat(); hand-rolled EventSource reconnect
### 4.2. Chat page integration  [x]  owner: builder
- accept: typed message → streamed reply appears via renderDelta; mood shown as a subtle chip; model id in message footer; error bubble on failure
- how: MODIFY src/pages/chat/chat.ts — REPLACE stub send with api.postChat + reply.delta subscription; status chip bound to backend.status

## 5. Tests & constraint checks  [x]  owner: tester
### 5.1. Sidecar test suite  [x]  owner: tester
- accept: pytest: bus pub-sub, resolver fallback, mood table, agent streaming with TestModel, config read of a sample settings.json
- how: CREATE core/tests/{test_bus.py, test_resolver.py, test_mood.py, test_agent_stream.py, test_config.py}
### 5.2. No-vendor-API constraint check  [x]  owner: tester
- accept: grep over repo (excluding .aiw, node_modules) finds zero references to non-opencode vendor endpoints
- how: run: `grep -rEi "api\.openai\.com|anthropic\.com|googleapis|generativelanguage|elevenlabs" --exclude-dir={node_modules,target,.aiw,.venv} .` — must return nothing
### 5.3. Manual exit check (Phase 0 exit criterion)  [x]  owner: tester
- accept: "type → see streamed reply" works with a real key; wrong key → clear error
- how: run `pnpm tauri dev` with env var set; send "Hola, ¿quién eres?"; confirm streaming + mood chip

## Implementation Blueprint

### Data Models
```python
# core/allice_core/config.py — reads the SAME settings.json written by tauri-plugin-store
class ModelsCfg(BaseModel): chat: str = "glm-5.3-flash"; vision: str = "gemini-4-argon-contributor"; utility: str = "glm-5.3-flash"
class ModelInfoCfg(BaseModel): id: str; endpoint_style: str = "openai-completions"  # mirrors src/shared/catalog.ts ModelInfo
class CatalogCfg(BaseModel): models: list[ModelInfoCfg] = []; synced_at: str | None = None  # synced cache; empty → bundled default
class OpenCodeCfg(BaseModel): base_url: str | None = None; catalog: CatalogCfg = CatalogCfg()
class Settings(BaseModel): models: ModelsCfg = ModelsCfg(); opencode: OpenCodeCfg = OpenCodeCfg()  # ignore-unknown: other tabs' keys are not our business
```

### Pseudocode (with CRITICAL details)
```python
# core/allice_core/agent.py — streaming turn
async def run_turn(message: str, history: list[Message], modality: str = "chat") -> None:
    model = resolver.for_modality(modality)          # reads settings.json fresh each turn (active catalog: synced else bundled default)
    agent = Agent(model, instructions=SYSTEM_PROMPT) # model_name must be the raw BARE catalog id
    turn_id = uuid4().hex
    async with agent.run_stream(history + [message]) as result:
        async for delta in result.stream_text():
            await bus.publish("reply.delta", {"turnId": turnId, "text": delta})
    text = await result.output  # full text
    mood, intensity = parse_mood(text)               # strip [mood:x:y] BEFORE publishing deltas is impossible
    await bus.publish("reply.done", {"turnId": turnId})
    await bus.publish("reply.mood", {"turnId": turnId, "mood": mood, "intensity": intensity})
```
```text
CRITICAL: deltas include the raw trailing "[mood:...]" while streaming — the frontend renders them (acceptable), but the FINAL displayed text must have the tag stripped; simplest: frontend strips /\\[mood:\\w+:[\\d.]+\\]\\s*$/ on reply.done. TTS (voice sub-plan) MUST strip before synthesis.
```

```python
# core/allice_core/llm/opencode.py — provider factory (GR-002 wiring)
DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1"

def build_model(info: ModelInfo, base_url: str | None, key: str, session: str):
    # PATTERN: endpoint style ALWAYS from catalog metadata; ids stay BARE ("glm-5.3")
    base = base_url or DEFAULT_BASE_URL
    headers = {"User-Agent": "allice/1.0", "x-opencode-session": session}  # session = uuid4 at startup, stable per conversation
    if info.endpoint_style == "openai-completions":
        client = AsyncOpenAI(base_url=base, api_key=key, default_headers=headers)
        return OpenAIChatModel(info.id, provider=OpenAIProvider(openai_client=client))
    if info.endpoint_style == "anthropic-messages":
        client = AsyncAnthropic(base_url="https://opencode.ai/inference/go/anthropic/v1",
                                api_key=key, default_headers=headers)
        return AnthropicModel(info.id, provider=AnthropicProvider(anthropic_client=client))
    # google-style / unknown → fallback (default openai-completions model) + warning log
```

## Validation Loop
L1: `uv run ruff check . && uv run mypy .` (in core/) · `pnpm biome check . && pnpm exec tsc --noEmit` (root)
L2: `uv run pytest -q` (in core/) · `pnpm vitest run` (root)
L3: `uv run python -m allice_core.main` → `curl http://127.0.0.1:<port>/health` → manual `pnpm tauri dev` streaming check (Phase 0 exit)

## Anti-Patterns
- ❌ No vendor SDKs, no `openai` python package import as a *client to OpenAI* — only as PydanticAI's transport pointed at opencode-go.
- ❌ No polling the LLM for mood in a second call while streaming text (wasteful + adds latency); use the tag convention.
- ❌ Don't buffer the whole reply before showing (defeats streaming); don't put secrets in settings.json — key stays in env var only.
- ❌ Don't read settings.json into a long-lived cache — re-read per turn so the picker takes effect immediately.

## Assumptions
- opencode-go exposes an OpenAI-compatible chat-completions endpoint; the production base URL is CONFIRMED as `https://opencode.ai/inference/go/openai/v1` (GR-002); `opencode.baseUrl` in settings remains an optional override.
- The subscription key grants access to the opencode-go model set (bundled 23-model default; live list via the `/models` sync the frontend performs).

## Risks
- Gateway response shape differences (e.g., tool-call quirks per model) — MVP uses plain text turns only; structured/complex tool routing arrives with later sub-plans and must be re-verified per model.
- PydanticAI version churn — pin `pydantic-ai-slim[openai]` with an exact version in pyproject.toml.

## Implementation Notes
- The event bus and `transcript.*`/`emotion` event names are reserved now so the voice and avatar sub-plans can publish without contract changes.
- `DEFAULT_BASE_URL = "https://opencode.ai/inference/go/openai/v1"` is a confirmed constant in opencode.py (GR-002; no TODO left); the `x-opencode-session` id is generated once at sidecar startup and reused for the process lifetime.
- The /models sync itself lives in SP-1 (frontend); this sidecar only READS the synced cache from settings.json — no duplicate sync logic here.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:08] Sub-plan created — by: planner — basis: options-report.md Phase 0/2g + Context7 (pydantic-ai OpenAIProvider/streaming, faster-whisper API familiarity) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:08] Ruling: mood transported as an inline `[mood:<name>:<intensity>]` tag stripped client-side, instead of a second structured LLM call — keeps single-stream latency; revisiting is allowed in the integration sub-plan if quality suffers — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-23 23:13] opencode-go wiring confirmed per GR-002: `DEFAULT_BASE_URL = https://opencode.ai/inference/go/openai/v1` (OpenAI-compatible; /chat/completions + /responses); added per-model endpoint-style routing from catalog metadata (anthropic-messages → anthropic/v1 endpoint with same Bearer key + headers; google-style/unknown → fallback); HTTP client must send `User-Agent: allice/1.0` and a stable `x-opencode-session` uuid per conversation session (sidecar lifetime); catalog ids are bare (no `opencode-go/` prefix); synced catalog from settings.json takes precedence over the bundled 23-model default. Resolves the former "base URL unconfirmed" open question — by: planner — basis: GR-002 + https://opencode.ai/v2/docs/console/go/ (Endpoints table) + live /models check 2026-10-23 · supersedes: none · approved-by: user

CONFIDENCE: 9/10 — base URL, headers, and catalog ids are confirmed (GR-002); residual uncertainty is the exact response shape of anthropic-style routing for models that don't use the OpenAI-style endpoint (fallback path defined in 2.4).
