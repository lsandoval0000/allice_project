# Allice

Allice is a Windows desktop AI companion. A Tauri 2 shell written in Rust owns the windows, the tray
and the process tree; it spawns and supervises a local Python core sidecar (FastAPI on `127.0.0.1`)
and, once per run, a sandboxed child that executes generated skills. Together they give you a chat
window, a voice loop (speech in and out, no wake word), a Live2D avatar overlay, long-term memory,
web search, computer control behind a confirmation gate, a library of generated skills, and webcam
vision. Chat, vision and memory extraction all go through one model gateway to the opencode-go
subscription; apart from the web searches you allow, nothing leaves the machine.

## Requirements

Only needed to build or run from source — an installed release carries the frozen core:

| Requirement  | Notes                                                                                |
| ------------ | ------------------------------------------------------------------------------------ |
| Windows 10/11 (x64) | The only supported OS.                                                        |
| WebView2     | Ships with Windows 11; install the Evergreen runtime on Windows 10.                   |
| Node + pnpm  | Node 24 with pnpm; pnpm is the only package manager used.                             |
| Rust (MSVC)  | Stable toolchain via rustup, plus VS Build Tools 2022 (MSVC + Windows SDK).           |
| uv + Python 3.13 | `uv` creates and manages the core's venv; `core/.python-version` pins 3.13.      |

### Environment variables

> **IMPORTANT — these are read from the environment of the process that launches Allice.** Nothing is
> prompted for in the UI and nothing is written to a config file: a variable exported in one terminal
> is invisible to an app started from the Start menu.

| Variable                             | Needed   | What it does                                                                                                                                                                                                                                                                                                                          |
| ------------------------------------ | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`  | for chat | Key for the opencode-go model gateway, read from the launching process environment and never stored (`core/allice_core/llm/opencode.py`). Without it the app still starts and connects, the header shows a notice, and every send produces an error bubble instead of a reply.                                                            |
| `EXA_API_KEY`                        | optional | Enables the `web_search` agent tool: `POST https://api.exa.ai/search`, read per call, never stored, never logged (`core/allice_core/websearch.py`). Without it — or with a rejected key, a 429 or a timeout — the search reaches the model as _the web was not searched_ and she answers from what she already knows; she never claims a search that did not happen. |
| `ALLICE_DATA_DIR`                    | optional | Absolute path that relocates the data home (`%APPDATA%\Allice`) for **both** the Rust store and the Python core (`src-tauri/src/settings.rs`, `core/allice_core/paths.py`). Use an absolute path: a relative value resolves against each process's own working directory.                                                             |
| `ALLICE_MODELS_DIR`                  | optional | Test-only override of the speech-weights cache (`core/allice_core/voice/assets.py`); the app's own downloads always use the data home.                                                                                                                                                                                                |

## Installation

### From a GitHub Release

1. Download `Allice_<version>_x64-setup.exe` and `SHA256SUMS.txt` from the newest Release.
2. Run it. The installer is unsigned, so SmartScreen warns on a downloaded copy. It installs per user
   (`installMode: "currentUser"`, `src-tauri/tauri.conf.json`), needs no administrator rights, and
   lands in `%LOCALAPPDATA%\Allice`.
3. First launch opens a wizard: subscription-key status, a microphone test, one camera frame, speech
   weights, the avatar opt-in, the memory switch. Every step is skippable; the `settings.json` it
   writes at the end is what stops it reappearing, and Settings carries **Run setup again**.
4. Uninstall removes the install directory, shortcut and registry key and leaves `%APPDATA%\Allice`
   alone, so models and memory survive a reinstall.

### Run from source

```bash
pnpm install
cd core && uv sync && cd ..   # once, so the first launch is not a cold Python install
pnpm tauri dev                # Vite on 1420 + the shell + a uv-spawned core
```

### Build the release shape

