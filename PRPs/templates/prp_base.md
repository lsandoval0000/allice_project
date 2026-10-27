# PRP: [Feature Name]

> **Version:** 1.0
> **Created:** [YYYY-MM-DD]
> **Status:** Draft | Ready | In Progress | Completed
> **Sub-plan:** [SP-N from `.aiw/global-plan.md`, or "none"]
> **Layers touched:** [] Frontend (TS) · [] Rust shell (`src-tauri/`) · [] Python core (`core/`)

---

## Goal

[What needs to be built — the concrete end state the user can observe in Allice]

## Why

- [User value for the desktop companion]
- [Which sub-plan / global ruling (GR-xxx) this advances]
- [Problems this solves]

## What

[User-visible behavior and technical requirements]

### Success Criteria

- [ ] [Measurable outcome 1 — e.g. event `foo.bar` appears on `/events` within N ms]
- [ ] [Measurable outcome 2]
- [ ] All quality gates in "Final Checklist" pass

---

## All Needed Context

### Documentation & References

```yaml
# MUST READ
- file: README.md
  why: Architecture, IPC contract (REST for commands, SSE for everything async), known limitations
- file: core/README.md
  why: Full sidecar contract, voice/audio local-only rules
- file: .aiw/global-plan.md
  why: Sub-plan registry and binding global rulings (GR-001…); never contradict an approved ruling
- file: .aiw/plans/[sub-plan].md
  why: Plan-local nodes, decisions (R-xxx) and acceptance gates for this area

# Pattern files (pick the relevant ones)
- file: src/shared/api.ts
  why: Port discovery → /health → SSE-over-fetch, backoff, event allow-list
- file: src/shared/settings.ts
  why: Typed settings schema + defaults + load/save
- file: src-tauri/src/sidecar.rs
  why: Supervisor, handshake (ALICE_PORT=<n>), restarts, job object
- file: core/allice_core/app.py
  why: FastAPI routes, CORS allow-list
- file: core/allice_core/ipc/
  why: Event names/types, asyncio fan-out bus, SSE encoder
- file: core/tests/conftest.py
  why: Offline test harness (PydanticAI request gate closed, fake models)

- url: [Official docs URL]
  why: [Specific section]
```

### Current Codebase Structure

```text
index.html / settings.html / overlay.html   # Vite entries (chat, settings, avatar overlay)
src/
  main.ts                 # chat bootstrap, first-run settings load
  pages/chat/             # chat window
  pages/settings/         # settings shell + tabs/
  pages/overlay/          # Live2D avatar overlay (pixi.js v8 + pixi-live2d-display)
  shared/                 # api.ts, settings.ts, catalog.ts (+ *.test.ts colocated)
src-tauri/src/            # main.rs, sidecar.rs, windows.rs, tray.rs, settings.rs, triggers.rs
core/allice_core/         # main.py, app.py, agent.py, config.py, ipc/, llm/, voice/
core/tests/               # pytest suite (offline)
public/models/allice/     # bundled Live2D model (user-owned, no commercial use)
```

### Desired Structure (files to add/modify)

```text
# Show new/changed files with their responsibility
```

### Known Gotchas & Project Rules

```text
# CRITICAL: Target runtime is Windows 10/11 (WebView2). Dev machine may be macOS — Windows-only
#   paths (job objects, SendInput, UIA, CREATE_NO_WINDOW, %APPDATA%\Allice) must be cfg-gated /
#   tested via unit tests; mark anything only verifiable on Windows as a HUMAN/WINDOWS check.
# CRITICAL: Cloud models ONLY via the opencode-go subscription (GR-001/GR-002). No direct
#   Anthropic/OpenAI APIs. Live verification turns use `mimo-v2.6-flash` (GR-003) — sync the
#   catalog first or the resolver silently falls back to another model.
# CRITICAL: The subscription key (ALLICE_OPEN_CODE_SUBSCRIPTION_KEY) never reaches the frontend,
#   is never logged, never rendered; errors must redact it.
# CRITICAL: IPC contract — REST for commands, SSE (`/events`) for async. New events need: a name
#   in core/allice_core/ipc/events, and an entry in the src/shared/api.ts allow-list (otherwise
#   the frontend silently drops it). Update README IPC tables.
# CRITICAL: Core binds 127.0.0.1 only; CORS is an explicit allow-list, never "*".
# CRITICAL: Sidecar port is ephemeral and changes on restart — never cache a URL; go through the
#   handshake in api.ts.
# CRITICAL: Window labels `chat`, `settings` (and overlay) are contractual; new windows need an
#   ACL entry in src-tauri/capabilities/default.json.
# CRITICAL: Settings: a file that cannot be parsed is quarantined, never overwritten; core reads
#   settings per turn, never cached.
# CRITICAL: Audio is local-only (STT faster-whisper, TTS kokoro-onnx). No wake word (GR-004).
# CRITICAL: Avatar engine is Live2D Cubism, not VRM/three.js (GR-006).
# GOTCHA: Biome ignores src-tauri/, core/, assets/, .aiw/ — don't expect it to format them.
# GOTCHA: Python tests must stay offline (FunctionModel/TestModel); GPU tests are `-m gpu` only.
# GOTCHA: pnpm is the only JS package manager; uv the only Python one.
```

