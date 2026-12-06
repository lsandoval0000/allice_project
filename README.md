# Allice

A Windows desktop AI companion: a Tauri 2 shell (Rust) that supervises a local Python core, plus a
separate child process that runs generated skills. You get a chat window, a voice loop with an avatar
overlay, long-term memory, computer control behind a confirmation gate, a skill library, and webcam
vision — all talking to the opencode-go subscription through one model gateway.

**Status: 0.1.1 is built and installed, and `pnpm bundle` stages it into `release/`
(`Allice_0.1.1_x64-setup.exe`, 159 829 324 B, sha256
`2f55428e7dc0195bd294c6ec16a5774d5bf91d88a6a93ab69464a704dde4ce15`); measured 2026-10-31, the
installer ran guided and `GET /health` reports `version:"0.1.1"`, while `v0.1.0` remains tagged on
`b70fd93`, and 0.1.1 is tagged `v0.1.1` on `a4911ef`, the commit that carries this README.**
This README describes the tree as it is on 2026-10-30, not the plan that produced it. Every
behavioural claim below is traceable to a file in this repository (paths are cited inline) or to a
dated measurement taken on the reference machine. Numbers that can drift
(artifact hashes, gate counts, latency) are presented as measurements of a specific build, never as
promises.

## What ships

| Piece       | What it is                                                                                                                                                  | Where                                                |
| ----------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------- |
| Shell       | `allice.exe`, a Tauri 2 window + tray application, Rust                                                                                                     | `src-tauri/`                                         |
| Core        | `sidecar\allice-core.exe`, a frozen (PyInstaller onedir) Python 3.13 FastAPI server on `127.0.0.1`                                                          | `core/`                                              |
| Skill child | `allice-sandbox.exe`, a stdlib-only onefile interpreter launched per skill run                                                                              | `core/allice_core/skills/_sandbox_entry.py`          |
| Installer   | `Allice_0.1.1_x64-setup.exe` — 159 829 324 B, sha256 `2f55428e7dc0195bd294c6ec16a5774d5bf91d88a6a93ab69464a704dde4ce15` (NSIS, `currentUser`, no elevation) | `release/`, beside `payload/1/` and `SHA256SUMS.txt` |

Three processes run in both shapes: the shell, the core, and one skill child per run. Packaging changes
how the last two exist — the core becomes the onedir tree `sidecar\allice-core.exe` (1 047 files /
0.43 GB, copied by `bundle.resources`; `src-tauri/tauri.conf.json`), and the skill child becomes a
**fourth executable**, `allice-sandbox.exe`, a stdlib-only onefile binary that exists because the
frozen `allice-core.exe` cannot run `_sandbox_entry.py` as a script (`core/allice-core.spec`,
`core/allice_core/skills/sandbox.py`). The VAD graph ships beside them as `assets/vad`. The
whisper/Kokoro speech weights and the CUDA payload are **downloaded on the user's action** into
`%APPDATA%\Allice`, never bundled.

## Install and first run

The installer is unsigned: SmartScreen warns on a downloaded copy. A locally built setup carries no
Mark-of-the-Web, and installing needs no administrator rights (`installMode: "currentUser"`,
`src-tauri/tauri.conf.json`), so the files land in `%LOCALAPPDATA%\Allice` (1 050 files on the
2026-10-30 build). The registry entry and Start-menu shortcut are per-user.

```powershell
# Measure the artifact you are about to install — a rebuild changes both numbers.
# `pnpm bundle` stages it into `release\`, beside `payload\1\` and `SHA256SUMS.txt`;
# the reference point below is the 8.6b build's measurement, not a target.
$setup = "release\Allice_0.1.1_x64-setup.exe"
Get-Item $setup | Select-Object Length, LastWriteTime
(Get-FileHash $setup -Algorithm SHA256).Hash
```

Reference point (2026-10-30 16:01): **159 833 973 B**, sha256
`19A0098A6675E8A8A93FC0FBE981C29BE3B3399406DE7CF2A085583FA4AA57EF`. An earlier build of the same
version measured 159 797 690 B / `609D9C26…4C8AA1EC`; record the sha256 of the artifact **you**
installed.

**First run.** With no `settings.json`, the shell opens the `wizard` window before chat is usable
(`src-tauri/src/main.rs` setup block; `src-tauri/src/windows.rs`). The chat window is hidden behind
it until setup finishes.

| Step             | What it does                                                                                                                                         | Route it calls                              |
| ---------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------- |
| Welcome          | Says what setup will ask for; nothing else                                                                                                           | —                                           |
| Subscription key | Shows whether a key is present in the launching process, with the PowerShell line to set one and a Re-check. **The key is never typed into the app** | `key_status` (Rust)                         |
| Microphone       | Lists the real input devices, plays one test sample                                                                                                  | `GET /audio/devices`, `POST /voice/preview` |
| Camera           | Takes one frame and shows the sidecar's own refusal when the switch is off                                                                           | `POST /vision/capture`                      |
| Prepare speech   | Downloads the whisper and Kokoro weights, with per-family state                                                                                      | `POST/GET /voice/prefetch`                  |
| Avatar           | Opt-in for the bundled Live2D pack; default off, skippable                                                                                           | —                                           |
| Memory           | Explanation and switch; on by default                                                                                                                | —                                           |
| Finish           | Writes `settings.json` — which is exactly what stops setup reappearing                                                                               | `tauri-plugin-store`                        |

