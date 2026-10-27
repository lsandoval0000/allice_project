# Allice

Windows desktop AI companion: a Tauri 2 shell (Rust) supervising a local Python sidecar.

**Current state: type → see a streamed reply.** The Rust side spawns and supervises the Python
core in `core/`, the core streams model output over server-sent events, and the chat window
renders deltas as they arrive. Streaming was verified end-to-end on `glm-5.3-flash` and
`glm-5.3` with a real opencode-go subscription key. A missing key or a crashed sidecar produces a
visible error instead of taking the app down, and a crash is replaced automatically.

## Prerequisites

| Requirement      | Verified on this repo       | Notes                                              |
| ---------------- | --------------------------- | -------------------------------------------------- |
| Windows          | 10 22H2 (build 19045)       | Windows 10 or 11                                   |
| WebView2 runtime | 155.0.4283.62               | Ships with Windows 11; install on Windows 10       |
| Node + pnpm      | Node v24.18.1, pnpm 11.22.0 | `pnpm` is the only package manager used            |
| Rust             | 1.98.1 stable, MSVC target  | Needs VS Build Tools 2022 (MSVC + Windows SDK)     |
| uv               | 0.13.1, CPython 3.13.16     | `core/.python-version` pins 3.13; `>=3.11` allowed |

`uv` must be on `PATH`: the app launches the Python core through `uv run`, there is no bundled
interpreter or sidecar binary yet (see [Known limitations](#known-limitations)).

## Run it

```bash
pnpm install
cd core && uv sync && cd ..   # once, so the first launch is not a cold Python install
cd core && uv run python -m allice_core.voice.prefetch && cd ..   # once: whisper weights (~1.5 GB)
pnpm tauri dev
```

That starts the Vite dev server (port 1420, strict), launches Allice with its tray icon, and
spawns the Python core. The chat window is titled "Allice"; its status chip goes
`backend: connecting` → `backend: connected` within roughly 3–5 s.

The prefetch step is the only download the voice pipeline ever needs; it writes the weights to
`%APPDATA%\Allice\models\faster-whisper\medium` (relocatable with `ALLICE_MODELS_DIR`) and the
sidecar loads them from there with no network. Skipping it is not fatal: the app still runs, and
`/voice/status` reports `mode: error` with the command to run while the microphone and the
triggers keep working.

The subscription key is read from the **launching** process environment, so set it before
starting Allice:

```powershell
$env:ALLICE_OPEN_CODE_SUBSCRIPTION_KEY = "..."   # then: pnpm tauri dev
```

Without it the app still runs and connects: the chat window shows a header notice and each
attempt to send produces an error bubble instead of a reply.

Frontend-only loop (no Tauri APIs, therefore no backend): `pnpm dev` serves port 1420 in a plain
browser, where the chat window renders but the chip stays on `backend: connecting`.

## Build

```bash
pnpm build                    # typecheck + Vite build into dist/ (frontend only)
pnpm tauri build --no-bundle  # release Windows executable
```

`pnpm tauri build --no-bundle` produces `src-tauri/target/release/allice.exe` and is the
verified build path. The executable locates `core/` at runtime — the repo layout for dev and
no-bundle builds, or a `core/` directory beside the executable — so the Python sources are not
embedded in the binary. Installer bundling (NSIS/MSI) is part of the packaging milestone.

## Quality gates

Every command below passes on the current tree.

| Scope    | Command                                              | Result               |
| -------- | ---------------------------------------------------- | -------------------- |
| TS lint  | `pnpm biome check .` (also formats; `pnpm lint:fix`) | 37 files, clean      |
| TS types | `pnpm typecheck` (`tsc --noEmit`, strict)            | clean                |
| TS tests | `pnpm test` (`vitest run`)                           | 10 files / 152 tests |
| Rust     | `cargo fmt --check` (in `src-tauri/`)                | clean                |
| Rust     | `cargo clippy --all-targets -- -D warnings`          | clean                |
| Rust     | `cargo test`                                         | 27 tests             |
| Python   | `uv run ruff check .` (in `core/`)                   | clean                |
| Python   | `uv run mypy .` (strict)                             | 46 source files      |
| Python   | `uv run pytest -q` (in `core/`)                      | 249 tests (+3 gpu)   |

Rust gates run from `src-tauri/`, Python gates from `core/`. Biome is scoped to the JS/TS tree —
`src-tauri/`, `core/`, `assets/` and `.aiw/` are excluded so it can never reformat Rust, Python
or plan files. `uv run pytest -q` deselects the `gpu` marker (`-m "not gpu"` in `addopts`), so
the Python gate needs neither a GPU nor the downloaded weights; `uv run pytest -q -m gpu` runs
the real-model tests (3 of them) on a CUDA machine.

## Architecture

Three layers, one contract: **REST for commands, SSE for everything asynchronous.**

```text
Tauri WebView (chat window)
  │  invoke get_sidecar_port · listen allice://sidecar-state
  │  GET /health · GET /events (SSE) · POST /chat
  ▼
Rust supervisor (src-tauri/src/sidecar.rs, one thread)
  │  spawn: uv run python -m allice_core.main   (cwd core/, CREATE_NO_WINDOW)
  │  handshake: one "ALICE_PORT=<n>" line on stdout
  │  liveness: GET /health every 1 s
  ▼
Python core (core/allice_core, FastAPI on 127.0.0.1 only)
  └─ model layer → opencode-go subscription endpoints
```

**Rust supervisor.** Spawns the core at app start with no console window, waits for the single
`ALICE_PORT=` line, then polls `GET /health` until it answers 200 — that moment is
`backend: connected` and normally lands 3–5 s after boot. The frontend asks for the port with
`get_sidecar_port` and follows every change through the `allice://sidecar-state` event (payload
`{state, port, restarts, detail}`); `sidecar_status` returns the same snapshot on demand. A crashed
process — or one that fails three consecutive health probes — is restarted with capped backoff, at
most **3 consecutive attempts**; the counter resets after a healthy connect. On exit the whole
`uv` → `python` tree is terminated through a Windows job object, so nothing outlives Allice.
`ALLICE_CORE_DIR` overrides where the supervisor looks for `core/` (tests, alternate checkouts).

**Frontend transport.** `src/shared/api.ts` performs the handshake `get_sidecar_port` →
`GET /health` → `GET /events`, then reads the SSE stream with a hand-rolled parser over `fetch`
rather than `EventSource`, because a supervisor restart hands out a **new** ephemeral port and
`EventSource` pins its URL. Every retry repeats the whole handshake, with jittered exponential
backoff (250 ms base, 5 s cap); a supervisor `connected` event cuts a pending wait short, and a
supervisor `error` (restarts exhausted) stops retrying instead of hiding it.

**Python core.** FastAPI bound to `127.0.0.1` with a CORS allow-list for the Vite dev server and
the Tauri origins (never a wildcard). Every turn is a background task; events fan out through an
asyncio bus to all `/events` subscribers, which is why voice, avatar and memory can publish on the
same stream later without a protocol change.

## IPC contract

| Endpoint                     | Behaviour                                                                                                                                                                                                                 |
| ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GET /health`                | `{ok, version, models: {chat, vision, utility}}`. `ok` is liveness only — it stays `true` when the subscription key is missing. `models` reports the ids **selected** in settings, not the resolved/fallback ones.        |
| `GET /events`                | SSE. Each frame is `event: <name>` plus one JSON `data:` line carrying the same `"event"` name; comments (`: keep-alive`, every 15 s) keep the stream open. Replays the current `backend.status` to every new subscriber. |
| `POST /chat`                 | `{message, history: [{role, content}]}` → `{turnId}` immediately. The reply itself is not returned here; it streams on `/events`.                                                                                         |
| `GET /providers`             | Every provider with `{id, label, kind, enabled, needsKey, configured, keySource, baseUrl}`. Never returns a key, not even a prefix.                                                                                       |
| `PUT /providers/{id}/key`    | `{key}` → stores it in the system keychain; responds with the provider status (no key). `422` blank/keyless provider, `404` unknown id, `503` no keychain.                                                                |
| `DELETE /providers/{id}/key` | Forgets the stored key; an `ALLICE_*` environment variable still applies.                                                                                                                                                 |
| `GET /providers/{id}/models` | `{models: [{id, modality}], fetchedAt}` for the Settings window to store as `providers.<id>.catalog`. `401` no/rejected key, `404` no listing, `502` provider or network error. Never echoes the upstream body.           |
| `POST /providers/{id}/test`  | `{ok, detail}` from a model listing — a diagnostic, always `200`.                                                                                                                                                         |

| Event            | Payload                               | Meaning                                                                   |
| ---------------- | ------------------------------------- | ------------------------------------------------------------------------- |
| `reply.start`    | `{turnId, model}`                     | Turn accepted; `model` is the bare id that actually answered (footer)     |
| `reply.delta`    | `{turnId, text}`                      | Display text chunk; never contains the mood tag                           |
| `reply.done`     | `{turnId}`                            | All text produced; the frontend strips a residual trailing mood tag here  |
| `reply.mood`     | `{turnId, mood, intensity}`           | Parsed mood, published **after** `reply.done`                             |
| `reply.error`    | `{turnId, detail}`                    | Turn failed; `detail` is safe to show and the key is redacted             |
| `backend.status` | `{state: "ready" \| "error", detail}` | Process-level readiness (key present / missing), shown as a header notice |

`transcript.*` and `emotion` are reserved names for the voice and avatar milestones; they already
belong to the bus contract, so those plans need no protocol change.

The voice milestone (SP-3) adds `GET /audio/devices`, `GET /voice/status` and `POST /voice/listen`
to this surface, a `voice.state` event (`idle`/`listening`/`thinking`/`speaking`), and a `loading`
value for `backend.status` while a wake-word model warms up in the background. The reserved slots
are `transcript.partial`, `transcript.final`, `tts.start`, `tts.chunk`, `tts.end` and `tts.rms`;
`core/README.md` documents the full contract and the local-only audio rules.

## Repository layout

```text
index.html                 # chat window entry (Vite input "main")
settings.html              # settings window entry (Vite input "settings")
src/
  main.ts                  # chat bootstrap; also owns first-run settings load
  pages/chat/              # chat window: message list, composer, renderDelta, backend wiring
  pages/settings/          # settings shell, key-status pill, tabs/
  shared/api.ts            # port discovery → /health → SSE over fetch, backoff, postChat
  shared/settings.ts       # typed settings schema + defaults + load/save
  shared/catalog.ts        # the single TS source of the model catalog
src-tauri/
  tauri.conf.json          # identifier com.allice.app, chat window, data-dir override
  capabilities/default.json# window ACL + scoped http permission
  src/main.rs              # plugins, IPC commands, close-to-hide handler, sidecar shutdown
  src/sidecar.rs           # sidecar supervisor: spawn, handshake, health, restarts, job object
  src/windows.rs           # window labels and on-demand settings creation
  src/tray.rs              # tray icon and menu routing
  src/settings.rs          # settings path resolution, snapshot, corrupt-file quarantine
core/
  allice_core/main.py      # entrypoint: bind 127.0.0.1:0, print ALICE_PORT=<n>, run uvicorn
  allice_core/app.py       # FastAPI app: /health, /events, /chat, CORS allow-list
  allice_core/agent.py     # streaming chat turn, system prompt, mood publishing
  allice_core/config.py    # read-only settings.json reader (per turn, never cached)
  allice_core/ipc/         # event types, asyncio fan-out bus, SSE encoder
  allice_core/llm/         # catalog mirror, modality resolver, provider factory, mood parser
  tests/                   # pytest suite (offline: fake models, no vendor calls)
assets/icons/              # app + tray icons, regenerable (see below)
scripts/generate-icons.ps1 # draws the icon source PNG with System.Drawing
```

`.aiw/` holds the plans and worklogs; it is not part of the product.

## Windows and behaviour

- **Two windows.** `chat` loads `index.html` and is declared in `tauri.conf.json`.
  `settings` loads `settings.html` and is created on demand only — never at boot — and
  recreated after it is closed. Window labels `chat` and `settings` are contractual.
- **Tray menu.** Open chat / Settings / Quit. Left-clicking the icon focuses the chat
  window; Quit exits the process fully, which also stops the Python sidecar.
- **Hide to tray.** Closing the chat window (the X) hides it; the process keeps running
  and the tray icon stays. The settings window still closes normally.
- **Single instance.** Launching `allice.exe` again forwards to the running instance and
  re-shows the chat window instead of creating a second tray icon.

## Where data lives

`%APPDATA%\Allice\settings.json` — the only persisted state today.

The downloaded speech models live next to it, in `%APPDATA%\Allice\models` (the Silero VAD graph
is small enough to ship in `assets/`; the ~1.5 GB whisper conversion is not).

This is enforced twice, because Tauri's default would be `%APPDATA%\com.allice.app`:

1. `appDirectoriesOverride.data = "$DATA/Allice"` in `tauri.conf.json`, so every later
   feature (memory DB, downloaded models) inherits the same home;
2. the frontend passes the absolute path resolved by the `settings_snapshot` command to
   `tauri-plugin-store`, so the write cannot land in the identifier directory.

`tauri-plugin-store` owns the write path. The Python core only ever **reads** the same document,
on every turn and never from a cache, so a model picker change takes effect immediately with no
sync step. Unreadable values degrade to defaults instead of failing a turn.

Loading is defensive:

- missing or mistyped keys fall back to defaults, so a hand-edited file cannot crash the
  app;
- a file that cannot be parsed is **never overwritten** — it is moved aside as
  `settings.json.<millis>.corrupt` and a fresh default document is written. The read is
  done in Rust for exactly this reason: `tauri-plugin-store` ignores deserialize errors
  and would silently replace the file on the next save;
- an existing document is left untouched (same bytes, same mtime) until something is
  actually edited.

The settings window footer shows the resolved path and whether it is writable.

## Settings

Seven tabs: **Models, Providers, Voice, Avatar, Memory, Skills, Permissions**. Models,
Providers and Voice are functional; the rest render "Configured in a later milestone."

**Models** has, for each slot — chat, vision, utility — a provider picker (opencode-go plus every
provider enabled in Providers) and a model picker over that provider's list: opencode-go's
_active catalog_ (synced if cached, else the bundled default) or the provider's synced list.
Lists over 40 entries are grouped by `vendor/` prefix; **Other id…** takes an id by hand. A
slot's provider and model are saved together. Defaults are `models.chat = glm-5.3-flash`,
`models.vision = gemini-4-argon-contributor`, `models.utility = glm-5.3-flash`, all on
opencode-go. Changes persist and the sidecar picks them up on the next turn.

**Providers** has one card per provider: its state (`No key`, `Key in environment`,
`Key in keychain`, `Local · no key needed`, `Server not reachable`), an **Offer in the model
pickers** switch, a write-only key field (cloud providers), a base URL override, **Test
connection** and **Sync models**. A pasted key goes straight to `PUT /providers/{id}/key`, which
stores it in the system keychain; the field is cleared at once and no key is ever written to
the settings document, logged, or read back. An environment variable wins over the keychain,
so **Delete key** only removes the stored copy. With the core down, switches and base URLs still
save; keys, tests and syncs say the core is not running.

**Key pill.** The header follows the chat slot's provider (`GET /providers`):
`opencode-go key missing — add it in Providers or set ALLICE_OPEN_CODE_SUBSCRIPTION_KEY` (amber),
`… key detected` (green) or `… runs locally — no key needed`. It refreshes after any key or
provider change — no restart needed for keychain keys. (The Rust `key_status` command remains
for compatibility; the window no longer calls it.)

## Model catalog

`src/shared/catalog.ts` is the single TypeScript source of model ids; `core/allice_core/llm/catalog.py`
mirrors it for the backend, with a test asserting the two lists agree. Each entry carries
`modality` (`text` / `vision`) and `endpointStyle` (`openai-completions` / `anthropic-messages` /
`google`).

- **Bundled default: exactly 23 models**, frozen, used offline and as the fallback.
- **Sync model catalog** (Models tab) fetches
  `GET https://opencode.ai/inference/go/v1/models` through `tauri-plugin-http` — a plain
  webview `fetch` would hit CORS. The result is validated, mapped, and written atomically
  to `opencode.catalog.models` with a `syncedAt` timestamp; the pickers re-render.
  The last live sync returned **37 models**.
- A non-empty synced catalog takes precedence over the bundled list for backend routing; the
  bundled list itself is never replaced. A failed or offline sync leaves the stored catalog and
  the on-screen picker list untouched and shows an error toast.
- Auto-sync is available but **off by default** (interval 24 h). When enabled it is
  evaluated when the settings page opens; there is no background timer.
- The live endpoint publishes only `id`, `object`, `created`, `owned_by` — no modality or
  route. Known ids therefore keep their curated route (e.g. Claude stays
  `anthropic-messages`), and unknown ids default to `openai-completions` with a warning.
- A previously selected model that disappears from the synced set stays selectable and is
  labelled "(not in the active catalog)".

Network access is scoped in `src-tauri/capabilities/default.json` to
`https://opencode.ai/inference/go/*`. Any new outbound origin needs a capability entry.

## Model routing and auth

Each turn, the resolver maps the modality slot (`models.chat` / `models.vision` /
`models.utility`) to a catalog entry from the active catalog, falling back to the bundled
metadata and finally to the documented default. Routing then follows the catalog's
`endpointStyle`, never a hardcoded per-model list:

| `endpointStyle`      | Route                                                       |
| -------------------- | ----------------------------------------------------------- |
| `openai-completions` | `https://opencode.ai/inference/go/openai/v1`                |
| `anthropic-messages` | `https://opencode.ai/inference/go/anthropic/v1`             |
| `google`, unknown    | warning, then the default chat model via openai-completions |

`opencode.baseUrl` in settings can override the OpenAI-style base URL. Requests carry
`User-Agent: allice/1.0` and an `x-opencode-session` id that is stable for the sidecar's
lifetime. Model ids stay bare (`glm-5.3`, not `opencode-go/glm-5.3`).

Auth is exactly one env var, `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`. When it is unset the provider
factory raises a typed `NoKeyError` **before** any request; the turn turns into a
`reply.error`, the stream stays open, and the supervisor does not restart anything.

## Chat window

Message list (`role="log"`, scrollable), a multiline composer (Enter sends, Shift+Enter adds a
line, IME-safe), and a status chip driven by the transport: `backend: connecting`,
`backend: connected`, `backend: reconnecting`, `backend: error`.

Sending goes through `POST /chat` and the reply is rendered as it streams:

- `reply.start` creates the answer bubble and its footer with the model id that actually
  answered — so a routing fallback is visible instead of hidden;
- `reply.delta` feeds `renderDelta(msgId, text)`, which creates the message on the first chunk,
  then appends text nodes (no HTML parsing, no re-render);
- `reply.done` marks the turn finished and strips a residual trailing `[mood:…]` tag;
- `reply.mood` adds a mood chip (`title` carries the intensity, e.g. `happy (80%)`);
- `reply.error` renders a message bubble with `role="alert"` reading `Reply failed — <detail>`;
- `backend.status` errors appear as a header notice. The chip deliberately keeps **transport**
  state, so a missing key shows the notice and the error bubble while the chip still reads
  `backend: connected`.

Text only — a payload like `<img src=x onerror=...>` renders as escaped text. Conversation
history is the rendered DOM, so it is per-window and not persisted yet.

## Python core

`core/` is a uv-managed package, `allice_core`, started by the Rust supervisor and bound to
`127.0.0.1` on an ephemeral port. The entrypoint prints exactly one `ALICE_PORT=<n>` line on
stdout and sends all logging to stderr, so stdout stays a protocol channel.

```bash
cd core
uv sync
uv run pytest -q
uv run python -m allice_core.main               # prints ALICE_PORT=<n>, then serves
uv run uvicorn allice_core.app:app --port 8765  # manual smoke test: /docs, /health, /events
```

Debugging notes:

- one sidecar is **one** `uv` process plus two `python.exe` entries on Windows (the venv launcher
  and the interpreter it starts), with a single listening socket — process count is not evidence
  of a duplicate;
- the FastAPI app is factory-built (`create_app`), so the bus, settings provider and model
  provider can be replaced in tests; the suite makes no network calls;
- on Windows a deliberately stopped core exits with status 3 (uvicorn re-raises the captured
  `SIGBREAK`). That is a clean shutdown, not a crash: an exit code is never the crash signal, only
  a process that vanished (or stopped answering `/health`) without being asked to stop.

`core/README.md` carries the same IPC surface for the Python side.

## Known limitations

- **Only openai-completions routing is proven live.** `anthropic-messages` is unit-tested but has
  not been exercised against the real gateway, and `google` has no native route: those turns fall
  back to the default chat model with a warning. Because the bundled default vision model is
  Google-style, **vision turns currently use the chat model** regardless of the picker.
- **The sidecar is a dev-mode child, not a bundled binary.** It is launched with `uv run python -m
  allice_core.main`, so `uv` and the Python toolchain must be installed; shipping a self-contained
  sidecar is packaging work.
- **The Models picker → store hop is a human check.** Model switching was proven by editing the
  settings document and observing `/health` and `reply.start` change with no sync step; automation
  did not click the picker.
- **No "stop generating".** A second turn sent mid-stream races the first, and the partial answer
  becomes part of the conversation history.
- **A non-trailing mood tag leaks.** Only the trailing `[mood:<name>:<intensity>]` form is
  stripped, on the server while streaming and again on `reply.done`; a model that puts the tag
  mid-text leaves it visible.
- **First Anthropic-style turn is slow.** That SDK is imported lazily (~4–6 s here), paid once per
  sidecar process.
- **`restarts` counts consecutive failures**, not restarts this session — it resets after every
  healthy connect, so the `restarting (1/3)` detail string is the only trace of an attempt budget.
- **Tray visuals are unreviewed.** Menu actions, hide-to-tray and single-instance were
  driven end-to-end against the release binary; the tooltip and menu labels were captured,
  but a physical icon click and the icon's appearance remain human checks.
- **Catalog metadata is partial.** The live endpoint publishes neither modality nor route:
  modality is advisory, and every synced id carries either a curated or a fallback
  `endpointStyle`.
- **No CSP yet.** `security.csp` is `null` (the official template default); a strict
  policy is deferred to the packaging milestone because a wrong CSP breaks dev HMR
  silently.
- **No installer bundling.** `pnpm tauri build --no-bundle` is the verified path.
- The bundle identifier `com.allice.app` triggers a macOS-only naming warning during
  build; it is noise on Windows.

### Model providers (GR-007)

Each slot (`chat`, `vision`, `utility`) picks a provider in `models.providers` (default
`opencode` — documents written before this change keep working unchanged) and a model id.
Keys are read from `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`, `ALLICE_OPENROUTER_API_KEY`,
`ALLICE_OPENAI_API_KEY`, `ALLICE_ANTHROPIC_API_KEY` or `ALLICE_GEMINI_API_KEY` first, then from
the system keychain (service `Allice`). Ollama and LM Studio need no key. opencode-go,
OpenRouter, OpenAI, Anthropic, Gemini, Ollama and LM Studio answer turns (the reply footer
shows `provider:model` for anything but opencode-go); pick them in Settings → Providers and
Models. `uv run pytest -q -m live` runs real
round trips for each provider whose key is set (it spends tokens). If the keychain is unusable keys
come from the environment only and `PUT /providers/{id}/key` answers `503`.

### Local models (Ollama, LM Studio)

Allice only talks to a local server, it never installs or starts one. Ollama: install it, run
`ollama pull qwen3:4b` (any chat model), and keep `ollama serve` running — the default address
is `http://127.0.0.1:11434` (`providers.ollama.baseUrl` for another machine; a pasted `…/v1` is
fine). LM Studio: load a model and start its local server (default `http://127.0.0.1:1234/v1`).
`GET /providers/<id>/models` lists the installed models and says plainly when the server is not
running. Turns connect within 2 s but wait up to 300 s for an answer, because the first turn
on a cold model loads it into memory.

### macOS port (in progress, PRPs 001 and 006)

The shell compiles, `uv sync` installs the core, and the core answers `/health` on macOS 26
(Apple Silicon). Settings live in `~/Library/Application Support/Allice/` on both sides. The
sidecar runs in its own process group so Quit stops `uv` and `python` together, and it exits on
its own when the shell dies (Ctrl+C on `tauri dev`), through a parent-liveness stdin pipe.

**Voice on macOS.** There is no CUDA, and ctranslate2 has no Metal backend, so Whisper loads
straight on the CPU (`int8`, one thread per performance core). That is the intended path there and
is not reported as degraded. The default size is **`small`** on macOS (`medium` elsewhere).
Measured on an M4 with the es/en fixtures:

|                                | load  | ~3–4 s phrase             |
| ------------------------------ | ----- | ------------------------- |
| whisper `small` int8 (default) | 1.3 s | ~1.6 s                    |
| whisper `medium` int8          | 17 s  | ~5.4 s                    |
| whisper `base` int8            | —     | ~0.5 s                    |
| Kokoro (CPU)                   | 0.8 s | 0.8 s for 3.9 s of speech |

Kokoro stays on the CPU: the CoreML execution provider takes only 884 of 2,138 nodes and is not
faster. Run `uv run python -m allice_core.voice.prefetch` once; on a Mac it fetches `small`.

**Microphone permission.** `src-tauri/Info.plist` carries `NSMicrophoneUsageDescription`, which
the bundler merges into `Allice.app`. Under `tauri dev`, macOS asks on behalf of the terminal.
A blocked microphone delivers exact zeros, not an error, so after 2 s of digital silence
`/voice/status` `detail` points to System Settings → Privacy & Security → Microphone.

Not yet ported: the caret hand-back and the overlay frame strip are no-ops off Windows,
Accessibility is not requested, and there is no signed `.app`.

## Regenerating icons

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/generate-icons.ps1
pnpm tauri icon assets/icon-source.png -o assets/icons
```

`bundle.icon` entries in `tauri.conf.json` are relative to `src-tauri/`
(`../assets/icons/...`); a build fails if they are missing.

## Roadmap

Remaining milestones from `.aiw/global-plan.md` (the skeleton shell and the core sidecar are
done):

1. **Voice loop** — wake word, STT, TTS, barge-in.
2. **Avatar** — VRM overlay, emotions, lip sync, multi-monitor roaming.
3. **Memory** — SQLite + sqlite-vec, fact extraction.
4. **Computer control** — planner/executor, UIA, SendInput, vision grounding.
5. **Skills system & webcam vision**.
6. **Integration, packaging & E2E polish** — includes the bundled sidecar binary and a CSP.

## Conventions

pnpm + Vite + TypeScript (strict) + Vitest + Biome for JS/TS; Cargo with `tauri = "2"`
pinned to the 2.x line; uv + ruff + mypy (strict) + pytest for Python. Settings key paths
(`models.chat`, `opencode.catalog.models`, …), window labels, the `ALICE_PORT=` handshake, the
`allice://sidecar-state` event and the event names in the IPC contract are read by more than one
milestone — change them deliberately, not incidentally.
