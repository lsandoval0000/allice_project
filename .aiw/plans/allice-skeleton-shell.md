# Sub-Plan: Allice Skeleton — Tauri 2 Shell, Tray, Settings & Model Picker
> Slug: allice-skeleton-shell · Parent index: .aiw/global-plan.md · Status: Done · Created 2026-10-23

## Why
Everything else builds on the desktop shell. This sub-plan delivers the Tauri 2 application skeleton: tray icon with menu, chat + settings windows, the persisted config store, the bundled default model catalog (23 models, syncable from the live opencode-go `/models` endpoint) with per-modality picker UI, and the subscription-key presence check — so later sub-plans (sidecar, voice, avatar) have windows, config, and conventions to plug into.

## Success Criteria
- [x] `pnpm tauri dev` launches a Windows app with a tray icon; menu items open Chat / Settings / Quit.
- [x] Closing the chat window hides to tray (app stays alive); Quit from tray exits fully.
- [x] Settings window shows tabbed UI; Models tab has three pickers (chat / vision / utility) listing the active catalog — the bundled 23-model default, or the synced catalog when a sync has run; selection persists to `%APPDATA%\Allice\settings.json` and survives restart.
- [x] Models tab has a "Sync model catalog" button that fetches `GET https://opencode.ai/inference/go/v1/models`, caches the result in the settings store with per-model endpoint-style metadata retained, and the pickers immediately list the synced set; a failed/offline sync leaves the bundled default untouched (explicit fallback).
- [x] If env var `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` is unset, Settings shows a visible warning; set → green status.
- [x] `cargo clippy -- -D warnings`, `pnpm exec tsc --noEmit`, `pnpm vitest run`, `pnpm biome check .` all pass.

## What
Greenfield scaffold (repo is empty except `.aiw/`). End state:
- Tauri 2 app with two WebView2 windows: `chat` (main, visible) and `settings` (created on demand), plus a system tray (`tray-icon` feature).
- A typed settings store shared by all windows (Tauri store plugin, JSON at app config dir).
- Bundled catalog module `src/shared/catalog.ts` with the default 23-model list and per-model metadata (modality + endpoint style) — the offline seed; a synced catalog (from `GET https://opencode.ai/inference/go/v1/models`) is cached in the settings store and takes precedence when present. The Python sidecar mirrors this arrangement in a later sub-plan.
- Chat UI shell (message list + composer + streaming-ready renderer) with send disabled until the core sidecar sub-plan wires the backend; a status chip shows "backend not connected (planned)".
- Python sidecar scaffold (`core/` uv project) exists but is not yet spawned by Rust — only its lint/type/test loop must pass.

## Context & References

### Documentation & References
```yaml
- url: https://v2.tauri.app/reference/javascript/api/namespacewindow/
  why: Window API surface (setPosition, setIgnoreCursorEvents, alwaysOnTop) reused by later overlay sub-plan
- url: https://v2.tauri.app/learn/system-tray/
  why: TrayIconBuilder + menu construction; verified via Context7 (tauri 2.9.3 src: TrayIconBuilder::with_id, on_menu_event, Menu::with_items)
- url: https://v2.tauri.app/plugin/store/
  why: tauri-plugin-store for settings.json persistence at app config dir
- doc: https://v2.tauri.app/plugin/single-instance/
  why: prevents two Allice tray icons
- doc: https://opencode.ai/v2/docs/console/go/
  section: Endpoints + models
  why: catalog-sync source of truth — `GET https://opencode.ai/inference/go/v1/models` returns `{object:"list", data:[...]}` with bare model ids + per-model endpoint-style metadata (GR-002, verified live 2026-10-23); the "Sync model catalog" action consumes this
- file: (none — greenfield; all conventions are ESTABLISHED by this sub-plan)
  why: N/A