Every step is skippable and leaves a sane default. Setup is not a one-shot trap: the settings footer
carries **Run setup again** (`src/pages/settings/shell.ts`). Because the chat page's own bootstrap
creates a default document on its first load, an abandoned setup does not reopen by itself — the
footer is the way back in (`src/main.ts`).

**Uninstall** removes the install directory, the Start-menu shortcut and the uninstall registry key,
and leaves `%APPDATA%\Allice` byte-identical — measured 2026-10-30: 49 files / 4 540 029 571 B,
0 differing lines in a full path|size|sha256 manifest before and after. Models and the CUDA payload
survive a reinstall, and a reinstalled app reads `cuda:"done"` instead of downloading again.

## Run it from source

| Requirement | Verified on this repo   | Notes                                          |
| ----------- | ----------------------- | ---------------------------------------------- |
| Windows     | 10 Pro 22H2 (19045)     | 10 or 11                                       |
| WebView2    | 155.0.4283.62           | Ships with Windows 11; install on Windows 10   |
| Node + pnpm | v24.18.1, pnpm 12.4.2  | pnpm is the only package manager used          |
| Rust        | 1.98.1 stable, MSVC     | Needs VS Build Tools 2022 (MSVC + Windows SDK) |
| uv          | 0.13.1, CPython 3.13.16 | `core/.python-version` pins 3.13               |

```bash
pnpm install
cd core && uv sync && cd ..     # once, so the first launch is not a cold Python install
pnpm tauri dev                  # Vite on 1420 + the shell + a uv-spawned core
```

The release shape is built in three steps, each of which you can run alone:

```bash
pnpm sidecar:build   # PyInstaller onedir tree at core/dist-sidecar/allice-core/ (+ allice-sandbox.exe)
pnpm payload:build   # separate prerequisite on a build machine, never run by `bundle`: stages core/dist-payload/<version>/ with manifest.json
pnpm bundle          # `sidecar:build` -> `tauri build` -> `release:stage`; leaves release/ (setup + payload/1/ + SHA256SUMS.txt)
```

`pnpm bundle` ends in `pnpm release:stage` (`scripts/stage-release.ps1`), which copies — never moves —
what the build produced into a git-ignored `release/` at the project root: the setup
(`Allice_0.1.1_x64-setup.exe`), `payload/1/` (22 payload files plus `manifest.json`) and
`SHA256SUMS.txt` (24 lines: the setup, the manifest and all 22 payload files). The finish page offers
GPU acceleration only when `payload\1\manifest.json` sits beside the setup, so install from the whole
folder — the setup never embeds the payload. The staging step never builds that 2.47 GB payload
(`pnpm payload:build` does), and it refuses by name when the setup or
`core/dist-payload/1/manifest.json` is missing. The bundler's own copy stays under
`src-tauri/target/release/bundle/nsis/`.

`pnpm tauri build` alone produces `src-tauri/target/release/allice.exe`, but the packaged spawn
resolves `<resource_dir>/sidecar/allice-core.exe`, so a shell built without `sidecar:build` has
nothing to supervise.

The subscription key is read from the **launching** process environment and is never stored:

```powershell
$env:ALLICE_OPEN_CODE_SUBSCRIPTION_KEY = "..."   # then launch Allice
```

Without it the app still starts and connects: the header shows a notice, each send produces an error
bubble instead of a reply, and `/diagnostics` reports the endpoint state.

## Cutting a release

The shipped path is automated: merge the PR that bumps the version and stop there —
`.github/workflows/tag-on-merge.yml` creates the `v<version>` tag on the merge commit and starts
`.github/workflows/release.yml`, which builds and publishes it. A merge that bumps nothing publishes
nothing — `release/` is git-ignored, so no shippable file exists until CI builds one.

When the merge workflow cannot run — a fork PR gets a read-only token, and pushing the tag needs
`contents: write` — the fallback is unchanged: push the tag by hand and the tag-push trigger fires.

```bash
git tag -a v0.1.1 -m "Allice 0.1.1"   # fallback only: the version the three manifests already carry
git push origin v0.1.1
```

1. **Duplicate-release refusal, before any build.** One `gh api …/releases/tags/<tag>` call: only a
   parsed `HTTP 404` continues. `200` — or any status that cannot be parsed — stops the run, because
   a second publish would silently replace the bytes people already downloaded. Recovery after a
   publish that failed mid-upload is manual: `gh release delete <tag> --cleanup-tag`, then re-run.
2. **Version guard.** The tag's version must equal `src-tauri/tauri.conf.json`, `package.json` and
   `core/pyproject.toml`; `src-tauri/Cargo.toml` is not read by this check.
3. **Build** (`windows-latest`, Node 24 + pnpm 12, Rust stable, Python 3.13 + uv):
   `pnpm install --frozen-lockfile`, `pnpm sidecar:build`, `pnpm tauri build` — the first two steps of
   `pnpm bundle`, without `release:stage` (that step needs the payload manifest, which CI never has).
4. **Package.** The bundler's `Allice_<version>_x64-setup.exe`, resolved by name from
   `src-tauri/target/release/bundle/nsis/` (never globbed), its lowercase SHA-256 in `SHA256SUMS.txt`,
   and the same exe zipped — all in the runner's temp dir, uploaded as a 7-day workflow artifact so a
   failed publish does not discard the build.