---

## Implementation Blueprint

### Data Models / Contracts

```text
# TS types (src/shared/*), Pydantic models (core/allice_core/*), Rust structs (serde)
# New REST endpoints:   METHOD /path  {request} → {response}
# New SSE events:       name  {payload}  meaning
```

### Tasks (in execution order)

```yaml
Task 1: [Description]
  - MODIFY: core/allice_core/...
  - MIRROR pattern from: core/allice_core/...
  - TEST: core/tests/test_....py

Task 2: [Description]
  - MODIFY: src/shared/api.ts (allow-list new event)
  - CREATE: src/pages/.../foo.ts + foo.test.ts (colocated)

Task 3: [Description]
  - MODIFY: src-tauri/src/...rs
  - ADD: #[cfg(test)] mod tests

Task N: Docs
  - MODIFY: README.md (IPC tables, layout, quality-gate counts), core/README.md if contract changed
  - APPEND: .aiw/worklogs/[sub-plan].md
```

### Pseudocode (with CRITICAL details)

```text
# Per task, key logic + the gotchas above that apply
```

### Integration Points

```yaml
IPC: core/allice_core/ipc/events.py ↔ src/shared/api.ts allow-list
SETTINGS: src/shared/settings.ts (schema+defaults) ↔ core/allice_core/config.py ↔ src-tauri/src/settings.rs
TAURI: src-tauri/src/main.rs (commands/plugins), capabilities/default.json, tauri.conf.json
VITE: vite.config.ts inputs (new HTML entry)
```

---

## Validation Loop

### Level 1: Syntax, Style & Types

```bash
# Frontend (repo root)
pnpm lint:fix && pnpm lint
pnpm typecheck

# Rust (src-tauri/)
cd src-tauri && cargo fmt --check && cargo clippy --all-targets -- -D warnings; cd ..

# Python (core/)
cd core && uv run ruff check . --fix && uv run ruff format . && uv run mypy .; cd ..
```

### Level 2: Unit Tests

```text
TS:     colocated src/**/*.test.ts, vitest (`describe/it/expect`), environment node
        (use happy-dom per-file when DOM is needed)
Rust:   #[cfg(test)] modules in the same file
Python: core/tests/test_*.py, pytest + pytest-asyncio, offline fake models only
```
```bash
pnpm test
cd src-tauri && cargo test; cd ..
cd core && uv run pytest -q; cd ..
```

### Level 3: Integration / Manual

```bash
pnpm tauri dev    # Windows; status chip must reach "backend: connected" in ~3–5 s
# Live model check (only if needed): catalog synced, model = mimo-v2.6-flash (GR-003)
# Record anything only verifiable on Windows hardware as a HUMAN check in the worklog
```

---

## Final Checklist

- [ ] `pnpm lint` clean
- [ ] `pnpm typecheck` clean
- [ ] `pnpm test` passing
- [ ] `cargo fmt --check` + `cargo clippy --all-targets -- -D warnings` + `cargo test` (src-tauri/)
- [ ] `uv run ruff check .` + `uv run mypy .` + `uv run pytest -q` (core/)
- [ ] IPC contract changes reflected in README.md / core/README.md and the api.ts allow-list
- [ ] No secret logged or sent to the frontend
- [ ] Worklog entry appended in `.aiw/worklogs/`
- [ ] Human/Windows-only checks listed explicitly

---

## Anti-Patterns to Avoid

- ❌ Don't call vendor APIs directly — opencode-go only
- ❌ Don't use `EventSource` or a cached sidecar URL — use api.ts
- ❌ Don't add network calls to tests
- ❌ Don't bind the core to 0.0.0.0 or widen CORS
- ❌ Don't overwrite a corrupt settings file
- ❌ Don't add a second package manager (npm/yarn/pip)
- ❌ Don't claim a Windows-only behavior is verified when it was only run on macOS

---

## Notes

[Decisions, deferred options, links to rulings]