```

### Current Codebase Structure
```bash
allice_project/
├── .aiw/          # research + plans (only content present)
└── .git/
```

### Desired Structure (files to add/modify)
```bash
allice_project/
├── package.json              # pnpm; scripts: dev/build/lint/typecheck/test
├── vite.config.ts            # two entries later; single dev entry now
├── tsconfig.json             # strict: true
├── index.html                # chat entry
├── src/
│   ├── main.ts               # chat window bootstrap
│   ├── pages/chat/chat.ts    # message list + composer (renderer stub)
│   ├── pages/settings/{main.ts, tabs/models.ts, tabs/placeholder.ts}
│   └── shared/
│       ├── catalog.ts        # bundled default catalog (23 models) + ModelInfo/endpoint-style types; sync cache lives in settings store
│       ├── settings.ts       # typed schema + load/save via tauri-plugin-store
│       └── types.ts
├── src-tauri/
│   ├── Cargo.toml            # tauri 2, tauri-plugin-store, tauri-plugin-single-instance, tray-icon feature
│   ├── tauri.conf.json       # windows[], bundle identifiers
│   └── src/{main.rs, tray.rs}
├── core/                     # Python sidecar scaffold (uv) — NOT yet spawned
│   ├── pyproject.toml        # deps: fastapi, uvicorn, pydantic, pydantic-ai; dev: ruff, mypy, pytest, pytest-asyncio
│   ├── allice_core/__init__.py, app.py (FastAPI + /health stub)
│   └── tests/test_health.py
├── assets/icons/             # tray + app icons (Tauri requires 32x32.png, 128x128.png, icon.ico)
└── .gitignore
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (Tauri): tray requires the `tray-icon` cargo feature ("tray-icon": ["tray-icon"] in Cargo.toml features) and icons must exist in tauri.conf.json bundle.icon or build fails.
# GOTCHA (Tauri): closing a window destroys it — for hide-to-tray intercept `WindowEvent::CloseRequested` in Rust and `api.prevent_close()`.
# GOTCHA (Tauri multi-monitor, affects ALL later windows): known 2025 bug creating multiple windows on multi-monitor setups (tauri#14019). RULE: create windows serially in setup(); overlay window comes LAST (later sub-plan).
# GOTCHA (Tauri): env vars of the parent process are readable in Rust via std::env; the frontend cannot read env vars directly — expose a #[tauri::command] for the key-status check.
# GOTCHA (WebView CORS): fetching https://opencode.ai/... from a Tauri webview is subject to CORS — the "Sync model catalog" action must use tauri-plugin-http (or a Rust #[tauri::command] with reqwest); a plain browser fetch will likely fail.
# GOTCHA (opencode-go catalog, GR-002): `GET https://opencode.ai/inference/go/v1/models` returns `{object:"list", data:[...]}` with bare model ids (e.g. "glm-5.3", NOT "opencode-go/glm-5.3") — verified live 2026-10-23 (37 models). Keep per-model endpoint-style metadata (openai-completions / anthropic-messages / google) — some models route Anthropic-style (.../go/anthropic/v1/messages) or Google-style; the picker must carry that metadata per model.
# PATTERN: a synced catalog replaces the picker list but NEVER deletes the bundled DEFAULT_CATALOG — it stays the offline/no-sync fallback.
# PATTERN: pnpm as the package manager; uv for Python; Biome for TS lint/format; ruff+mypy+pytest for Python. Set these here, all later sub-plans reuse them.
# DECISION: %APPDATA%\Allice is the data home (approved). tauri-plugin-store default path = app config dir; verify it resolves to %APPDATA%\Allice (set identifier "com.allice.app"); if not, pass an explicit path.
```

## Task Tree
## 1. Repo scaffold & tooling  [x]  owner: builder
### 1.1. Frontend scaffold  [x]  owner: builder
- accept: `pnpm install && pnpm exec tsc --noEmit && pnpm biome check . && pnpm vitest run` pass in a fresh clone
- how: CREATE package.json (pnpm, scripts dev/build/lint/typecheck/test), tsconfig.json (strict), vite.config.ts, .gitignore (node_modules, dist, src-tauri/target, core/.venv) — Biome default config with 2-space indent
### 1.2. Python core scaffold  [x]  owner: builder
- accept: `uv run ruff check . && uv run mypy . && uv run pytest -q` pass inside `core/`
- how: CREATE core/pyproject.toml (uv, requires-python >=3.11; runtime deps fastapi/uvicorn/pydantic/pydantic-ai; dev deps ruff/mypy/pytest/pytest-asyncio) + allice_core/app.py with `GET /health` returning `{"ok": true}` + one pytest hitting it via httpx ASGI transport
### 1.3. Tauri app scaffold  [x]  owner: builder
- accept: `pnpm tauri build` compiles; app icon appears in taskbar when launched
- how: CREATE src-tauri (via `pnpm create tauri-app` skeleton or manual), tauri.conf.json with identifier com.allice.app, CREATE assets/icons (any placeholder PNG/ICO set), wire vite devUrl

## 2. Windows & tray  [x]  owner: builder
### 2.1. Window definitions  [x]  owner: builder
- accept: app opens chat window; `Allice.showSettings()` command opens/creates the settings window serially
- how: MODIFY src-tauri/tauri.conf.json — declare `chat` window (min 480x640, title "Allice"); CREATE src-tauri/src/windows.rs — create `settings` on demand (NOT at boot, avoids #14019-class issues), PRESERVE window labels "chat"/"settings" (later sub-plans reference them)
### 2.2. Tray icon + menu  [x]  owner: builder
- accept: tray icon visible; left-click opens chat; menu "Settings"/"Quit" work; Quit exits process
- how: CREATE src-tauri/src/tray.rs — TrayIconBuilder with Menu::with_items [Open chat, Settings, Quit]; on_menu_event routes: settings → show_settings; quit → app.exit(0)
### 2.3. Hide-to-tray + single instance  [x]  owner: builder
- accept: clicking chat window X hides (process alive); launching second instance focuses the first
- how: MODIFY src-tauri/src/main.rs — CloseRequested → prevent_close + window.hide(); register tauri-plugin-single-instance

## 3. Settings & config  [x]  owner: builder
### 3.1. Settings schema + persistence  [x]  owner: builder
- accept: schema matches spec below; writing then reloading returns identical object; file exists at %APPDATA%\Allice
- how: CREATE src/shared/settings.ts — SettingsSchema: `{ models: {chat, vision, utility}, voice: {...}, avatar: {...}, memory: {...}, skills: {...}, permissions: {...}, opencode: {baseUrl?: string, catalog: {models: ModelInfo[], syncedAt: string | null, autoSync: boolean, autoSyncIntervalHours: number}} }` all with sane defaults; save/load via tauri-plugin-store (`settings.json`). PRESERVE: `models.chat/vision/utility` keys and `opencode.baseUrl` + `opencode.catalog.models` (synced cache) — later sub-plans depend on these exact names
### 3.2. Bundled default model catalog  [x]  owner: builder
- accept: vitest asserts exactly 23 entries in the bundled default and no duplicates; each has a bare `id` (e.g. `glm-5.3`, never `opencode-go/<id>`) plus `endpointStyle` metadata
- how: CREATE src/shared/catalog.ts — export `DEFAULT_CATALOG: ModelInfo[]` with the 23 approved bare ids: gpt-6-luna, claude-haiku-5-5, gemini-4-argon-contributor, kimi-k3.1-pro, glm-5.3, glm-5.3-flash, qwen3.8-max, qwen3.8-flash, minimax-m3.1-flash, deepseek-v4-pro, deepseek-v4.1-flash, grok-4.7, mimo-v2.6-pro, mimo-v2.5, mimo-v2.5-pro, step-5-preview, kimi-k2.7-code, longcat-2.0, muse-spark-1.3-contributor, hy4-preview, beam-free, qwen3.7-plus, minimax-m3 — each with modality + `endpointStyle` metadata; export `activeCatalog(settings)` helper (synced `settings.opencode.catalog.models` if non-empty, else DEFAULT_CATALOG)
### 3.3. Settings UI — Models tab  [x]  owner: builder
- accept: three selects list the active catalog (bundled default, or synced when present); changing chat model persists and survives app restart
- how: CREATE src/pages/settings/ — left tab rail (Models, Voice, Avatar, Memory, Skills, Permissions); models.ts renders pickers bound to the active catalog; tabs/placeholder.ts renders "Configured in a later milestone" for the rest
### 3.4. Sync model catalog action  [x]  owner: builder
- accept: "Sync model catalog" button in the Models tab fetches `GET https://opencode.ai/inference/go/v1/models`, maps `data[]` (bare ids + metadata) into ModelInfo[], writes them under `settings.opencode.catalog` with `syncedAt`, and the pickers re-render; offline/failed sync → error toast + bundled default untouched; optional auto-sync toggle + interval-hours setting honored on app start
- how: CREATE src/pages/settings/tabs/catalogSync.ts — fetch via tauri-plugin-http (bypasses WebView CORS; never plain fetch), map `{object:"list", data:[...]}` → ModelInfo[], atomically REPLACE `settings.opencode.catalog`; MODIFY tabs/models.ts to render the button + auto-sync toggle; auto-sync check runs on settings load when `autoSync` is enabled and `syncedAt` is older than `autoSyncIntervalHours`