5. **Publish.** A GitHub Release `<productName> <version>` carrying the exe, the zip and
   `SHA256SUMS.txt`, with the SHA-256 in its body. Every action is pinned to a full commit SHA.

The GPU payload is **not** part of the installer release: it is 2.47 GB that `makensis` cannot carry,
so `pnpm payload:build` never runs in CI and the setup never embeds it. With no `payload/` folder
beside the setup the finish page reports GPU acceleration unavailable, and the installed app fetches
the payload later, on the **Add GPU acceleration** button (Settings > Voice).

The payload has a Release of its own, tagged `payload-<version>` (`payload-1` today,
`https://github.com/lsandoval0000/allice_project/releases/tag/payload-1`): `manifest.json` plus one
flat asset per entry, because Release assets carry no directory layout. Publishing it is
`pnpm payload:publish` (`scripts/publish-payload.ps1`), which verifies the staged tree against its
own manifest and refuses to overwrite an existing `payload-<version>` tag. When a local `payload/`
folder is absent the app downloads from that Release, saying so: the detail line names the manifest
that was not there and the URL the bytes come from, and every file is checked against the
manifest's size and sha256 before it is moved into place.

`docs/release-checklist.md` is the manual checklist that preceded this workflow, with the 0.1.0 run's
evidence; the workflow does not run the gates it describes.

## The three processes

```text
Allice.exe (Tauri 2 shell, Rust)                    src-tauri/
  ├─ windows: chat, settings, overlay, confirm, wizard        src-tauri/src/windows.rs
  ├─ tray + global hotkey + 1 s polls                         src-tauri/src/tray.rs, triggers.rs
  ├─ supervisor: spawn, ALICE_PORT handshake, health, restarts src-tauri/src/sidecar.rs
  │    ▼
  ├─ sidecar\allice-core.exe (frozen Python, FastAPI on 127.0.0.1)   core/allice_core/main.py
  │    ├─ /events (SSE) ← one asyncio bus for everything asynchronous core/allice_core/ipc/
  │    ├─ SQLite memory + sqlite-vec                          core/allice_core/memory/
  │    ├─ control loop, UIA, gate, audit                      core/allice_core/control/
  │    └─ skills library + runner + sandbox                   core/allice_core/skills/
  │         ▼
  └─ allice-sandbox.exe (one child per skill run, job-object killed)  skills/sandbox.py
```

- **Handshake.** The core binds `127.0.0.1:0` and prints exactly one `ALICE_PORT=<n>` line on
  stdout; everything else goes to stderr. The supervisor reads that line and then polls
  `GET /health` every second. `CONNECT_CEILING` is 20 s (`src-tauri/src/sidecar.rs`).
- **Restarts.** A process that vanishes, or that fails three consecutive health probes, is restarted
  with capped backoff, at most **3 consecutive attempts** (`MAX_RESTART_ATTEMPTS`); the counter resets
  after a healthy connect. A restart hands out a **new** port, which is why the frontend re-runs the
  whole handshake instead of pinning an `EventSource` URL (`src/shared/api.ts`).
- **Dev vs packaged spawn.** In a debug build the supervisor runs `uv run python -m allice_core.main`
  in `core/`; in a release build it runs the resource `sidecar/allice-core.exe` with
  `ALLICE_ASSETS_DIR=<resource_dir>/assets` and `ALLICE_PAYLOAD_SOURCE` (inherited when set and
  non-empty, else `<resource_dir>/payload`). Both are pinned by source tests.
- **Job object.** The whole tree is created in a Windows job with
  `KILL_ON_JOB_CLOSE | BREAKAWAY_OK`. Only one call site asks to leave the job —
  `control/apps.py::_spawn` with `CREATE_BREAKAWAY_FROM_JOB` — so an application a task launched
  survives a sidecar restart while skill children still die with the job.
- **Single instance.** A second launch forwards to the running instance and re-focuses chat
  (`tauri-plugin-single-instance`). Closing chat (X) hides it to the tray; the process keeps running.

## Settings — seven tabs

The rail is `TABS` in `src/pages/settings/shell.ts`; every tab is functional. All controls write
immediately (no Save button) and roll back with an error toast when the write fails.

| Tab             | What it does                                                                                                                                                                                                                                        |
| --------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Models**      | Three per-modality pickers (chat, vision, utility) over the active catalog, plus catalog sync and auto-sync. A stale selection stays visible and labelled.                                                                                          |
| **Voice**       | Voice on/off, trigger mode, the push-to-talk binding, input/output device pickers, the Kokoro voice, **Prepare speech** (whisper + Kokoro download), **Redownload speech** (the same with `force`) and **Add GPU acceleration** (the CUDA payload). |
| **Avatar**      | The bundled Live2D pack, the monitor she is anchored to, scale and opacity. Visibility belongs to the tray, not to a switch here.                                                                                                                   |
| **Memory**      | What she remembers: the switch (on by default), the stored facts with forget, plus episodes and a rebuild.                                                                                                                                          |
| **Skills**      | The library: trust level per skill, the legal ladder actions, and the dry-run reason a blocked skill carries.                                                                                                                                       |
| **Permissions** | Six switches — computer control, screen capture, webcam, vision grounding, web search, destructive-always-confirm — each with what it covers and what it deliberately does not change.                                                              |
| **Diagnostics** | `GET /diagnostics` rendered: sidecar identity, the four feature states, model slots, a live `nvidia-smi` probe, the last endpoint check, the newest 50 errors with a level filter, **Copy diagnostics**, and **Start Allice when I sign in**.       |