| Command              | What it produces                                                                                                                                                                                                 |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pnpm sidecar:build` | PyInstaller onedir tree at `core/dist-sidecar/allice-core/`, plus the `allice-sandbox.exe` onefile — the frozen core cannot run `_sandbox_entry.py` as a script (`core/allice-core.spec`).                         |
| `pnpm payload:build` | Stages `core/dist-payload/<version>/` with its `manifest.json` for the optional CUDA payload. Manual on purpose: `pnpm bundle` never runs it and CI never has its input.                                          |
| `pnpm bundle`        | `sidecar:build` → `tauri build` → `release:stage`, leaving a git-ignored `release/` with the setup, `payload/1/` and `SHA256SUMS.txt`. Install from the whole folder — the setup never embeds the payload.         |

`pnpm tauri build` on its own produces a shell that resolves `<resource_dir>/sidecar/allice-core.exe`,
so without `sidecar:build` it has nothing to supervise.

## Features

| Feature          | Behaviour                                                                                                                                        |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| Chat             | One streaming reply per send over SSE (`POST /chat`, `GET /events`), with the model that answered named under it.                                |
| Voice            | Push-to-talk hotkey, tray toggle or open-mic VAD → whisper STT → the same chat turn → Kokoro TTS. **No wake word.**                               |
| Avatar           | A separate click-through Live2D window with mood and `tts.rms` lip sync, anchored to one monitor.                                                |
| Memory           | Facts, episodes and `sqlite-vec` similarity search in `allice.db`; recall survives a restart.                                                    |
| Web search       | One agent tool, `web_search(query)`, offered only while `permissions.webSearch` is on and `EXA_API_KEY` is present (`core/allice_core/config.py`). |
| Computer control | "Run as task" (`Ctrl+Enter`) drives windows through UIA under a step budget, with every destructive action parked in a confirm window.           |
| Skills           | A finished task can propose a skill; the trust ladder is `draft → reviewed → trusted`, and accepted code runs in a separate sandboxed child.     |
| Webcam vision    | One-off capture, clips and watch mode, behind their own `permissions.webcam` switch.                                                             |

## Architecture

Three processes in both shapes. The shell, the core, and one sandbox child per skill run — the
packaged build turns the last into a fourth binary, `allice-sandbox.exe`, both declared in
`bundle.resources` (`src-tauri/tauri.conf.json`).

```text
Allice.exe (Tauri 2 shell, Rust)                                   src-tauri/
  ├─ windows: chat, settings, overlay, confirm, wizard             src-tauri/src/windows.rs
  ├─ tray, global hotkey, 1 s polls                                src-tauri/src/tray.rs
  ├─ supervisor: spawn, ALICE_PORT handshake, /health, restarts     src-tauri/src/sidecar.rs
  │    ▼
  ├─ allice-core.exe (frozen Python, FastAPI on 127.0.0.1)         core/allice_core/main.py
  │    ├─ /events (SSE) — one asyncio bus for everything async      core/allice_core/ipc/
  │    ├─ SQLite memory + sqlite-vec                                core/allice_core/memory/
  │    ├─ control loop, UIA, gate, audit                           core/allice_core/control/
  │    └─ skills library, runner, sandbox                           core/allice_core/skills/
  └─ allice-sandbox.exe (one child per skill run, killed with the job)