## 4. Chat window shell & key check  [x]  owner: builder
### 4.1. Chat UI shell  [x]  owner: builder
- accept: messages render in a scrollable list; composer accepts multiline; a `renderDelta(msgId, text)` function appends partial text (streaming-ready, unit-tested)
- how: CREATE src/pages/chat/chat.ts — minimal no-framework renderer; export renderDelta for later SSE wiring; status chip "backend: not connected yet"
### 4.2. Subscription key status  [x]  owner: builder
- accept: with env var unset → amber warning in Settings; with it set → green "subscription key detected"; name never displayed
- how: MODIFY src-tauri/src/main.rs — ADD `#[tauri::command] key_status() -> bool` reading `std::env::var("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY")`; INVOKE from settings header

## 5. Skeleton validation  [x]  owner: tester
### 5.1. Unit tests  [x]  owner: tester
- accept: vitest covers renderDelta, settings defaults, catalog count; pytest covers /health
- how: CREATE src/shared/__tests__/catalog.test.ts, settings.test.ts, pages/chat/renderDelta.test.ts
### 5.2. Manual exit check (Phase 0 partial)  [x]  owner: tester
- accept: tray opens windows; settings persist; clippy/tsc/biome/vitest/pytest all green
- how: run full Validation Loop; record results in worklog