The footer shows the resolved `settings.json` path and whether it is writable, plus **Run setup
again**.

## Data home

Everything durable lives in one directory — `%APPDATA%\Allice` by default:

| Path                              | Contents                                                                  | Written by                                                 |
| --------------------------------- | ------------------------------------------------------------------------- | ---------------------------------------------------------- |
| `settings.json`                   | The whole settings document                                               | `tauri-plugin-store`, path resolved by `settings_snapshot` |
| `settings.json.<millis>.corrupt`  | A document that could not be parsed, moved aside and never overwritten    | `src-tauri/src/settings.rs`                                |
| `allice.db`                       | Memory: messages, facts, episodes, vectors, the skill trust table         | `core/allice_core/memory/`                                 |
| `models/`                         | whisper weights and Kokoro graph/voices                                   | `POST /voice/prefetch`                                     |
| `payload/cuda/<version>/nvidia/…` | The CUDA runtime the downloadable payload installs                        | `core/allice_core/voice/payload.py`                        |
| `skills/`                         | One folder per accepted skill                                             | `core/allice_core/skills/`                                 |
| `proposals/`                      | Generated-but-unaccepted candidates (sibling of `skills/`, never scanned) | `core/allice_core/skills/proposer.py`                      |
| `clips/`                          | Recorded webcam clips                                                     | `core/allice_core/vision/webcam.py`                        |
| `audit.jsonl`                     | Two rows per control step: the gate decision and the planner outcome      | `core/allice_core/control/audit.py`                        |
| `proposal-failures.jsonl`         | One row per proposal attempt that produced nothing, with the reason       | `core/allice_core/skills/proposer.py`                      |

`ALLICE_DATA_DIR` overrides the home for **both** the Rust store and Python
(`settings::data_home_in`, `paths.data_dir`). Use an **absolute** path: a relative value resolves
against each process's own working directory, so the two can disagree. Rust treats a whitespace-only
value as unset, Python treats it as set — the divergence is documented in
`core/allice_core/paths.py` rather than hidden. The release spawn sets the variable for neither
process, which is what keeps an installed run on the default home.

## IPC contract

Two channels, one rule: **REST for commands, SSE for everything asynchronous.**

### HTTP (core, `127.0.0.1` only)

| Area    | Routes                                                                                                                                                                                             |
| ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| System  | `GET /health`, `GET /events`, `GET /diagnostics`, `POST /diagnostics/endpoint`                                                                                                                     |
| Chat    | `POST /chat`                                                                                                                                                                                       |
| Voice   | `GET /audio/devices`, `GET /voice/status`, `GET /voice/voices`, `GET /voice/latency`, `POST /voice/preview`, `POST /voice/listen`, `POST /voice/cancel`, `GET/POST /voice/prefetch`                |
| Memory  | `GET /memory/status`, `GET /memory/search`, `GET /memory/facts`, `GET /memory/episodes`, `POST /memory/facts/{id}`, `POST /memory/facts/{id}/forget`, `POST /memory/reset`, `POST /memory/rebuild` |
| Control | `GET /control/status`, `POST /control/tasks`, `POST /control/tasks/{id}/cancel`, `GET /control/pending`, `POST /control/requests/{id}`                                                             |
| Skills  | `GET /skills`, `POST /skills/{name}/trust`, `POST /skills/{name}/rearm`, `POST /skills/reveal`, `POST /skills/{name}/run`, `GET /skills/proposals`, `POST /skills/proposals/{id}`                  |
| Vision  | `POST /vision/capture`, `POST /vision/clip`, `POST /vision/watch`, `POST /vision/watch/stop`, `GET /vision/status`                                                                                 |

`GET /events` frames are `event: <name>` plus one JSON `data:` line carrying the same `"event"`
name, with `: keep-alive` comments every 15 s. The complete set is `EVENT_NAMES` in
`core/allice_core/ipc/events.py` — **21 names**, all of which the frontend's allow-list accepts:

| Name                                                      | Payload                                                |
| --------------------------------------------------------- | ------------------------------------------------------ |
| `reply.start`                                             | `{turnId, model}` — the bare id that actually answered |
| `reply.delta`                                             | `{turnId, text}` — never contains the mood tag         |
| `reply.done`                                              | `{turnId}`                                             |
| `reply.mood`                                              | `{turnId, mood, intensity}`                            |
| `reply.error`                                             | `{turnId, detail}` — redacted                          |
| `backend.status`                                          | `{state: loading \| ready \| error, detail}`           |
| `backend.latency`                                         | one measured turn (`{status, metrics, …}`)             |
| `transcript.partial` / `transcript.final`                 | `{turnId?, text}`                                      |
| `tts.start` / `tts.chunk` / `tts.end` / `tts.rms`         | playback lifecycle and level                           |
| `voice.state`                                             | `{state: idle \| listening \| thinking \| speaking}`   |
| `permission.request` / `permission.resolved`              | the confirmation surface's own pair                    |
| `task.started` / `task.step` / `task.done` / `task.error` | control-task progress                                  |
| `skill.proposal`                                          | a candidate skill is ready for review                  |