```

- **Handshake.** The core binds `127.0.0.1:0` and prints exactly one `ALICE_PORT=<n>` line on stdout;
  everything else goes to stderr. The supervisor reads that line, then polls `GET /health` every
  second. A restart hands out a new port, so the frontend re-runs the handshake instead of pinning an
  `EventSource` URL (`src/shared/api.ts`).
- **Lifecycle.** A process that vanishes, or that fails three health probes in a row, is restarted
  with capped backoff (at most 3 consecutive attempts, `MAX_RESTART_ATTEMPTS`). The whole tree lives in
  a Windows job with `KILL_ON_JOB_CLOSE`; an application a task launched breaks away and survives, a
  skill child does not. A second launch forwards to the running instance, and closing chat hides it to
  the tray.
- **Contract.** REST for commands, SSE for everything asynchronous. The complete event set is
  `EVENT_NAMES` in `core/allice_core/ipc/events.py` (21 names); the client drops any name it does not
  know, so a new one needs both sides in one change.

## Settings

The rail is `TABS` in `src/pages/settings/shell.ts`. Every control writes immediately — there is no
Save button — and rolls back with an error toast when the write fails.

| Tab         | What it does                                                                                                                                                                        |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Models      | Chat, vision and utility pickers over the active catalog, plus catalog sync.                                                                                                       |
| Voice       | Voice on/off, trigger mode, push-to-talk binding, device pickers, Kokoro voice, **Prepare speech**, **Redownload speech**, **Add GPU acceleration**.                               |
| Avatar      | The bundled Live2D pack, the monitor she is anchored to, scale and opacity. Visibility belongs to the tray, not to a switch here.                                                  |
| Memory      | The memory switch (on by default), stored facts with forget, episodes, and a rebuild.                                                                                              |
| Skills      | Trust level per skill, the legal ladder actions, and the dry-run reason a blocked skill carries.                                                                                   |
| Permissions | Six switches: computer control, screen capture, webcam, vision grounding, web search, destructive-always-confirm (`src/shared/settings.ts`).                                       |
| Diagnostics | `GET /diagnostics` rendered: sidecar identity, feature states, model slots, a live `nvidia-smi` probe, the newest 50 errors, **Copy diagnostics**, **Start Allice when I sign in**. |

## Data home

Everything durable lives in one directory — `%APPDATA%\Allice` unless `ALLICE_DATA_DIR` overrides it.

| Path                              | Contents                                                                                 |
| --------------------------------- | ---------------------------------------------------------------------------------------- |
| `settings.json`                   | The whole settings document; an unparseable one is moved aside to `settings.json.<millis>.corrupt`. |
| `allice.db`                       | Memory: messages, facts, episodes, vectors, the skill trust table.                        |
| `models/`                         | whisper weights and the Kokoro graph/voices.                                              |
| `payload/cuda/<version>/`         | The downloadable CUDA runtime.                                                            |
| `skills/`                         | One folder per accepted skill.                                                            |
| `proposals/`                      | Generated-but-unaccepted candidates, never scanned as a library.                           |
| `clips/`                          | Recorded webcam clips.                                                                    |
| `audit.jsonl`                     | Two rows per control step: the gate decision and the planner outcome.                      |
| `proposal-failures.jsonl`         | One row per proposal attempt that produced nothing, with the reason.                       |

## Safety model

Three layers, deliberately unequal:

1. **The permission switches** decide what a feature may attempt. Computer control gates _actions_,
   the webcam has its own switch, and `destructiveAlwaysConfirm` makes irreversible actions ask
   regardless of trust level.
2. **The control gate** is the human decision point. Every gated action parks in the Python gate until
   a person answers in the `confirm` window; the first answer wins, an unanswered one expires after 90 s,
   and both the decision and the outcome are written to `audit.jsonl`.
3. **The skill sandbox** is the isolation for generated code, and it is an in-process control, not a
   kernel boundary (`core/allice_core/skills/_sandbox_entry.py`). It runs an import hook that refuses
   `subprocess`, `socket`, `ctypes`, `_winapi`, `sqlite3` and the destructive `os` surface, plus an
   audit hook that refuses writes outside the workspace and the skill's declared `allowed_paths`; the
   child dies with the job object. What it does not do is contain code that reaches below Python, and a
   skill still runs with your own file permissions — the real boundary remains the trust ladder and
   mandatory review.

## Release process

Shipping is automated; merging the PR that bumps the version is the whole act.

The version lives in one place: `package.json`. `pnpm version:patch` (or `version:minor` /
`version:major`) runs `pnpm version <bump> --no-git-tag-version` — no commit and no tag, because
`tag-on-merge.yml` below owns tagging — and then `pnpm version:sync` stamps that literal into the five
copies: `src-tauri/tauri.conf.json`, `src-tauri/Cargo.toml`, the `allice` entry of
`src-tauri/Cargo.lock`, `core/pyproject.toml` and `core/allice_core/__init__.py`. Nothing hand-edits a
second manifest; `pnpm version:check` names every copy that drifted and exits non-zero. The stamps are
line-targeted, so the comments in `Cargo.toml`/`pyproject.toml` are untouched, and
`core/allice_core/voice/payload.py`'s `PAYLOAD_VERSION` is deliberately independent of it (the GPU
payload has its own `payload-<version>` tag) — the sync never reads or writes that file.

- `.github/workflows/tag-on-merge.yml` reads the merged version, refuses when `package.json`,
  `core/pyproject.toml`, `src-tauri/tauri.conf.json` and `core/allice_core/__init__.py` disagree or the
  tag already exists, then pushes `v<version>` and dispatches `.github/workflows/release.yml` at that
  ref — a tag pushed by a workflow's own token would not fire the workflow itself. Its refusal names
  `pnpm version:sync` as the fix. A merge that bumps nothing publishes nothing, because `release/` is
  git-ignored.
- `release.yml` refuses a tag that already has a Release (only a parsed `HTTP 404` continues), builds on
  `windows-latest` with `pnpm sidecar:build` → `pnpm tauri build` (never `release:stage`, which needs
  the payload manifest CI does not have), and publishes the setup, the same exe zipped, and
  `SHA256SUMS.txt` — every action pinned to a commit SHA. It applies the same four-manifest guard the
  tag workflow does, so a tag it would refuse is never created.
- The manual fallback is unchanged: `git tag -a v<version>` then `git push origin v<version>`, which
  fires the tag-push trigger.
- The GPU payload is **not** an installer asset — `makensis` cannot carry it. It has a Release of its
  own, tagged `payload-<version>` (`payload-1` today), published by `pnpm payload:publish`, and an
  installed app fetches it from there on Settings → Voice → **Add GPU acceleration**.

## Development

| Layer                     | Command                                                                   |
| ------------------------- | ------------------------------------------------------------------------- |
| JS/TS lint + format       | `pnpm biome check .`                                                      |
| TS types                  | `pnpm exec tsc --noEmit`                                                  |
| TS tests                  | `pnpm test`                                                               |
| Rust format / lint        | `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings`          |
| Rust tests                | `cd src-tauri && cargo test`                                              |
| Python lint / types       | `cd core && uv run ruff check .`, `cd core && uv run mypy .`              |
| Python tests              | `cd core && uv run pytest -q`                                             |
| Live UIA / models / journey | `uv run pytest -q -m notepad`, `-m gpu`, `-m e2e` (inside `core/`)      |

`addopts` excludes `gpu`, `embedding`, `live`, `notepad` and `e2e` (`core/pyproject.toml`), so the
default Python gate needs no GPU, no weights, no desktop session and no network. Frontend is pnpm +
Vite + TypeScript (strict) + Vitest + Biome; Rust is Cargo with `tauri = "2"`; Python is uv + ruff +
mypy (strict) + pytest.

A few strings are contracts read by more than one process: the `ALICE_PORT=` handshake, the
`allice://sidecar-state` event, every name in `EVENT_NAMES`, window labels, the settings key paths
(`models.chat`, `voice.*`, `permissions.*`, …), the data-home file names and the audit vocabulary.
Change them deliberately, with both sides in one commit.