## Implementation Blueprint

### Data Models
```ts
// src/shared/settings.ts (canonical schema; Python mirrors it in the core-chat sub-plan)
interface Settings {
  models: { chat: string; vision: string; utility: string };  // catalog ids; defaults: chat=glm-5.3-flash, vision=gemini-4-argon-contributor, utility=glm-5.3-flash
  voice: { enabled: boolean; stt: string; tts: string; inputDevice: string | null; wakeSensitivity: number; pushToTalk: boolean };
  avatar: { enabled: boolean; modelFile: string | null; scale: number; roam: boolean; roamIntervalSec: number };
  memory: { enabled: boolean };
  skills: { allowTrustedSilent: boolean };
  permissions: { computerControl: boolean; screenCapture: boolean; webcam: boolean; destructiveAlwaysConfirm: boolean };
  opencode: { baseUrl?: string; catalog: { models: ModelInfo[]; syncedAt: string | null; autoSync: boolean; autoSyncIntervalHours: number } };  // baseUrl optional override (default endpoint confirmed: https://opencode.ai/inference/go/openai/v1); catalog = synced cache — bundled DEFAULT_CATALOG is the fallback when models is empty
}
```

### Pseudocode (with CRITICAL details)
```rust
// src-tauri/src/tray.rs
let settings = MenuItem::with_id(handle, "settings", "Settings", true, None::<&str>)?;
let menu = Menu::with_items(handle, &[&open_chat, &settings, &quit])?;
TrayIconBuilder::with_id("main").icon(app.default_window_icon().unwrap().clone())
    .menu(&menu).show_menu_on_left_click(false)   // left-click = focus chat
    .on_menu_event(|app, ev| match ev.id.as_ref() {
        "settings" => windows::show_settings(app),
        "quit" => app.exit(0), _ => {}
    }).build(handle)?;
```