`voice.state` and `reply.*` are published by the voice loop and the agent on the same bus, so one
stream carries every feature. Unknown names are dropped by the client — a new name needs both sides
in one change (`src/shared/api.ts`).

### Shell commands (`invoke`)

`get_sidecar_port`, `sidecar_status`, `settings_snapshot`, `settings_quarantine`, `avatar_config`,
`key_status`, `show_settings`, `show_overlay`, `show_confirm`, `show_wizard`, `finish_wizard`,
`autostart_get`, `autostart_set`, `apply_voice_hotkey` (`src-tauri/src/main.rs`).

The shell also emits two of its own events: `allice://sidecar-state`
(`{state, port, restarts, detail}`) and `allice://avatar-config`.

## How each feature behaves

### Voice

- **Entry points:** the global push-to-talk hotkey (`Ctrl+Shift+Space` by default,
  `src-tauri/src/triggers.rs`), the tray **Listening** item, and open-mic VAD. **There is no wake
  word** — the name is never a trigger, and no shipped string claims one.
- **Weights:** **Prepare speech** posts `POST /voice/prefetch` with the `whisper` and `kokoro`
  families and writes them under `%APPDATA%\Allice\models`. Nothing downloads automatically at boot
  or on a settings change. **Redownload speech** posts the same families with `force: true` — the
  repair switch an installed app has, since it ships no uv and no Python for the CLI's `--force`.
  A family the job has not reached yet reports `queued` (not `idle`), a zero-byte or truncated
  weights file reads as missing rather than installed, and a forced rewrite is picked up by the
  running voice loop through the assets signature (no relaunch needed for the speech side).
- **GPU:** **Add GPU acceleration** installs the CUDA payload into
  `%APPDATA%\Allice\payload\cuda\<version>` and needs a relaunch. Without it, whisper runs
  `cpu/int8` and `/voice/status` says so — the detail is
  `whisper medium int8 on cpu (CPU fallback: degraded)` (`core/allice_core/voice/stt.py`). That is a
  working degraded mode, not an error.
- **Echo and barge-in:** a `speech_start` that arrives while she is speaking is held, not applied,
  until the utterance has outlasted `BARGE_IN_MIN_VOICED_MS = 240` on the driver's own clock; a
  shorter blip is dropped when it closes (`core/allice_core/voice/loop.py`). That is what stops her
  own TTS from starting a turn. An utterance that captured no voiced frames ends `idle` without
  running a turn.
- **Latency is measured, not promised:** `/voice/latency` keeps the newest 50 turns with
  `pipeline_ms = total_ms − llm_first_ms`. See _Known limitations_ for the shipped build's numbers.
- **What she says is not what the chat shows:** the spoken sentence is sanitised before it reaches
  Kokoro, so a link is never read aloud — a bare `http(s)://` or `www.` URL is dropped, and a
  markdown `[label](url)` keeps only its label — and an emoji is never spelled out: the
  smiling/laughter family is said as "hahaha", crying as "aww" and surprise as "wow", while every
  other emoji (skin-tone modifiers, ZWJ sequences and variation selectors included) is dropped
  (`_sanitise`, `core/allice_core/voice/tts.py`). The chat window still shows the full reply, URLs
  and emojis included.

### Avatar

Live2D Cubism, driven through pixi.js (`@jannchie/pixi-live2d-display`), using the standard
parameter set for mood, lip sync and idle sway (`src/pages/overlay/`). The bundled pack is
`public/models/allice/`, embedded by Vite. The overlay is a separate click-through window, anchored
**bottom-right of one monitor's work area**, with a constant **360 × 520 physical** footprint
(`src/pages/overlay/monitor-placement.ts`); the monitor is chosen in Settings → Avatar. There is no
VRM model, no roaming between monitors, and no idle fade (`src/pages/overlay/avatar-config.ts`), and
her position is never persisted — only the monitor, scale and opacity are.