Verifying an installed build is the [e2e runbook](docs/e2e-runbook.md): five live scenarios, with the
evidence each step leaves.

## Known limitations

- **The installer is unsigned.** SmartScreen warns on a downloaded copy; that is accepted for personal
  use.
- **TTS runs on the CPU in the shipped shape**, because the installer carries no CUDA ONNX provider
  (`core/allice-core.spec`); `/voice/status` says so. **Add GPU acceleration** installs the payload and
  shortens it, and the packaged voice sample still missed its latency gate on the reference machine.
- **No wake word.** Entry is push-to-talk, the tray item, or open-mic VAD — by design, and worth
  repeating because it is the most common assumption about this kind of app.
- **CI builds installers but runs no gates.** Neither workflow runs a test or a lint, so a green
  Dependabot PR still means nothing until someone runs the table above and pastes the transcript.
- **No CSP yet.** `security.csp` is `null` in `tauri.conf.json`.
- **No "stop generating" for a chat turn.** Voice turns and tasks can be cancelled
  (`POST /voice/cancel`, `POST /control/tasks/{id}/cancel`); a second chat message sent mid-stream
  races the first.
- **A task is bounded by charges, not by calls.** Read-only calls, denials and errored calls are free,
  so free reads are unmetered and one run can spend its actions before finishing what it started.
- **The Diagnostics error list is memory-only** — an in-memory ring of the newest 200 warnings and
  errors, so closing Allice forgets it and a crash leaves nothing to read.