## Validation Loop
L1: `cargo fmt --check && cargo clippy -- -D warnings` (in src-tauri/)
L1: `pnpm biome check . && pnpm exec tsc --noEmit` (repo root)
L2: `pnpm vitest run` (root) · `uv run pytest -q` (in core/)
L3: `pnpm tauri dev` manual: tray menu → Settings opens; pick a model; restart app → selection retained; unset/set `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` → warning flips; press "Sync model catalog" → pickers list the live set (37 models at last check); disconnect network → sync shows an error toast and pickers keep the previous list

## Anti-Patterns
- ❌ Do NOT wire any HTTP/LLM calls here — chat send stays a stub; that is the core-chat sub-plan's job.
- ❌ Do NOT create the settings window at boot (serial window creation rule; multi-monitor bug tauri#14019).
- ❌ Do NOT hardcode model list in multiple places — catalog.ts is the only TS source; do not duplicate the list in Python yet.
- ❌ Do not add voice/avatar/memory/control code or deps — stubs only.
- ❌ Do NOT overwrite the bundled DEFAULT_CATALOG with the synced one — sync writes to `settings.opencode.catalog`; catalog.ts stays the offline fallback.
- ❌ Do NOT fetch the /models endpoint with a plain browser `fetch` (CORS) — tauri-plugin-http or a Rust command only.

## Assumptions
- tauri-plugin-store writes into the app-config dir which resolves to `%APPDATA%\Allice` given the bundle identifier; verify at 3.1 and adjust path explicitly if needed.
- pnpm is available on the machine (install if not).
- The `GET /v1/models` endpoint is reachable with (at most) the subscription key as Bearer; a failed sync is non-fatal — the bundled default persists.
- Synced catalog ids arrive bare (e.g. `glm-5.3`); if the live metadata ever omits endpoint style, default it to `openai-completions` and log a warning.
- Rust stable toolchain with the MSVC target is installed (Tauri prerequisite).

## Risks
- Tray API differences between tauri 2.x minors — pin tauri = "2" latest stable and follow 2.9.3 signatures above.
- Icon requirements are strict (build fails without them) — generate placeholders first.

## Implementation Notes
- This sub-plan establishes repo-wide conventions: pnpm, uv, Biome, ruff/mypy, pytest, vitest, `%APPDATA%\Allice` as data home, window labels `chat`/`settings`. Later sub-plans MUST reuse them rather than invent alternatives.
- Chat composer intentionally has no working backend yet; the status chip makes the gap explicit.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:05] Sub-plan created — by: planner — basis: options-report.md Phase 0 + Context7 (tauri 2.9.3 tray/window APIs) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 23:13] Catalog revised per GR-002: the bundled 23-model list becomes the offline default; added a Models-tab "Sync model catalog" action fetching `GET https://opencode.ai/inference/go/v1/models` (`{object:"list", data:[...]}`, bare ids, per-model endpoint-style metadata retained), synced cache stored in `settings.opencode.catalog` with optional auto-sync cadence; picker lists the active catalog (synced if present, else bundled default) — by: planner — basis: GR-002 + https://opencode.ai/v2/docs/console/go/ (Endpoints table) + live /models check 2026-10-23 · supersedes: none · approved-by: user

CONFIDENCE: 8/10 — the new catalog-sync action adds WebView-CORS and live-metadata-shape uncertainty (mitigated: tauri-plugin-http transport, non-destructive sync, bundled default fallback); store-plugin data-dir note as before.