Lip sync rides `tts.rms` at ~20 Hz, one frame per played 50 ms block — **silence included**: the
synthesis gaps between sentences meter as 0.0 frames, so the mouth's input clock never stalls
mid-turn, and one late frame holds its last target until the 250 ms silence deadline instead of
easing shut. A drag of the window (its HTML drag region or the tray's **Drag avatar**) ends on
movement going quiet: the frame the OS repaints during the move loop is stripped once on the main
thread, the tray's eight-second click-through restore waits for the drag to end rather than
flipping the cursor flags mid-move, and inside the webview the composite is re-presented
(`composite-restore.ts`: pixi's transparent background, the raw GL clear colour and one forced
render, on `Moved` settling and on a restored WebGL context) — the repair for the solid box a
move loop can leave behind her while she keeps drawing. The last artifact layer was the overlay's
own geometry: with Tauri's `shadow` flag on (its default), tao's `WM_NCCALCSIZE` insets the
client by the DWM frame margins and leaves an 8 px rim around the webview that no repair layer
covers — the OS move loop repaints that rim opaque, and it survives every style and composite fix
(measured with `scripts/overlay-border-probe.ps1`: window rect 376x528 against webview content
360x520). The overlay is built `shadow(false)`, so tao returns the true borderless result
(client == window) and the rim does not exist to be painted. One ghost remained: tao rewrites
both style words on every flag change and not every rewrite has a strip behind it, which is the
"sometimes a title bar appears" band — the overlay's move watcher therefore doubles as a caption
watchdog, reading the live style words every 50 ms tick and stripping whatever caption bits
returned, so the band clears itself instead of waiting for the next drag.

### Memory

On by default (`memory.enabled: true`). Storage is SQLite in `allice.db` plus `sqlite-vec` for
similarity search, with 384-dimension vectors from `BAAI/bge-small-en-v1.5` through `fastembed`
(`core/allice_core/memory/embedder.py`). Facts are extracted on the **utility** slot by one bounded
call and written **in the conversation's language** — the language is stated in the instructions and
in the prompt, and a batch that comes back in another language is re-asked once rather than
filtered (`core/allice_core/memory/extractor.py`). Recall survives a restart: same ids, same text,
same `createdAt` after a tray Quit and relaunch (measured 2026-10-30).

### Web search

A chat turn's agent gets one tool, `web_search(query)`, and the model decides when the answer
needs current information — a release, a price, a schedule (`core/allice_core/agent.py`). The
query leaves from the Python core, never from the skills sandbox: `POST https://api.exa.ai/search`
with `Authorization: Bearer $EXA_API_KEY`, five results, a 15 s bound
(`core/allice_core/websearch.py`).

**`EXA_API_KEY` is the only requirement.** With no key, a rejected key, a 429, a timeout or a body
that is not Exa's answer, the search reaches the model as _the web was not searched_ and she answers
from what she already knows — she never claims a search that did not happen, and a reply a search
did inform cites the URLs it used.

**The switch is on by default** and lives in Settings → Permissions
(`src/pages/settings/tabs/permissions.ts`); it is read on every turn, so turning it off applies to
your next message. With it off no tool is declared at all, so no query reaches the provider. The
field is `permissions.webSearch` in `src/shared/settings.ts` and
`PermissionSettings.web_search` in `core/allice_core/config.py`.

### Computer control

- **Starting a task** is the composer's **Run as task** action, or `Ctrl+Enter`: the same text is
  posted to `POST /control/tasks` instead of `/chat`, and the task panel renders the steps
  (`src/pages/chat/chat.ts`, `taskPanel.ts`).
- **Budgets:** at most `MAX_TASK_STEPS = 12` charged actions, `MAX_TASK_REFUSALS = 6` and
  `MAX_TASK_ERRORS = 6` (`core/allice_core/control/planner.py`). Read-only calls, denials and errored
  calls are **free** — they do not consume a step.
- **Confirmation:** a destructive or irreversible action parks in the gate and raises the focused
  `confirm` window (560 × 320, fixed). **Deny** leaves the target byte-identical — verified live on
  a 17-byte file, sha256 and mtime unchanged. An unanswered confirmation expires after
  `CONFIRM_TIMEOUT_SECONDS = 90` and is audited `decision:"timeout"` with a sentence saying no
  answer arrived. The run bound is 120 s, so the person's reading time is never charged to the skill.
- **Windows are addressed by identity:** `title:`, `pid:`, `class:` and `exe:` prefixes, plus bare
  text (exact before substring). `uia.list_windows` renders one `title (class, pid N)` line per
  window in Z-order with a **1 500-character** budget and `(+N more)` when it bites; a miss returns
  `data.targetMissing` plus up to 8 `{title, pid, class}` candidates and quotes them in its detail
  (`core/allice_core/control/uia.py`, `planner.py`).
- **Audit:** every step writes **two** rows to `audit.jsonl` — the gate decision and the planner
  outcome. `scripts/measure-task.py <taskId>` re-derives the charged/free arithmetic from them using
  the shipped predicate.

### Skills

A completed task can produce a proposal about 40 s later (`skill.proposal`), carrying its lint
findings and a dry-run verdict. The trust ladder is fixed
(`core/allice_core/skills/trust.py`): `draft → reviewed → trusted`, `* → quarantined`, and
`quarantined → draft` only through an explicit re-arm.

- **A blocking dry run is binding.** Accepting a proposal whose dry run is `failed`, `timeout` or
  `violation` answers **422** and writes nothing; promoting such a skill to `trusted` answers
  **409**; a skill that is already `trusted` is **quarantined** at the next library scan, with its
  reason on the row and in the log. The chat card disables Accept and the Skills tab shows the
  reason.
- **Silent runs** are opt-in: `skills.allowTrustedSilent` lets a `trusted` skill run without a
  prompt. `reviewed` never runs silently.
- **Generated skills live in `%APPDATA%\Allice\skills`**; candidates wait in `proposals/`, which is
  never scanned as a library.

### Webcam vision

Capture goes through the **vision** slot and its own permission switch, independent of computer
control: with control off, the camera still works when `permissions.webcam` is on
(`src/pages/settings/tabs/permissions.ts`). While the camera is held, the tray icon shows the camera
variant. Turning the switch off produces a refusal with a reason, not a silent fallback.

### Tray and windows

Menu, in order: **Show chat (check item) · Listening (check item) · Show avatar (check item) ·
Drag avatar (check item) · Settings · Quit** (`src-tauri/src/tray.rs`) — one chat item, not two:
"Open chat" was removed because it answered the same click with the same visible result half the
time, and the tray icon's **left click** is what brings the chat window to the front
(`TrayAction::OpenChat`, dispatched directly, no menu id). The icon reflects the shell's own state —
idle, listening, thinking, speaking, confirmation-pending — and the camera variant outranks all of
them while the camera is held, restoring the current shell state afterwards. **Show chat** treats a
_minimized_ window as hidden (`IsWindowVisible` stays true while minimized, so the toggle and its
poll both check `is_minimized`). **Show avatar** mirrors the real overlay window (a half-second
poll; a window that does not exist yet reads as unchecked). **Drag avatar** reveals a hidden overlay
and creates a missing one instead of arming invisibly, is a true toggle — its tick mirrors the
armed state (a poll clears it when the eight-second window ends on its own), and a second click
disarms it at once, waiting for the movement to go quiet so the cursor flags are never flipped
mid-move. **Listening** drops a second click while one toggle decision is in flight, so a double
click cannot start two turns.

Window labels are contractual: `chat` (declared in `tauri.conf.json`), and `settings`, `overlay`,
`confirm`, `wizard` created on demand. The Diagnostics tab's **Start Allice when I sign in** writes
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run\Allice` with the quoted exe path, reads it back to
confirm, and is disabled with a reason in a debug build (where the running exe is not the installed
one). The error list is an in-memory ring of the newest 200 warnings and errors; there is no log
file, and the panel says so.

## Safety model

Three layers, deliberately unequal:

1. **The permission switches** decide what the features may attempt. Computer control gates
   _actions_; the webcam has its own switch; `destructiveAlwaysConfirm` makes irreversible actions
   ask regardless of any trust level.
2. **The control gate** is the human decision point. Every gated action parks in the Python gate until
   a person answers in the `confirm` window; the answer is an HTTP POST, the first answer wins, and
   the decision plus the outcome are both written to `audit.jsonl`.
3. **The skill sandbox** is the isolation for generated code. Its honest limit, stated in
   `core/allice_core/skills/_sandbox_entry.py` and not hidden anywhere:

   > All of it is an _in-process_ control, not a kernel security boundary.

   What it actually does: the child runs with an isolated import path (the `-I -S -B` launch in a dev
   build; the freeze itself in the packaged build), an import hook that refuses `subprocess`,
   `socket`, `ctypes`, `_winapi` and `sqlite3`, the destructive `os` surface, and a
   `sys.addaudithook` write guard that refuses any write-mode open or file operation outside the
   workspace and the skill's declared `allowed_paths`. The child is killed with the job object. What
   it does **not** do: contain code that reaches below the Python layer (a C extension, a debugger),
   and it does not change the fact that a skill runs with the user's own file permissions. The real
   boundary remains the trust ladder and mandatory review.

## Quality gates

Every command below was green on this tree on **2026-10-30** (the numbers are that day's
measurement, not a guarantee).

| Layer               | Command                                                          | Result                                                                 |
| ------------------- | ---------------------------------------------------------------- | ---------------------------------------------------------------------- |
| JS/TS lint + format | `pnpm biome check .`                                             | 101 files, clean                                                       |
| TS types            | `pnpm exec tsc --noEmit`                                         | clean                                                                  |
| TS tests            | `pnpm test` (`vitest run`)                                       | 588 passed / 32 files                                                  |
| Rust format / lint  | `cargo fmt --check`, `cargo clippy --all-targets -- -D warnings` | clean                                                                  |
| Rust tests          | `cd src-tauri && cargo test`                                     | 128 passed                                                             |
| Python lint         | `cd core && uv run ruff check .`                                 | clean                                                                  |
| Python types        | `cd core && uv run mypy .`                                       | 150 source files, clean                                                |
| Python tests        | `cd core && uv run pytest -q`                                    | 1524 passed / 15 deselected                                            |
| Live UIA            | `cd core && uv run pytest -q -m notepad`                         | 6 passed — needs the live **Save As** dialog and a file on the Desktop |
| Real models         | `cd core && uv run pytest -q -m gpu`                             | 5 passed — needs `ALLICE_MODELS_DIR` pointing at the real model cache  |
| Offline journey     | `cd core && uv run pytest -q -m e2e`                             | one process, no network, no window                                     |

`addopts` excludes `gpu`, `embedding`, `live`, `notepad` and `e2e` (`core/pyproject.toml`), so the
default Python gate needs neither a GPU, the weights, a desktop session nor a network. The only two
workflows, `.github/workflows/tag-on-merge.yml` and `.github/workflows/release.yml`, tag, build and
publish an installer and run no gates: every number above came from a person or an agent running the
command, and the transcript is the evidence.

## Known limitations

Measured, not hidden. None of these is a packaging gap any more — the sidecar and the installer both
ship.

- **The packaged voice sample misses GR-005's latency gate.** On `cuda/int8` with Kokoro on the CPU,
  `pipeline_ms` p50 **3 176 ms** / p95 **5 016 ms** against a **3 600 ms** p95 gate (n = 10 ok turns,
  2026-10-30). `llm_first_ms` (p50 1 684 / p95 39 695) is reported beside it and is non-binding. The
  miss is the reply→audio half, not STT.
- **TTS runs on the CPU in the shipped shape**, because the installer deliberately carries no CUDA
  ONNX provider (`core/allice-core.spec`). `/voice/status` reports
  `ttsDetail: "kokoro 82m (54 voices, CPUExecutionProvider)"`.
- **Explorer is launched and read, but not always driven.** In the 3-app task its address bar stayed
  on `Quick access` and the listing the answer used came from `shell.run`, so "three applications
  reached" is true and "three applications driven" is not.
- **A task is bounded by charges, not by calls.** Free reads are unmetered: a 38-call `-Filter` loop
  was observed after the listing it needed already existed, and one run spent all 12 charged actions
  before reaching the third application.
- **No wake word.** Entry is push-to-talk, the tray item, or open-mic VAD — by design, but worth
  repeating because it is the most common assumption about this kind of app.
- **CI builds installers but runs no gates.** `.github/workflows/tag-on-merge.yml` tags the merge and
  `.github/workflows/release.yml` publishes the tagged release; neither runs a test or lint, so a green
  Dependabot PR still means nothing until someone runs the gate and pastes it.
- **One moderate dependency advisory is still unnamed.** It is not identifiable from the tree — no
  manifest, lockfile or worklog names it. The repository owner must read the Security tab.
- **The installer is unsigned.** SmartScreen warns on a downloaded copy; this is accepted for
  personal use.
- **The clean-profile install test ran as a PATH-stripped, same-user launch.** This machine cannot
  create a second Windows account without elevation, so "no uv/Python/Node/Rust on `PATH`" was proved,
  "a genuinely different profile" was not.
- **The Diagnostics error list is memory-only.** Closing Allice forgets it, and a crash that kills
  the process before the tab is opened leaves nothing to read.
- **No CSP yet.** `security.csp` is `null` in `tauri.conf.json`.
- **Routing coverage:** every live run in the record used `mimo-v2.6-flash` (`openai-completions`).
  `anthropic-messages` is covered by unit tests; `google`-style catalog entries have no native route
  and fall back to the default chat model with a warning
  (`core/allice_core/llm/opencode.py`).
- **No "stop generating" for a chat turn.** Voice turns can be cancelled (`POST /voice/cancel`) and
  tasks cancelled (`POST /control/tasks/{id}/cancel`); a second chat message sent mid-stream races
  the first.
- **A non-trailing mood tag leaks.** Only the trailing `[mood:<name>:<intensity>]` form is stripped,
  server-side while streaming and again on `reply.done`.
- **Catalog metadata is partial.** The live endpoint publishes no modality or route, so modality is
  advisory and every synced id carries a curated or fallback `endpointStyle`.

## Repository layout

```text
index.html settings.html overlay.html confirm.html wizard.html   # the five Vite entries
src/
  shared/            api.ts (port discovery -> /health -> SSE), settings.ts, catalog.ts, avatar.ts
  pages/chat/        message list, composer (Send / Run as task), task panel, proposal card
  pages/settings/    shell.ts (TABS), tabs/, wizard.ts, keyStatus.ts
  pages/overlay/     Live2D stage, mood/lip sync/idle, monitor placement
  pages/confirm/     the one decision surface
src-tauri/
  tauri.conf.json    one declared window, bundle.resources, NSIS currentUser
  src/main.rs        plugins, IPC commands, first-run check, exit hook
  src/sidecar.rs     spawn (dev vs packaged), ALICE_PORT handshake, health, restarts, job object
  src/windows.rs     window labels, sizes, single-flight creation
  src/tray.rs        menu, check items, icon states
  src/triggers.rs    push-to-talk hotkey, tray/voice polls, shell-state icon
  src/settings.rs    data home resolution, snapshot, quarantine, legacy migration
  src/diagnostics.rs autostart registry reads/writes
core/
  allice_entry.py    the frozen entry point
  allice-core.spec   PyInstaller onedir spec + the allice-sandbox onefile
  allice_core/       app.py (routes), ipc/, llm/, voice/, memory/, control/, skills/, vision/
  tests/             pytest suite; e2e/test_journey.py is the offline cross-feature journey
scripts/             build-sidecar.ps1, build-payload.ps1, measure-task.py, icon generators
docs/                e2e-runbook.md, e2e-evidence/
```

## Conventions

pnpm + Vite + TypeScript (strict) + Vitest + Biome for JS/TS; Cargo with `tauri = "2"`; uv + ruff +
mypy (strict) + pytest for Python. Biome is scoped away from `src-tauri/`, `core/` and `assets/` so it
can never rewrite Rust, Python or third-party asset bytes.

Some strings are contracts read by more than one process: the `ALICE_PORT=` handshake, the
`allice://sidecar-state` event, every name in `EVENT_NAMES`, window labels, settings key paths
(`models.chat`, `voice.*`, `permissions.*`, …), the data-home file names, and the audit
vocabulary. Change them deliberately, with both sides in one commit. `pnpm bundle` rebuilds the
sidecar before the installer because `tauri-build` validates `bundle.resources` while the crate
compiles — a missing `core/dist-sidecar/allice-core` fails the build, not just the bundle.

## Further reading

- `docs/e2e-runbook.md` — the five live scenarios on an installed build, with their verdicts and the
  evidence each step leaves.
- `docs/e2e-evidence/` — committed excerpts (the full raw captures are git-ignored).
- `core/README.md` — the Python side's own notes.
