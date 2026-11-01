# Sub-Plan: GPU Payload Add-on & Release Output
> Slug: allice-gpu-addon-release · Parent index: .aiw/global-plan.md · Status: Draft · Created 2026-10-30

## Why
Two shipped gaps close here. (1) The 2.36 GiB CUDA payload is only reachable from Settings -> Voice, so a person who installs Allice and walks away never gets GPU speech — the moment they are already thinking about the install is the finish page. (2) The artifact a person installs is buried at `src-tauri\target\release\bundle\nsis\`, three levels inside a build tree, with the payload nowhere near it. GR-037 is the decision; this sub-plan is its executable shape.

## Success Criteria
- [ ] **Finish-page offer, never embedded.** A guided install run from the release folder shows exactly one new finish-page control. It is **enabled** only when `payload\1\manifest.json` exists next to the setup *and* the payload is not already installed, and **disabled with the reason on the page** in every other case. Ticking it starts the installed Allice once with a one-shot signal and, within the same session, `GET /voice/prefetch` reports `cuda:"done"` with `restartRequired:true`; after one relaunch `GET /voice/status` reports `sttDevice:"cuda"`. The setup carries none of the payload: it is `Allice_0.1.1_x64-setup.exe`, its measured size and sha256 are recorded, and it stays under 1.2 GB (GR-036's 159 827 390 B plus the new NSIS text are the only expected deltas).
- [ ] **No control that fails after the click.** With the payload folder absent, the install finishes normally, the control is disabled, the reason is legible, and no job starts (`cuda:"idle"`, the app's own sentence naming the file it looked for). With the payload already installed the control is disabled with "already installed". `setup.exe /S` still exits 0 in ~21 s, installs the same 1,050 files, opens no page and starts no job, and leaves `%APPDATA%\Allice` byte-identical.
- [ ] **One verified install path.** Every byte reaches `%APPDATA%\Allice\payload\cuda\1` through `install_cuda()`: 22 manifest files plus `.complete`, the marker's sha256 equal to the manifest's `EB58F06B…9AB9601`, and no second copy routine anywhere in the diff (`install_cuda` is the only writer of that tree).
- [ ] **A release folder a person can use.** `pnpm bundle` leaves, in a git-ignored `release/` at the project root: the setup (byte-identical to the one the bundler produced), `payload/1/` with the 22 files + `manifest.json`, and `SHA256SUMS.txt` whose every line matches an independent `certutil` run. `git check-ignore -v release/` prints the rule, `git status --porcelain` is empty, and `src-tauri/target/` still holds the build system's own output unchanged.
- [ ] **No shipped contract moved.** `ALLICE_PAYLOAD_SOURCE` semantics and the `<resource_dir>/payload` fallback (`sidecar.rs:612-620`), the `/voice/prefetch` body (`state`, `families{whisper,kokoro,cuda}`, `detail`, `restartRequired`, `jobId`), the `payload/cuda/<version>` layout, the dev `uv run` spawn (byte-identical, still pinned by `sidecar.rs:1236-1313`), the `currentUser` no-admin install, the four tray icons, the seven settings tabs and every event name are unchanged. Gates at or above: pytest 1524 / 15 deselected, `-m notepad` 6, `-m gpu` 5, ruff clean, mypy 150 files; vitest 588 / 32 files (+ the new module), tsc clean, biome 102 files; cargo 128 (+ the new unit tests), fmt/clippy clean.

## What

**The container decision: the payload artifact is the staged *directory*, not an archive.** `release/payload/1/` is a byte copy of `core/dist-payload/1` (22 files + `manifest.json`, **2 474 120 478 B**, manifest sha256 `EB58F06B7025C3AB1A3C4B5CF370A1D286D2A25E8C3C2261463F7F7019AB9601`). No compressed size is designed around and none is claimed, because nothing is compressed. The reasoning is measured, not aesthetic:

- `install_cuda()` (`payload.py:275-328`) reads a **directory or an http(s) base URL** — those are the only two source shapes `payload_source()`/`load_manifest()` implement (`payload.py:162-177,245-272`). A `.zip`/`.7z` artifact would have to be extracted *before* the install, which means either (a) 2.4 GB of temp space plus a second, **unverified** write stage, or (b) extraction straight into the destination — a copy routine beside `install_cuda()`, which is exactly the forbidden shape. Neither buys anything the manifest does not already give: `manifest.json` carries per-file `size` + `sha256`, and the install re-verifies every byte.
- The ~2 GB NSIS ceiling binds **embedded** content only. The payload never enters the setup (that is the whole point of GR-037), so compression cannot "make it fit" — it would only make the one copy the user performs smaller, at the cost of the two problems above.
- No dependency is added. `tar.exe` (bsdtar) or a 7-Zip SFX module would be a **build-time** tool used to create a container we then have to unpack unverified; the honest answer is to skip the container.
- The artifact's identity is already the pair the record uses for it: `2 474 120 478 B` / manifest sha256 `EB58F06B…9601`. That pair is what the staging script measures and what `SHA256SUMS.txt` states, so the label on the finish page and the bytes on disk cannot disagree (node 2.1 asserts on-disk sum == `manifest.totalBytes` == 22 files).

**The finish-page mechanism: a template fork for the page hooks, an `installerHooks` file for the code.** Verified, not assumed:
- `nsis.installerHooks` **does exist** in the Tauri version this repo builds with (`tauri-utils` 2.10.2 `config.rs:942`, `Option<PathBuf>`; the config field is `installerHooks`, documented at `:912-920`; the bundler passes it through `tauri-cli` `helpers/config.rs:114` and canonicalizes it at `tauri-bundler` `mod.rs:412-417`).
- It exposes **only four macros** — `NSIS_HOOK_PREINSTALL`, `_POSTINSTALL`, `_PREUNINSTALL`, `_POSTUNINSTALL` (`config.rs:915-920`; the template inserts them at `installer.nsi:686,778,823,931`). There is **no finish-page hook**, so the checkbox cannot be a hook alone.
- The template includes the hook file at `installer.nsi:35-37` — *before* `${MAINBINARYNAME}` is defined and before every `!insertmacro MUI_PAGE_*`. That is why the hook file may define `Var`s and macros but must not reference `${MAINBINARYNAME}` at include time.
- `bundle.windows.nsis.template` also exists (`config.rs:852`), is wired through `tauri-cli` `helpers/config.rs:102`, and is read by the bundler at `mod.rs:354,645-649`. That is the only supported way to place `!define MUI_PAGE_CUSTOMFUNCTION_SHOW/_LEAVE` at the right position in the page sequence.
- MUI2's finish page is `PageEx custom` (`Finish.nsh:167-170`) whose create callback both runs custom **PRE** (`:250-252`) and, at the very end, custom **SHOW** (`:432`) — after every control exists and immediately before `nsDialogs::Show` (`:433`). Custom **LEAVE** runs first inside leave (`:456-458`), before MUI honours the RUN/SHOWREADME boxes (`:476-490`, `:496-503`). So: create the third checkbox in custom SHOW with `${NSD_CreateCheckbox}`, read it in custom LEAVE with `${BM_GETCHECK}`, start the app with `Exec`.

So the fork contains **one** added line plus a provenance header, and all new NSIS code lives in `src-tauri/nsis/allice-finish.nsh` delivered through `installerHooks`:

```
; in src-tauri/nsis/installer.nsi (fork of tauri-cli-v2.12.4, blob 75efe3da…)
!insertmacro ALLICE_GPU_FINISH_PAGE      ; ALLICE: see nsis/allice-finish.nsh
!insertmacro MUI_PAGE_FINISH
```

**What the checkbox does when ticked: it starts the app once, and the app runs the existing job.** `Exec '"$INSTDIR\${MAINBINARYNAME}.exe" --gpu-setup "$EXEDIR\payload"'`. The app (a) notes the payload root and seeds `ALLICE_PAYLOAD_SOURCE` **only when it is unset or empty** — preserving the documented "an inherited non-empty value wins" rule at `sidecar.rs:612-620`, because the sidecar resolves the variable at spawn (`sidecar.rs:553-561,608`); (b) exposes the source once through a `gpu_handoff` command; (c) the chat window — the one page guaranteed to exist (`src/main.ts:1-17`) — calls `POST /voice/prefetch {"families":["cuda"]}` and renders the job with the **Voice tab's own** `prefetchLine()` and `PREFETCH_POLL_MS` (`tabs/voice.ts:265,293-315`). One progress vocabulary, one verifier (`install_cuda`), no second UI.

**Disabled states, all decided before the click.** Three probes, evaluated in SHOW:
1. `%APPDATA%\Allice\payload\cuda\1\.complete` **and** `…\nvidia\cublas\bin\cublas64_12.dll` exist → disabled, "GPU acceleration is already installed." (mirrors `cuda_state()`'s two-condition rule, `payload.py:213-242`; both files together, so a stale marker cannot hide a missing tree).
2. `$EXEDIR\payload\1\manifest.json` exists → enabled.
3. otherwise → disabled, with the exact file it looked for and the way back (Settings -> Voice).

**Release folder.** `pnpm bundle` = `sidecar:build && tauri build && release:stage`. `scripts/stage-release.ps1` copies (never moves) the setup and the payload, writes `SHA256SUMS.txt`, and refuses to run on a missing input — naming the path it looked for, and `pnpm payload:build` when `core/dist-payload/1/manifest.json` is absent (`pnpm bundle` never chains that 2.47 GB build itself). Naming: the setup keeps Tauri's own `Allice_<version>_x64-setup.exe` — **`Allice_0.1.1_x64-setup.exe`** for this release (GR-039) — so the copy is byte-identical and hash-comparable to the build output; the payload carries its own version inside the path (`payload/<PAYLOAD_VERSION>`), independent of the app version. A rebuild replaces the folder's three entries wholesale.

## Context & References

### Documentation & References
```yaml
# MUST READ — include these in context window

- file: src-tauri/tauri.conf.json
  why: :4 version "0.1.1" (bumped from "0.1.0" by node 1.0 — Tauri takes the artifact name from this explicit field, not from Cargo.toml); :22 bundle.targets ["nsis"]; :23-26 bundle.resources (map notation -> resource dir); :27-31 icons; :32-39 windows.webviewInstallMode embedBootstrapper + windows.nsis.installMode currentUser
  critical: `windows.nsis` is the object that gains `template` and `installerHooks`; nothing else in it may change

- file: src-tauri/nsis/installer.nsi            # TO BE CREATED (fork)
  why: source of truth for what the fork may differ by — upstream is crates/tauri-bundler/src/bundle/windows/nsis/installer.nsi at tag tauri-cli-v2.12.4, git blob 75efe3da953fb6914a08359705d94d9ee8732542, 1023 lines
  critical: :35-37 the {{#if installer_hooks}} include (global scope, before everything); :430-443 the finish-page block ending in !insertmacro MUI_PAGE_FINISH (:443); :445-447 Function RunMainBinary ("nsis_tauri_utils::RunAsUser \"$INSTDIR\\${MAINBINARYNAME}.exe\" \"\"")

- file: '%LOCALAPPDATA%\tauri\NSIS\Contrib\Modern UI 2\Pages\Finish.nsh'
  why: the finish page the checkbox is added to (tauri's own bundled NSIS toolset on this machine)
  section: 4 (implemented using nsDialogs), 147-176 (MUI_PAGEDECLARATION_FINISH -> PageEx custom), 250-300 (create callback, nsDialogs::Create), 375-386 (RUN and SHOWREADME checkboxes), 420-434 (custom SHOW then nsDialogs::Show), 456-508 (custom LEAVE, then RUN/SHOWREADME honoured)
  critical: custom SHOW runs AFTER every control is created and BEFORE nsDialogs::Show (:432-433) — the only correct place for a new control; $mui.FinishPage.Run exists only because MUI_FINISHPAGE_RUN is defined (:45-50, :375-378)

- file: C:\Users\Luis\.cargo\registry\src\index.crates.io-1949cf8c6b5b557f\tauri-utils-2.10.2\src\config.rs
  why: :850-954 NsisConfig; :852 pub template: Option<PathBuf>; :942 pub installer_hooks: Option<PathBuf>; :912-942 the doc comment listing the four hook macros
  critical: installerHooks EXISTS in this version but has no finish-page hook — the page needs the template fork

- url: https://raw.githubusercontent.com/tauri-apps/tauri/tauri-cli-v2.12.4/crates/tauri-bundler/src/bundle/windows/nsis/mod.rs
  why: :354 custom_template_path comes from nsis.template; :412-417 installer_hooks is canonicalized and rendered as an ABSOLUTE path; :626-655 template read from the file or the embedded copy; :663-667 installer.nsi is RENDERED INTO the bundler temp dir; :669-685 artifact name {product}_{version}_{arch}-setup.exe under bundle/nsis/
  critical: because the script is rendered elsewhere, a relative !include inside the fork resolves in the temp dir — new NSIS files must arrive through installerHooks (absolute), never as a sibling !include

- file: core/allice_core/voice/payload.py
  why: :76 PAYLOAD_SOURCE_ENV; :80 PAYLOAD_VERSION="1"; :94 CUDA_PAYLOAD_MB=2474; :162-177 is_url/payload_source; :193-195 cuda_destination; :198-210 cuda_roots; :213-242 cuda_state (marker + nvidia tree, and the "no payload source: …" sentence); :245-272 load_manifest; :275-328 install_cuda (.part -> size+sha256 -> os.replace -> .complete last, idempotent)
  critical: :22-28 the docstring's own honesty clause — integrity against a truncated/corrupted transfer, NOT authenticity; the plan may not claim more

- file: core/allice_core/voice/prefetch_job.py
  why: :68-73 FAMILIES/GPU_FAMILY; :78 GPU_RESTART_DETAIL; :102-113 normalise_families; :116-189 start (idempotent while running); :190-225 _run (cuda -> restart_required=True); :227-236 _install -> install_cuda(progress=...)
  critical: families default is ("whisper","kokoro") — the cuda family must be asked for explicitly (:71)

- file: core/allice_core/app.py
  why: :468-478 VoicePrefetchRequest; :480-492 the wire model (state/families/detail/restartRequired/jobId); :1175-1182 the body builder; :1962-1970 the two routes
  critical: this body is a shipped contract — the hand-off consumes it and adds no field

- file: src-tauri/src/sidecar.rs
  why: :81-96 PAYLOAD_RESOURCE="payload" + PAYLOAD_SOURCE_ENV; :553-561 the resolve at spawn; :595-620 bundled_command + payload_source(inherited, bundled); :1236-1313 the release-spawn test that pins both the variable and the dev path
  critical: the app seeds the inherited value from argv, so this file does not change at all

- file: src-tauri/src/main.rs
  why: :40-50 the single-instance plugin (argv is forwarded to the running instance and currently ignored); :78-116 setup order (tray -> hotkey -> memory migration -> Sidecar::start at :97 -> first-run wizard); :159-176 the existing test module
  critical: the payload source must be seeded BEFORE Sidecar::start, i.e. at the top of main(), not in setup

- file: src/main.ts
  why: :1-17 the chat bootstrap — "the chat window is the only window guaranteed to exist"; startChat(root) then loadSettings()
  critical: this is where the one-shot is consumed, and it runs whether or not the settings window exists

- file: src/pages/settings/tabs/voice.ts
  why: :258 GPU_RESTART_COPY; :265 PREFETCH_POLL_MS=1500; :267-271 PREFETCH_SPEECH_FAMILIES / PREFETCH_GPU_FAMILIES; :273-321 FAMILY_LABELS/STATE_WORDS/prefetchLine/familySummary; :705-713 the GPU control's own copy
  critical: import these, do not re-write them — "one progress vocabulary" is the whole reason the hand-off starts the existing job

- file: src/pages/settings/voiceApi.ts
  why: loadPrefetchStatus / startPrefetch — the two calls the row makes; the same client the Voice tab uses

- file: package.json
  why: :7-18 scripts; :16 "bundle": "pnpm sidecar:build && pnpm tauri build"; :17 "tauri": "tauri"
  critical: release:stage is appended to bundle, and pnpm stays the only entry point

- file: .gitignore
  why: :7-10 Tauri/Rust outputs (src-tauri/target/); :18-27 Python + PyInstaller outputs; :29 core/dist-payload/; :37 docs/e2e-evidence/raw/
  critical: /release/ is anchored at the root so it can never shadow a nested directory of the same name

- file: scripts/build-payload.ps1
  why: writes core/dist-payload/1/{manifest.json,nvidia/…} — branch 2 copies this tree, it never regenerates it
  critical: `pnpm payload:build` needs the dev venv's nvidia wheels; branch 2 must not depend on running it

- file: docs/release-checklist.md
  why: :84-100 step 4 records the artifact path/size/sha256 under src-tauri\target\…\nsis
- file: README.md
  why: :41 the $setup path; :97-100 "pnpm bundle # the two above, then tauri build -> the NSIS setup"
```

### Current Codebase Structure
```bash
# verified 2026-10-30 on 3afafe0 (tag v0.1.0 on b70fd93), git status clean
src-tauri/
├── tauri.conf.json        # targets ["nsis"], resources {sidecar/, assets/vad}, windows.nsis{installMode: currentUser}, webviewInstallMode: embedBootstrapper
├── Cargo.toml             # edition 2021 (so std::env::set_var is safe), tauri 2, windows-sys 0.61
├── src/{main,sidecar,settings,tray,triggers,windows,diagnostics}.rs
└── target/release/bundle/nsis/Allice_0.1.0_x64-setup.exe   # 159 827 390 B — the shipped 0.1.0 artifact (node 1.0 rebuilds as Allice_0.1.1_x64-setup.exe)
src/
├── main.ts                # chat bootstrap; the only guaranteed window
├── pages/chat/{chat,taskPanel,proposalCard}.ts
└── pages/settings/{shell,voiceApi,session}.ts + tabs/{voice,models,…}.ts   # 7 tabs
core/
├── allice_core/voice/{payload,prefetch_job,prefetch,stt,tts,assets}.py
└── dist-payload/1/        # 23 files / 2 474 123 675 B on disk (22 payload files + manifest.json, totalBytes 2 474 120 478)
scripts/
├── build-sidecar.ps1      # freeze + stage core/dist-sidecar
└── build-payload.ps1      # stage core/dist-payload/1 + manifest.json
release/                   # ABSENT — this sub-plan creates it
```
NSIS toolset used by `tauri build` on this machine: `%LOCALAPPDATA%\tauri\NSIS` (makensis at the root, MUI2 under `Contrib\Modern UI 2\`).

### Desired Structure (files to add/modify)
```bash
src-tauri/
├── nsis/
│   ├── installer.nsi          # NEW — fork of upstream 2.12.4 (blob 75efe3da…), header + one !insertmacro line
│   └── allice-finish.nsh      # NEW — installerHooks file: defines, Var, ALLICE_GPU_FINISH_PAGE (SHOW/LEAVE/ONCLICK)
├── tauri.conf.json            # MODIFY — windows.nsis gains template + installerHooks; nothing else
└── src/
    ├── handoff.rs             # NEW — --gpu-setup parse, seed decision, one-shot take(); unit tests
    └── main.rs                # MODIFY — mod handoff; seed at top of main(); gpu_handoff command; note() in single-instance callback
src/
├── main.ts                    # MODIFY — void maybeGpuHandoff() after startChat
└── pages/chat/
    ├── gpuHandoff.ts          # NEW — injectable deps: requestSource/start/read/mount; retries; polls with PREFETCH_POLL_MS
    ├── gpuHandoff.css         # NEW — the row's styles (self-contained module)
    └── gpuHandoff.test.ts     # NEW — vitest with fakes
scripts/
└── stage-release.ps1          # NEW — copy setup + payload into release/, write SHA256SUMS.txt, cross-check defines
package.json                   # MODIFY — release:stage; bundle gains && pnpm release:stage
.gitignore                     # MODIFY — /release/
README.md                      # MODIFY — :41 and :97-100 (branch 2, node 2.3)
docs/release-checklist.md      # MODIFY — step 4's path row (node 2.3)
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (installerHooks is included at installer.nsi:35-37): that is BEFORE ${MAINBINARYNAME}
# (:46-60) and before every page macro. A Var or a !macro may live there; a ${MAINBINARYNAME}
# reference may NOT be expanded there — put it inside the macro body, which expands at the
# !insertmacro site (line ~432), where the define already exists. That is why the fork's added
# line is an !insertmacro and not an !include.

# GOTCHA (relative !includes die at bundle time): the bundler renders installer.nsi into its own
# temp dir (mod.rs:663-667), so `!include "allice-finish.nsh"` would resolve there. New files
# arrive through nsis.installerHooks, which is canonicalized to an absolute path (mod.rs:412-417).

# GOTCHA (Var placement): NSIS rejects `Var` after the first Function/Section. The hook file is
# included at line 36, before any Function — declare every Var there, never inside the function
# definitions that expand at line ~432.

# GOTCHA (MUI custom functions are consumed by the FIRST page that uses them): setting
# MUI_PAGE_CUSTOMFUNCTION_SHOW in the hook file (line 36) would attach it to the welcome page.
# The !define must sit immediately before !insertmacro MUI_PAGE_FINISH — hence the fork.

# GOTCHA (silent installs skip pages): the finish page carries MUI_PAGE_CUSTOMFUNCTION_PRE
# SkipIfPassive (installer.nsi:442), so /S runs neither SHOW nor LEAVE — the hand-off can never
# fire in a silent install, by construction. That is the required behaviour, not an accident.

# GOTCHA (two launches): the finish page already has a "Run Allice" checkbox
# (MUI_FINISHPAGE_RUN, installer.nsi:440-441 -> RunMainBinary at :445-447). When the GPU box is
# ticked, force the RUN box to unchecked on click (SendMessage $mui.FinishPage.Run ${BM_SETCHECK}
# ${BST_UNCHECKED} 0) — otherwise Allice starts twice and the second instance only flashes.

# GOTCHA (env is the plumbing, not argv): the app seeds ALLICE_PAYLOAD_SOURCE before
# Sidecar::start, so sidecar.rs needs no change. Do NOT route the source through
# nsis_tauri_utils::RunAsUser/token launches: RunAsUser ends in ShellExecuteW on the
# ERROR_ELEVATION_REQUIRED path (nsis-tauri-utils crates/nsis-process/src/lib.rs:426-445), which
# does not inherit the installer's environment. `Exec` from a non-elevated currentUser install does.

# GOTCHA (set_var): edition 2021 (src-tauri/Cargo.toml) — std::env::set_var is a safe call. Keep
# it at the top of main(), before tauri::Builder::build(), or the sidecar reads the old env.

# GOTCHA (cuda_state is cheap and offline): it returns "done" when `.complete` AND `nvidia/`
# exist (payload.py:213-242). The installer probe mirrors BOTH conditions; a marker alone must not
# disable the checkbox.

# GOTCHA (the app's own detail line is the honest one): when a source is missing the GET's detail
# is "no payload source: ALLICE_PAYLOAD_SOURCE is unset and <path> does not exist"
# (payload.py:229-241). Show it verbatim; do not invent a friendlier sentence that hides the path.

# GOTCHA (already-running app): the installer cannot replace a locked Allice.exe, and a hand-off
# that lands on a running instance finds a sidecar whose source was resolved at spawn. Record the
# edge; the single-instance callback notes the flag so the row appears and reports the truth.

# GOTCHA (biome scope): biome is configured away from src-tauri/, core/ and .aiw/; a new
# scripts/*.ps1 is not linted and a new docs/*.md is not formatted. vitest only includes
# src/**/*.test.ts — a test outside src/ is silently not run.
```

## Task Tree
> 2 branches / 7 nodes. Branch 1 is the product change (the hand-off), branch 2 is the release
> plumbing; node 2.2 waits for 1.1 because `pnpm bundle` now builds the forked installer.
> 1.0 -> 1.1 -> 1.2 -> 1.3 ; 2.1 -> 2.2 -> 2.3. Node 1.0 (the version bump) is first because
> 1.1's acceptance measures the setup's bytes and 1.3 compares artifacts, so both must already
> be built at 0.1.1.

## 1. The finish-page hand-off  [x]  owner: builder
### 1.0. Bump the release version to 0.1.1, everywhere it lives  [x]  owner: builder
- accept: the five files that hold the version read **0.1.1** — `package.json:3`, `src-tauri/tauri.conf.json:4`, `src-tauri/Cargo.toml:3`, `core/pyproject.toml:3`, `core/allice_core/__init__.py:19` (paste each line); the two locks follow — `src-tauri/Cargo.lock:22` (`name = "allice"`) and `core/uv.lock:29` (`name = "allice-core"`) read `0.1.1` while the unrelated `vswhom` entry at `Cargo.lock:4573` still reads `0.1.0` (paste all three); `pnpm tauri build` exits 0 and leaves exactly `src-tauri/target/release/bundle/nsis/Allice_0.1.1_x64-setup.exe` (paste `Get-ChildItem` with `Length`; a leftover `Allice_0.1.0_x64-setup.exe` may stay beside it and is ignored by name); the two surfaces that report a version report the new one — `GET /health` is `{"ok":true,"version":"0.1.1",…}` and `GET /diagnostics` `sidecar.version` is `"0.1.1"`, with the `backend.status` detail reading `allice-core 0.1.1` (paste all three); `core/tests/test_diagnostics.py:144` no longer pins `0.1.0` (it asserts `__version__`); every gate count is unchanged — `uv run pytest -q` **1524 passed / 15 deselected**, `pnpm vitest run` **588 / 32 files**, `cargo test` **128**, ruff clean, mypy **150 files**, tsc clean, biome **102 files** (paste the summaries); the payload version is untouched — `payload.py:80` `PAYLOAD_VERSION = "1"`, `payload/1/` and `allice-finish.nsh`'s `ALLICE_PAYLOAD_VERSION "1"` still read `1` (paste); `git rev-parse 'v0.1.0^{commit}'` is still `b70fd93f00f9ab48778c7c67a94b3e428d5f97bb` and **no** `v0.1.1` tag exists yet.
- how: MODIFY package.json:3, src-tauri/tauri.conf.json:4, src-tauri/Cargo.toml:3, core/pyproject.toml:3 and core/allice_core/__init__.py:19 — replace exactly the `0.1.0` literal with `0.1.1` in each and change no other byte; run `uv lock` (or one `uv run`, which re-locks) and `cargo check` so `core/uv.lock:29` and `src-tauri/Cargo.lock:22` are regenerated by their own tools, never hand-edited; MODIFY core/tests/test_diagnostics.py:144 — assert `{"version": __version__, "pid": 4242, "port": 51234}` (import `__version__` from `allice_core`) and PRESERVE every other assertion in that test; then `pnpm tauri build` to prove the artifact name. PRESERVE `payload.py`'s `PAYLOAD_VERSION`, `payload/1/`, `ALLICE_PAYLOAD_VERSION`, every gate threshold and every test count. Do not move, delete or re-create tag `v0.1.0`; tagging `v0.1.1` belongs to the commit that carries this work, not to this node.

### 1.1. Fork the NSIS template and put the GPU question on the finish page  [x]  owner: builder
- accept: `pnpm tauri build` completes with `bundle.windows.nsis.template` and `.installerHooks` set; makensis reports one bundle and the setup's bytes/sha256 are recorded in the worklog (**< 1.2 GB**); the fork's diff against upstream `tauri-cli-v2.12.4` is the header block plus **exactly one** `!insertmacro ALLICE_GPU_FINISH_PAGE` line before `!insertmacro MUI_PAGE_FINISH` (the diff is quoted); the three probe states exist in the compiled script (`payload\1\manifest.json`, `.complete` + `cublas64_12.dll`, the disabled reason string); ticking the new box forces the existing RUN box off; `/S` installs exactly as before (no page, exit 0).
- how: CREATE src-tauri/nsis/installer.nsi — a byte copy of `crates/tauri-bundler/src/bundle/windows/nsis/installer.nsi` at tag `tauri-cli-v2.12.4` (blob 75efe3da953fb6914a08359705d94d9ee8732542) with a 6-line provenance header naming tag/blob/line count and the fetch URL, and `!insertmacro ALLICE_GPU_FINISH_PAGE` inserted immediately before `!insertmacro MUI_PAGE_FINISH` (upstream :443). CREATE src-tauri/nsis/allice-finish.nsh — `!define ALLICE_PAYLOAD_VERSION "1"` / `!define ALLICE_PAYLOAD_MB "2474"` (mirroring payload.py:80,94), `Var` declarations for the checkbox handle and checked state, and `!macro ALLICE_GPU_FINISH_PAGE` defining (a) `!define MUI_PAGE_CUSTOMFUNCTION_SHOW AlliceGpuFinishShow`, (b) `!define MUI_PAGE_CUSTOMFUNCTION_LEAVE AlliceGpuFinishLeave`, (c) the SHOW function with the three LogicLib `${If} ${FileExists}` branches creating `${NSD_CreateCheckbox} 120u 130u 195u 10u` + a `${NSD_CreateLabel} 120u 142u 195u 20u` hint/reason, (d) the ONCLICK that unchecks `$mui.FinishPage.Run`, (e) the LEAVE that reads `${BM_GETCHECK}` and runs `Exec '"$INSTDIR\${MAINBINARYNAME}.exe" --gpu-setup "$EXEDIR\payload"'`. MODIFY src-tauri/tauri.conf.json — ADD `"template": "nsis/installer.nsi"` and `"installerHooks": "nsis/allice-finish.nsh"` inside the existing `bundle.windows.nsis` object; PRESERVE `installMode`, `webviewInstallMode`, `targets`, `resources`, `icon` and the window config byte-for-byte. If the bundler resolves either path from the project root rather than `src-tauri/`, use the `../src-tauri/nsis/…` form — the acceptance is the successful `makensis`, not the spelling.

### 1.2. The app-side one-shot: `--gpu-setup <dir>` starts the existing cuda job and shows it  [x]  owner: builder
- accept: (a) `handoff::parse` unit tests cover: flag absent, flag last with no value, empty value, `--gpu-setup` with a quoted path containing a space, and an unrelated argv — each pinned; (b) the seed decision is a pure function tested for "unset", "empty", "set" (set/therefore untouched), and `main()` only calls `set_var` when that function says so; (c) `gpu_handoff` returns `Some(source)` exactly once and `None` afterwards (test); (d) vitest: with a pending source the module calls `start()` with `["cuda"]` once, renders `prefetchLine()` states, shows `GPU_RESTART_COPY` when terminal, retries N times on a refused POST and then renders the error detail, and does nothing when the source is `None`; (e) the dev `uv run` spawn is untouched (`sidecar.rs:1236-1313` green, `dev_command`/`ENTRY_ARGS` byte-identical); (f) no new event name, no new capability entry, `/voice/prefetch`'s body unchanged.
- how: CREATE src-tauri/src/handoff.rs — `pub const GPU_SETUP_FLAG: &str = "--gpu-setup"`, `pub fn parse<I: IntoIterator<Item = OsString>>(args: I) -> Option<PathBuf>`, `pub fn seed(inherited: Option<&OsStr>, source: &Path) -> Option<OsString>` (pure), `pub fn note(PathBuf)` / `pub fn take() -> Option<String>` over `static PENDING: Mutex<Option<PathBuf>>` (`Mutex::new` is const — no managed state, so no initialize-order hazard), plus `#[cfg(test)] mod tests`. MODIFY src-tauri/src/main.rs — `mod handoff;`; at the top of `main()` before `tauri::Builder::default()`: parse `std::env::args_os()`, `note()` it, and `set_var(sidecar::PAYLOAD_SOURCE_ENV, …)` only through `seed()`; add `handoff::gpu_handoff` to `generate_handler!`; in the single-instance callback replace `_argv` with a value that is scanned by `handoff::parse` and `note()`d before `windows::show_chat`. PRESERVE every existing command, `SUBSCRIPTION_KEY_ENV`, and the setup ordering at :78-116. CREATE src/pages/chat/gpuHandoff.ts — `GpuHandoffDeps {requestSource, start, read, mount, sleep?}` and `runGpuHandoff(deps)`; production `maybeGpuHandoff()` wires `invoke("gpu_handoff")`, `startPrefetch(PREFETCH_GPU_FAMILIES)` and `loadPrefetchStatus` from ../settings/voiceApi, and imports `prefetchLine`, `PREFETCH_POLL_MS`, `GPU_RESTART_COPY` from ../settings/tabs/voice. CREATE gpuHandoff.css + gpuHandoff.test.ts. MODIFY src/main.ts — one `void maybeGpuHandoff();` after `startChat(root)`.

### 1.3. Measured install, three ways  [x]  owner: tester
- accept: (a) **ticked** — from a folder holding the setup and `payload\1\`, the finish page shows the box enabled; ticking it launches **one** Allice process (pid recorded); `GET /voice/prefetch` reaches `state:"done"`, `families.cuda.state:"done"`, `restartRequired:true` (the GET payloads at start and end are pasted); `%APPDATA%\Allice\payload\cuda\1` holds **23 files** including `.complete` whose content is the manifest sha256 `EB58F06B7025C3AB1A3C4B5CF370A1D286D2A25E8C3C2261463F7F7019AB9601`; after a tray Quit + relaunch `GET /voice/status` reports `sttDevice:"cuda"`; (b) **absent** — same install without `payload\`, the box is disabled, its reason text is captured, no job starts (`families.cuda.state:"idle"` with the "no payload source: … does not exist" detail pasted verbatim), the install finishes and the app answers a turn on CPU; (c) **already installed** — a second install over (a) shows the box disabled as "already installed" and the first `GET /voice/prefetch` reads `cuda:"done"`; (d) **silent** — `setup.exe /S` exits 0 in ~21 s, `%LOCALAPPDATA%\Allice` has 1,050 files, no job starts, and `%APPDATA%\Allice` is byte-identical before/after (tree hash); (e) the `Allice_0.1.1_x64-setup.exe`'s own bytes and sha256 are recorded (`Length` + `Get-FileHash` pasted) and the **only** numeric comparison is the **< 1.2 GB** ceiling — GR-036's 159 827 390 B plus the three new NSIS strings are the expected delta, so no equality with the 0.1.0 build's `130E0A13…DD4115` is required or claimed.
- how: manual on this machine; capture a screenshot of the finish page for each of (a)-(c), save the three `GET /voice/prefetch` payloads and the two `/voice/status` payloads under docs/e2e-evidence/raw/ (git-ignored), and quote the `.complete` file's content with `Get-Content`. Do not edit files.

## 2. The release output folder  [x]  owner: builder
### 2.1. `pnpm bundle` stages `release/`  [x]  owner: builder
- accept: `pnpm release:stage` (and therefore `pnpm bundle`) produces exactly `release/{Allice_<version>_x64-setup.exe, payload/1/…, SHA256SUMS.txt}`; a second run overwrites in place and leaves the same set (no duplicates, no version-suffixed leftovers); `SHA256SUMS.txt` has **24 lines** — the setup, `payload/1/manifest.json`, and all 22 payload files — and three sampled lines plus all 22 payload lines match `certutil -hashfile`; the script exits non-zero naming the missing input when the setup or `core/dist-payload/1/manifest.json` is absent; it asserts on-disk payload bytes == `manifest.totalBytes` == **2 474 120 478**, file count == 22, and that `ALLICE_PAYLOAD_VERSION`/`ALLICE_PAYLOAD_MB` in `allice-finish.nsh` equal `payload.py`'s `PAYLOAD_VERSION`/`CUDA_PAYLOAD_MB` and the manifest's `version`/`totalBytes`; `git check-ignore -v release/` prints the new rule and `git status --porcelain` stays empty.
- how: CREATE scripts/stage-release.ps1 — resolve the version from `src-tauri/tauri.conf.json`, require `src-tauri/target/release/bundle/nsis/Allice_<version>_x64-setup.exe` (fail naming the path when it is absent; the resolved name, not a `*-setup.exe` glob, so a leftover `Allice_0.1.0_…` cannot make the match ambiguous), require `core/dist-payload/1/manifest.json` (fail naming the path and `pnpm payload:build` — `bundle` never chains the 2.47 GB payload build), verify the three-way define check above, `Copy-Item` the setup and `core/dist-payload/1` -> `release/payload/1`, write `SHA256SUMS.txt` sorted by path, print setup bytes/sha256 + payload count/bytes + manifest sha256. MODIFY package.json — add `"release:stage": "powershell -NoProfile -ExecutionPolicy Bypass -File scripts/stage-release.ps1"` and make `"bundle": "pnpm sidecar:build && pnpm tauri build && pnpm release:stage"`. MODIFY .gitignore — add an anchored `/release/` entry with a one-line comment saying it is the staged artifact folder, beside the existing build-output block.

### 2.2. Prove the folder on a real build  [x]  owner: tester
- accept: `pnpm bundle` exits 0 and the stage step's transcript is pasted; `release/` holds the four entries with their sizes; the setup in `release/` (`Allice_0.1.1_x64-setup.exe`) is **byte-identical** to `src-tauri/target/release/bundle/nsis/Allice_0.1.1_x64-setup.exe` (same sha256) and that hash equals its `SHA256SUMS.txt` line; `release/payload/1` matches `core/dist-payload/1` exactly (22 files + manifest, 2 474 120 478 B, manifest sha256 `EB58F06B…9601`) and both agree with every `SHA256SUMS.txt` payload line; `src-tauri/target/release/bundle/nsis/` still holds the bundler's own artifact (nothing was moved); `git status --porcelain` is empty and `git check-ignore -v release/` output is quoted.
- how: run `pnpm bundle` once on this tree; paste `Get-ChildItem release -Recurse -File | Measure-Object`, `Get-FileHash` for both setup copies, `git check-ignore -v release/`, `git status --porcelain`. Do not edit files.

### 2.3. The docs name the release folder  [x]  owner: documenter
- accept: README's build section names `release/`, its four entries and the fact that the finish page needs the payload folder beside the setup, and no longer sends a reader to `src-tauri\target\…` for the artifact; `docs/release-checklist.md` step 4's path row reads the `release/` path (the size/sha256 fields stay, because they are the measured numbers node 2.2 records); both documents agree with the listing 2.2 pasted; no other claim in either file changes.
- how: MODIFY README.md (:41 the `$setup` path line, :97-100 the `pnpm bundle` description) and docs/release-checklist.md (:84-100 step 4) — PRESERVE every sentence that is still true, add nothing about GPU behaviour the plan has not measured.

## Implementation Blueprint

### Data Models

```rust
// src-tauri/src/handoff.rs — the whole app-side surface is three functions and one static.
pub const GPU_SETUP_FLAG: &str = "--gpu-setup";      // the installer's one-shot, rare enough to keep private to this module

pub struct GpuHandoffSource(String);                 // what the frontend receives: the payload root as text

static PENDING: Mutex<Option<PathBuf>> = Mutex::new(None);  // once, ever: take() empties it

pub fn parse<I>(args: I) -> Option<PathBuf>          // argv[1..] scan; the value must be non-empty
pub fn seed(inherited: Option<&OsStr>, source: &Path) -> Option<OsString>
pub fn note(path: PathBuf)                           // <- main() and the single-instance callback
pub fn take() -> Option<String>                      // <- the gpu_handoff command
```

```ts
// src/pages/chat/gpuHandoff.ts
export interface GpuHandoffDeps {
  requestSource(): Promise<string | null>;   // invoke("gpu_handoff")
  start(): Promise<void>;                    // POST /voice/prefetch {"families":["cuda"]}
  read(): Promise<PrefetchStatus>;            // GET /voice/prefetch
  mount(row: HTMLElement): void;              // where the row goes (document.body, fixed strip)
  sleep?(ms: number): Promise<void>;          // injected in tests
}
export async function runGpuHandoff(deps: GpuHandoffDeps): Promise<void>;
export function maybeGpuHandoff(): Promise<void>;   // production wiring, called from src/main.ts
```

### Pseudocode (with CRITICAL details)

```nsis
; src-tauri/nsis/allice-finish.nsh — delivered through nsis.installerHooks (absolute path,
; included at installer.nsi:35-37). Defines and Vars are safe here; ${MAINBINARYNAME} is NOT
; (it is defined at :46-60) — it lives inside the macro, which expands at the fork's line ~432.
!define ALLICE_PAYLOAD_VERSION "1"     ; mirrors payload.py:80
!define ALLICE_PAYLOAD_MB "2474"       ; mirrors payload.py:94 / manifest totalBytes

Var AlliceGpuBox        ; the checkbox handle, 0 when it was not created
Var AlliceGpuChecked    ; BM_GETCHECK result, read in LEAVE

!macro ALLICE_GPU_FINISH_PAGE
  !define MUI_PAGE_CUSTOMFUNCTION_SHOW  AlliceGpuFinishShow
  !define MUI_PAGE_CUSTOMFUNCTION_LEAVE AlliceGpuFinishLeave

  Function AlliceGpuFinishShow
    StrCpy $AlliceGpuBox 0
    ; (1) already installed: cuda_state()'s own two conditions (payload.py:213-242)
    ${If} ${FileExists} "$APPDATA\Allice\payload\cuda\${ALLICE_PAYLOAD_VERSION}\.complete"
    ${AndIf} ${FileExists} "$APPDATA\Allice\payload\cuda\${ALLICE_PAYLOAD_VERSION}\nvidia\cublas\bin\cublas64_12.dll"
      ${NSD_CreateLabel} 120u 130u 195u 20u "GPU acceleration is already installed."
      Pop $0
    ; (2) the source is beside the setup: <source>/<version>/manifest.json (payload.py:245-272)
    ${ElseIf} ${FileExists} "$EXEDIR\payload\${ALLICE_PAYLOAD_VERSION}\manifest.json"
      ${NSD_CreateCheckbox} 120u 130u 195u 10u "Add GPU acceleration (${ALLICE_PAYLOAD_MB} MB)"
      Pop $AlliceGpuBox
      ${NSD_OnClick} $AlliceGpuBox AlliceGpuOnClick
      ${NSD_CreateLabel} 120u 142u 195u 20u "Installs from the payload folder next to this setup. Allice opens and downloads it with verification."
      Pop $0
    ; (3) nothing to offer: say which file was looked for, and the way back
    ${Else}
      ${NSD_CreateLabel} 120u 130u 195u 30u "GPU acceleration is unavailable: payload\${ALLICE_PAYLOAD_VERSION}\manifest.json was not found next to this setup. You can add it later in Settings > Voice."
      Pop $0
    ${EndIf}
  FunctionEnd

  Function AlliceGpuOnClick
    SendMessage $AlliceGpuBox ${BM_GETCHECK} 0 0 $AlliceGpuChecked
    ${If} $AlliceGpuChecked = ${BST_CHECKED}
      ; CRITICAL: the finish page already has "Run Allice" (installer.nsi:440-441). Starting both
      ; would launch Allice twice; ours is the launch that carries the flag.
      SendMessage $mui.FinishPage.Run ${BM_SETCHECK} ${BST_UNCHECKED} 0
    ${EndIf}
  FunctionEnd

  Function AlliceGpuFinishLeave
    ${If} $AlliceGpuBox == 0
      Return
    ${EndIf}
    SendMessage $AlliceGpuBox ${BM_GETCHECK} 0 0 $AlliceGpuChecked
    ${If} $AlliceGpuChecked = ${BST_CHECKED}
      ; Exec, not RunAsUser: a currentUser install is not elevated, and ShellExecuteW (the
      ; plugin's elevation fallback) would not inherit this process's environment.
      Exec '"$INSTDIR\${MAINBINARYNAME}.exe" --gpu-setup "$EXEDIR\payload"'
    ${EndIf}
  FunctionEnd
!macroend
```

```rust
// src-tauri/src/main.rs — the seed must land before Sidecar::start (setup, :97).
fn main() {
    if let Some(source) = handoff::parse(std::env::args_os()) {
        handoff::note(source.clone());
        // "an inherited non-empty value wins" (sidecar.rs:612-620) — only seed when nothing is set
        if let Some(value) = handoff::seed(std::env::var_os(sidecar::PAYLOAD_SOURCE_ENV).as_deref(), &source) {
            std::env::set_var(sidecar::PAYLOAD_SOURCE_ENV, value);   // edition 2021: safe
        }
    }
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, argv, _cwd| {
            if let Some(source) = handoff::parse(argv.into_iter().map(OsString::from)) {
                handoff::note(source);   // a running instance cannot re-seed its sidecar; the row then reports the truth
            }
            if let Err(error) = windows::show_chat(app) { eprintln!("allice: could not focus the chat window: {error}"); }
        }))
        // …unchanged builder chain…
}

#[tauri::command]
fn gpu_handoff() -> Option<String> { handoff::take() }   // once, ever
```

```ts
// src/pages/chat/gpuHandoff.ts — the row exists only when the installer asked for one.
export async function runGpuHandoff(deps: GpuHandoffDeps): Promise<void> {
  const source = await deps.requestSource();
  if (source === null) return;                        // no flag: nothing mounts, nothing POSTs
  const row = createRow(source);                      // title + prefetchLine(null) slot + Close
  deps.mount(row.element);
  const sleep = deps.sleep ?? ((ms: number) => new Promise((r) => setTimeout(r, ms)));

  for (let attempt = 0; ; attempt += 1) {             // the sidecar may still be booting
    try { await deps.start(); break; }
    catch (error) {
      if (attempt >= 29) { row.detail(`could not start the GPU install: ${messageOf(error)}`); return; }
      await sleep(1000);
    }
  }

  const tick = async (): Promise<void> => {
    const status = await deps.read();
    row.detail(prefetchLine(status));                 // the Voice tab's own sentence, no new copy
    if (status.state === "running") setTimeout(() => void tick(), PREFETCH_POLL_MS);
    else row.finish();                                // terminal: GPU_RESTART_COPY is already in the string
  };
  void tick();
}
```

```powershell
# scripts/stage-release.ps1 — copy, never move; measure, never assume.
$version  = (Get-Content src-tauri/tauri.conf.json -Raw | ConvertFrom-Json).version
$setup    = "src-tauri/target/release/bundle/nsis/Allice_${version}_x64-setup.exe"
if (-not (Test-Path $setup)) { throw "missing $setup — run pnpm tauri build" }
$payloadManifest = 'core/dist-payload/1/manifest.json'
if (-not (Test-Path $payloadManifest)) { throw "missing $payloadManifest — run pnpm payload:build (pnpm bundle never builds the 2.47 GB payload)" }
$manifest = Get-Content $payloadManifest -Raw | ConvertFrom-Json
$onDisk   = Get-ChildItem core/dist-payload/1 -Recurse -File | Where-Object { $_.Name -ne 'manifest.json' }
if (($onDisk | Measure-Object Length -Sum).Sum -ne $manifest.totalBytes)  { throw "payload bytes != totalBytes" }
if ($onDisk.Count -ne $manifest.files.Count)                              { throw "payload count != manifest" }
# three-way drift guard: the .nsh labels must equal payload.py's constants and the manifest
Assert-NsisDefine 'ALLICE_PAYLOAD_VERSION' ([string]$manifest.version)
Assert-NsisDefine 'ALLICE_PAYLOAD_MB'      ([string][int][math]::Round($manifest.totalBytes / 1e6))  # decimal MB, like CUDA_PAYLOAD_MB=2474
Remove-Item release/payload, release/SHA256SUMS.txt -Recurse -Force -ErrorAction SilentlyContinue
New-Item release -ItemType Directory -Force | Out-Null
Copy-Item $setup release/                                                 # Allice_<version>_x64-setup.exe, byte for byte
Copy-Item core/dist-payload/1 release/payload/1 -Recurse                  # <source>/<version>/…: the shape install_cuda reads
# SHA256SUMS.txt: setup + payload/1/manifest.json + every payload file, sorted by path
```

## Validation Loop
L1 Syntax & Style
```bash
# version gate (node 1.0): the five files must agree on 0.1.1 and none may still say 0.1.0
Select-String -Path package.json,src-tauri/tauri.conf.json,src-tauri/Cargo.toml,core/pyproject.toml,core/allice_core/__init__.py -Pattern '0\.1\.0'   # expected: no output
Select-String -Path package.json,src-tauri/tauri.conf.json,src-tauri/Cargo.toml,core/pyproject.toml,core/allice_core/__init__.py -Pattern '0\.1\.1'   # expected: 5 lines
cd core && uv run ruff check .            # expected: clean (node 1.0 touches one literal + one assertion)
uv run mypy allice_core                   # expected: 150 files, clean
cd .. && pnpm typecheck                   # tsc --noEmit
pnpm exec biome check .                   # 102 files + the 3 new src/pages/chat files
cd src-tauri && cargo fmt --check && cargo clippy --all-targets -- -D warnings
# NSIS has no standalone linter: `makensis` during `pnpm tauri build` is the syntax gate, and its
# warnings are part of node 1.1's acceptance.
```
L2 Unit & Integration
```bash
cd core && uv run pytest -q                                   # 1524 passed / 15 deselected (unchanged)
uv run pytest -q -m "notepad or gpu"                          # 6 + 5, unchanged
pnpm vitest run                                               # 588 / 32 files + gpuHandoff.test.ts
cd src-tauri && cargo test                                    # 128 + the new handoff tests
```
L3 End-to-end
```bash
pnpm bundle                      # sidecar:build -> tauri build (forked NSIS) -> release:stage
Get-ChildItem release -Recurse -File | Select-Object FullName, Length
Get-FileHash release/*setup.exe; Get-Content release/SHA256SUMS.txt
git check-ignore -v release/     # -> .gitignore:NN:/release/   (proof, not an assumption)
git status --porcelain           # empty
# then the three installs of node 1.3 (ticked / payload-absent / already-installed) and `setup.exe /S`
```

## Anti-Patterns
- ❌ **Bumping only `tauri.conf.json`.** Five files hold `0.1.0` (`package.json:3`, `tauri.conf.json:4`, `src-tauri/Cargo.toml:3`, `core/pyproject.toml:3`, `core/allice_core/__init__.py:19`); the two locks follow from `cargo`/`uv`, never by hand. A partial bump makes the installer's name disagree with `/health` and the Diagnostics tab.
- ❌ **Retagging `v0.1.0` or tagging `v0.1.1` early.** `v0.1.0` stays on `b70fd93`; `v0.1.1` names the commit that carries this work and is created after it lands, never inside node 1.0.
- ❌ **Embedding the payload in the setup.** The ceiling is measured: `pnpm tauri build` died with `Internal compiler error #12345: error mmapping file (1659175640, 33554432) is out of range` at a 1 659 175 640 B setup. The payload ships beside the setup or not at all — never through `bundle.resources`, `externalBin` or `File /r`.
- ❌ **A second copy routine beside `install_cuda()`.** No NSIS `CopyFiles`, no PowerShell extraction into `%APPDATA%\Allice\payload\cuda\1`, no zip-then-write. Only `install_cuda()` writes that tree, so only it can write `.complete`.
- ❌ **A control that can fail after the click.** Enable it only on the three measured preconditions; if the manifest is present but corrupt, the failure must surface as `install_cuda`'s named, bounded error — never as a silent no-op or a success message.
- ❌ **Hiding the artifacts back under `src-tauri/target/`.** `release/` is the place a person looks; `target/` stays the build system's business and must keep its own artifact.
- ❌ **Claiming a compressed size that was not measured.** No `.zip`/`.7z`/SFX exists in this design, so no compression ratio is quoted anywhere — not in the plan, not in the docs, not in a comment.
- ❌ Don't add a second progress UI: reuse `prefetchLine`, `PREFETCH_POLL_MS` and `GPU_RESTART_COPY` from `tabs/voice.ts`.
- ❌ Don't add an event name, a capability entry or a `/voice/prefetch` field to make the hand-off work.
- ❌ Don't route the payload source through `RunAsUser`/`ShellExecuteW` and assume the environment survives; `Exec` from a `currentUser` install is the honest launch.
- ❌ Don't skip the silent-install regression because "the page is skipped anyway" — `/S` is the path CI-less maintainers use most.
- ❌ Don't hand-write `SHA256SUMS.txt`: generated by the same script that copies, so the two cannot drift.

## Assumptions
- The release version is **0.1.1** (GR-039), so `release/` stages `Allice_0.1.1_x64-setup.exe` and cannot be confused with the 0.1.0 build already installed on this machine. The payload's own version stays `1` (`payload/1/`), independent of the app version.
- The person installing copies the **whole** `release/` folder (setup + `payload/` + `SHA256SUMS.txt`), or at least the setup and `payload/` together. If they copy only the .exe, the control is disabled and says why — that is the designed outcome, not a bug.
- A `currentUser` NSIS install runs non-elevated, so `Exec` inherits the installer's process environment and starts Allice at the user's integrity level. `webviewInstallMode: embedBootstrapper` means the setup itself needs no network for WebView2.
- `%APPDATA%\Allice\payload\cuda\1` is the app's data home for the payload under every profile shape (Rust `roaming_root()` and Python `data_dir()` agree, `paths.py:67-72`), so an NSIS `$APPDATA` probe addresses the same directory the app writes.
- `core/dist-payload/1` is present on the release machine (it is, measured 2026-10-30: 23 files / 2 474 123 675 B on disk) and is never regenerated by `pnpm bundle`.
- The upstream `installer.nsi` at tag `tauri-cli-v2.12.4` is the template this CLI actually renders — the fork is pinned to the version in `package.json` (`@tauri-apps/cli` 2.12.4) and in `node_modules`.
- The reference machine has room for the duplicate payload (measured: 840 GB free on D:).

## Risks
- **A stale 0.1.0 setup beside the new one (low).** `src-tauri/target/release/bundle/nsis/` may still hold `Allice_0.1.0_x64-setup.exe` after node 1.0 builds 0.1.1. Mitigation: `stage-release.ps1` requires the resolved `Allice_<version>_x64-setup.exe` instead of globbing `*-setup.exe`, so the older file is ignored rather than making the match ambiguous, and it is never copied into `release/`.
- **A test left pinning the old literal (low).** `core/tests/test_diagnostics.py:144` hardcodes `0.1.0`; node 1.0 changes it to assert `__version__`, so a future bump cannot fail that test again. The frontend fixtures (`src/shared/api.test.ts:245`, `src/pages/settings/settings.ui.test.ts:467,2213`, `src/pages/chat/chat.backend.test.ts:278`) are self-consistent mock data that assert no product version and correctly stay as they are.
- **Fork drift (medium).** A CLI/bundler upgrade makes the 1 023-line fork stale, and a change to the finish-page block upstream would silently diverge. Mitigation: the header records tag + blob sha + line count; the diff against upstream is part of 1.1's acceptance; any future CLI bump is a node that re-derives the fork (name it in that node, not here).
- **Environment propagation (medium, mitigated by design).** The source travels as argv into the app, which seeds the env for its own sidecar — no dependence on the installer's environment surviving a token/ShellExecute launch. Residual: an *elevated* setup click (a user right-clicking "Run as administrator") would start Allice elevated via `Exec`; recorded, not fought, because `installMode: currentUser` normally prevents it.
- **Already-running app (low).** The installer cannot replace a locked `Allice.exe`, and a hand-off that reaches a running instance finds a sidecar whose source was already resolved. The row then shows the app's own honest detail rather than pretending; the normal path (app closed during install) is unaffected.
- **Corrupt-but-present payload (low).** The installer checks presence, not hashes — it cannot read 2.4 GB. `install_cuda`'s per-file size+sha256 check is what turns this into a named failure, and the Voice tab can retry; the finish page cannot.
- **Disk and time (low).** `release/payload` duplicates 2.47 GB and `install_cuda` writes another 2.47 GB into `%APPDATA%`; a 22-file copy of 2.4 GB over USB is minutes, not seconds. Progress is per-file and per-megabyte (`prefetch_job.py:238-247`), so it is visible rather than frozen.
- **`$EXEDIR` under a browser "Run" launch (low).** The setup lands in `%TEMP%` alone, so the control disables itself; the reason names the file it looked for.

## Implementation Notes
- **Where the version actually lives (verified 2026-10-31).** Five files carry it and all five move together: `package.json:3`, `src-tauri/tauri.conf.json:4` (Tauri takes the artifact name from this explicit field, not from `Cargo.toml`), `src-tauri/Cargo.toml:3` (the exe's product version), `core/pyproject.toml:3` and `core/allice_core/__init__.py:19`. The sidecar reports it from `__version__`: `GET /health` (`app.py:1787`), `GET /diagnostics`'s `sidecar.version` (`diagnostics.py:527`), the `backend.status` detail `f"allice-core {__version__}"` (`app.py:1236`) and the Diagnostics tab's `allice-core <version> · pid …` line (`src/pages/settings/tabs/diagnostics.ts:715`). The locks (`src-tauri/Cargo.lock:22`, `core/uv.lock:29`) are regenerated by `cargo`/`uv`, never hand-edited; `Cargo.lock:4573`'s `vswhom 0.1.0` is an unrelated crate. `scripts/build-sidecar.ps1` carries no version literal, so the frozen sidecar inherits the value at runtime. The payload version is a separate constant (`payload.py:80` `PAYLOAD_VERSION = "1"`) and does not move with the app. The only test that pins the literal is `core/tests/test_diagnostics.py:144`.
- **Why not a single-file payload and `tar.exe`.** Windows 10's bsdtar can read a zip, but `install_cuda` cannot: it opens `<source>/<version>/<path>` per manifest entry (`payload.py:245-272,404-430`). Extracting first would either duplicate 2.4 GB through an unverified writer or force extraction straight into the destination — the second is a second install routine and would let an unverified tree read as installed. The directory is the only container that keeps the manifest the trust root.
- **Why the hook file and the fork are both needed.** `installerHooks` is the only mechanism that delivers a file from our tree into the rendered script with an absolute path (`mod.rs:412-417`), and it is included at global scope (`installer.nsi:35-37`) where `Var` and `!macro` belong. The page hooks (`MUI_PAGE_CUSTOMFUNCTION_*`) are consumed by the first page macro that sees them, so they must be defined immediately before `MUI_PAGE_FINISH` — which only the template controls. Hence: one `!insertmacro` line in the fork, all logic in the hook file.
- **Why the RUN box is unset on click.** Two launches would show a second process that exits immediately (single instance), which reads as a bug. Our `Exec` *is* a launch of Allice, so ticking the GPU box already satisfies "run after install".
- **Why nothing in Python changed.** The hand-off reuses `POST /voice/prefetch` with `families:["cuda"]` and the source arrives through the documented env variable. `pytest` staying at 1524 is the regression signal that no contract moved.
- **Coupling to watch.** `ALLICE_PAYLOAD_VERSION`/`ALLICE_PAYLOAD_MB` in `allice-finish.nsh` mirror `payload.py:80,94`; node 2.1's `Assert-NsisDefine` is the guard, and it should be extended whenever a payload version lands.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-30 23:40] Sub-plan created for GR-037. Decisions of record: (1) the payload artifact is the **staged directory** `release/payload/1` (22 files, 2 474 120 478 B, manifest sha256 `EB58F06B…9601`), not an archive — `install_cuda()` reads only a directory or an http(s) base URL (`payload.py:162-177,245-272`), so a container would add an unverified write stage; no compressed size is designed around and none is claimed; the ~2 GB NSIS ceiling binds embedded content only, and nothing here is embedded. (2) `nsis.installerHooks` **exists** in this Tauri version (`tauri-utils` 2.10.2 `config.rs:942`, four macros at `:912-920`) but exposes **no finish-page hook**, so the checkbox requires the only supported page mechanism: `bundle.windows.nsis.template` (`config.rs:852`, bundler `mod.rs:354,645-649`) with a fork whose entire delta is one `!insertmacro ALLICE_GPU_FINISH_PAGE` before `!insertmacro MUI_PAGE_FINISH` (`installer.nsi:443`); all NSIS code lives in `nsis/allice-finish.nsh` delivered through `installerHooks`, because MUI's finish page is `PageEx custom` where a third control can only be created in custom SHOW (`Finish.nsh:432-433`) and read in custom LEAVE (`Finish.nsh:456-458`). (3) Ticking the box starts the installed app once with `--gpu-setup "<dir>"`; the app seeds `ALLICE_PAYLOAD_SOURCE` only when it is unset (preserving `sidecar.rs:612-620`) and runs the existing `cuda` job with the Voice tab's own `prefetchLine` — one progress vocabulary, one verifier. (4) `release/` is git-ignored, staged by `scripts/stage-release.ps1` from `pnpm bundle`, with the setup keeping Tauri's own filename so the copy is hash-identical, and `SHA256SUMS.txt` generated by the same script. — by: planner — basis: GR-037 + GR-036 + measured payload/setup figures + `tauri-utils` 2.10.2 source + `tauri-cli-v2.12.4` bundler/template source + tauri's bundled NSIS MUI2 finish page + `payload.py`/`prefetch_job.py`/`sidecar.rs`/`main.rs` reads 2026-10-30 · supersedes: none · approved-by: n/a
- R-002 [2026-10-31 00:10] Pre-flight answers folded into the plan: **release 0.1.1, stage refuses by name, full install cycles authorised, English finish-page copy.** (1) **Version** — the release moves 0.1.0 -> 0.1.1 and the new work is tagged `v0.1.1`; tag `v0.1.0` on `b70fd93` is untouched. Reason: at 0.1.0 the new setup would overwrite `release/Allice_0.1.0_x64-setup.exe` under the same name as the build already installed on this machine, so the two are indistinguishable. The bump is node **1.0**, placed first because 1.1's acceptance measures the setup's bytes and 1.3 compares artifacts; five files move together — `package.json:3`, `src-tauri/tauri.conf.json:4`, `src-tauri/Cargo.toml:3`, `core/pyproject.toml:3`, `core/allice_core/__init__.py:19` — and the two locks (`src-tauri/Cargo.lock:22`, `core/uv.lock:29`) follow from `cargo`/`uv`; `core/tests/test_diagnostics.py:144` stops pinning the literal. Consequence: 1.3(e) records the new setup's own bytes+sha256 and compares only the **< 1.2 GB** ceiling (GR-036's 159 827 390 B plus the new NSIS text are the only expected deltas), and 2.2 names `Allice_0.1.1_x64-setup.exe` while keeping the byte-identical clause. (2) **Missing payload** — `scripts/stage-release.ps1` refuses by name when `core/dist-payload/1/manifest.json` is absent, printing the missing path and `pnpm payload:build`; `pnpm bundle` never chains an implicit 2.47 GB payload build, and the setup matcher becomes the resolved `Allice_<version>_x64-setup.exe` rather than a `*-setup.exe` glob, so a leftover 0.1.0 setup cannot make the match ambiguous. (3) **Install evidence** — the tester may run the full real install set on this machine (ticked / payload-absent / already-installed / `/S`), including uninstall and reinstall over the installed 0.1.0: `%APPDATA%\Allice` survives uninstall byte-identically (SP-8 measured it) and the before/after tree hash is already node 1.3(d)'s acceptance. (4) **Copy** — the three new finish-page strings are English, matching the rest of that page and the Voice tab's GPU copy the hand-off reuses; the strings in this plan's pseudocode are the copy of record. `v0.1.1` is created on the commit that carries this sub-plan's work, never inside node 1.0. — by: planner — basis: GR-039 + user answers 2026-10-31 · supersedes: none · approved-by: user

CONFIDENCE: 8/10 — every mechanism is cited from source (config field, template include position, MUI page hooks, bundler path handling); the residual tenth is the fork compiling cleanly against this exact template and MUI's control name `$mui.FinishPage.Run` being stable across NSIS 3.x, both of which node 1.1 proves by building before anything else depends on it.
