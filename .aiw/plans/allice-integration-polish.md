# Sub-Plan: Allice Integration, Packaging & E2E Polish
> Slug: allice-integration-polish · Parent index: .aiw/global-plan.md · Status: Draft · Created 2026-10-23

## Why
Phase 6: ship it as one app. Verifies the full companion experience end-to-end (text, voice, avatar, memory, control, skills, webcam), packages the Python sidecar into a distributable Windows installer (NSIS) with a bundled sidecar binary, adds the first-run wizard and diagnostics, and tunes the cross-cutting polish items (streaming emotion tags, roaming cadence, tray states). This sub-plan closes every open thread from the earlier phases.

## Success Criteria
- [ ] Full E2E scenarios pass (scripted + manual): (1) cold start → wake word → spoken question → streamed spoken reply with synced avatar emotion; (2) multi-app computer task; (3) skill proposal → review → restart → silent run; (4) "what do you see?" webcam turn; (5) memory recall across restart.
- [ ] `pnpm tauri build` produces an NSIS installer; installing on a clean Windows 10 user profile launches the app with working tray, chat, voice, and avatar (sidecar bundled, no dev toolchain required).
- [ ] First-run wizard: welcome → VRM/model pick (with "skip, no avatar" path) → opencode subscription key check (base URL is preconfigured: `https://opencode.ai/inference/go/openai/v1` per GR-002; model-catalog sync lives in Settings → Models) → microphone/camera permission checks → done.
- [ ] Diagnostics page in Settings: health of sidecar/GPU (nvidia-smi summary), model endpoint reachability test, VRAM usage, recent errors log viewer, "copy diagnostics" button.
- [ ] Latency budget re-validated post-integration: p50 ≤800 ms voice reply target; regression logged if missed.
- [ ] README.md documents architecture, dev setup (pnpm/uv/toolchains), packaging, and safety model.
- [ ] All L1/L2 loops across the repo green (this is the repo-wide gate).

## What
Cross-cutting integration only — no new features except wizard/diagnostics/polish:
- **Bundling**: the Python sidecar becomes a single-file executable via PyInstaller (`allice-core.exe`), declared as Tauri `externalBin`; Rust spawn path switches from dev-mode `uv run` to the bundled sidecar in release (env-dependent choice preserved for dev).
- **Streaming emotion tags**: `reply.delta` mid-stream `[mood:...]` tags are now parsed live (chip appears when the tag streams in; final text stripped) — refining the R-002 approach of allice-core-chat if live parse proves cleaner.
- **Tray polish**: status-aware tray icon (idle / listening / thinking / speaking / camera-active / permission-pending); menu reordered by frequency of use.
- **Roaming cadence**: tuning defaults from avatar sub-plan settings based on observed feel; fade thresholds documented.
- **Auto-start (optional toggle)**: registry Run-key toggle in settings.
- **Failure telemetry (local)**: rotating error log with severity; diagnostics viewer.

## Context & References

### Documentation & References
```yaml
- url: https://v2.tauri.app/distribute/windows-installer/
  why: NSIS bundler config; WebView2 bootstrapper options (downloadBehavior) — required for clean-profile install
- url: https://pyinstaller.org/en/stable/
  why: onefile bundle of FastAPI/uvicorn + faster-whisper/kokoro/onnxruntime deps; --collect-all for packages with data files (onnx models NOT bundled — downloaded at first run to %APPDATA%\Allice\models)
- url: https://v2.tauri.app/develop/sidecar/
  why: externalBin naming convention ($BUNDLE target triple) and dev-vs-release binary selection
- file: .aiw/plans/allice-skeleton-shell.md
  why: repo conventions + tray/window labels — packaging must not rename/label-shift anything
- file: .aiw/plans/allice-core-chat.md
  why: sidecar spawn (dev via uv run) — this sub-plan ADDs the release path; PRESERVE dev path
- file: .aiw/plans/allice-voice-loop.md
  why: latency instrumentation + first-boot model warmup behavior to verify under packaged conditions
- file: .aiw/plans/allice-avatar-overlay.md
  why: overlay creation order + roaming settings to tune
- file: .aiw/plans/allice-computer-control.md
  why: audit trail + gate to verify in E2E
- file: .aiw/plans/allice-skills-vision.md
  why: skills lifecycle E2E target state
```

### Current Codebase Structure
```bash
# By execution of this sub-plan, all prior sub-plans have landed:
src-tauri/src/{main.rs, tray.rs, windows.rs, sidecar.rs, monitors.rs}
src/pages/{chat/, settings/, overlay/} + src/shared/{api.ts, settings.ts, catalog.ts}
core/allice_core/{app.py, agent.py, config.py, llm/, voice/, memory/, control/, skills/, vision/}
skills/   # git-versioned library
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/build.spec          # PyInstaller spec (onefile, hidden imports, exclude dev deps)
src-tauri/tauri.conf.json            # MODIFY: bundle.externalBin + NSIS config + WebView2 download behavior
src/pages/settings/wizard.ts         # first-run wizard (own window label "wizard", created on demand)
src/pages/settings/diagnostics.ts    # diagnostics tab
core/allice_core/diagnostics.py      # GPU/endpoint/VRAM probes, error-log tail
src/shared/errors.ts                 # frontend error funnel → local log
README.md
.aiw/plans/*                          # untouched
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (PyInstaller + onnxruntime/faster-whisper): hidden imports and data files (e.g., ctranslate2 DLLs, onnxruntime providers) need explicit --collect or hidden-import entries; test the bundled exe STANDALONE before wrapping in the installer.
# GOTCHA (PyInstaller onefile): startup extraction adds seconds on first run (temp extract) — acceptable at install, not per-click; consider onedir + NSIS folder instead if onefile cold start is >5 s (decision point at 2.2).
# GOTCHA (Tauri externalBin): dev path resolution differs from release; keep sidecar.rs choosing by cfg!(debug_assertions) — PRESERVE the dev uv-run path exactly.
# GOTCHA (NSIS + WebView2): choose downloadBehavior "embedBootstrapper" for offline-ish installs; a machine without WebView2 must get it installed before first run.
# GOTCHA (auto-start): HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run with the installed exe path; note tray-app + single-instance plugin interplay (second launch focuses existing).
# GOTCHA (emotion tags mid-stream): the tag may split across two deltas ("[mood:ha", "ppy:0.8]") — parse with a stateful tail buffer, never per-delta regex.
# PATTERN: do not change any event contract here — integration wiring only consumes existing SSE events; a needed contract change becomes a documented ruling + an edit to the owning sub-plan (with approval).
```

## Task Tree
## 1. Cross-feature E2E  [ ]  owner: tester
### 1.1. E2E scenario suite  [ ]  owner: tester
- accept: all five scripted scenarios pass; failures produce numbered defect reports referencing the owning sub-plan
- how: CREATE .aiw/e2e/scenarios.md (manual scripts with expected outcomes) + a pytest e2e harness for the sidecar-only portions (voice → agent → memory chain with fixtures)
### 1.2. Latency + VRAM budget check  [ ]  owner: tester
- accept: p50 voice reply ≤800 ms after final word over 10 turns; VRAM audio-resident ≤5.5 GB; grounding burst ≤8.5 GB; results logged
- how: run /voice/latency stats + nvidia-smi sampling during scenario (1); record in test report

## 2. Packaging  [ ]  owner: builder
### 2.1. Sidecar bundle  [ ]  owner: builder
- accept: `uv run pyinstaller build.spec` in core/ yields allice-core.exe that boots, prints ALICE_PORT, serves /health, loads whisper/kokoro from %APPDATA%\Allice\models cache
- how: CREATE core/allice_core/build.spec — onefile, hidden imports (ctranslate2, onnxruntime, uvicorn workers), exclude dev deps; model download at first sidecar boot only
### 2.2. Tauri bundle wiring  [ ]  owner: builder
- accept: release build spawns the bundled sidecar (externalBin), dev build still uses uv run; bundle produces installable NSIS setup
- how: MODIFY src-tauri/tauri.conf.json — externalBin "binaries/allice-core" + NSIS config (installerIcon, languages es/en, WebView2 bootstrapper); MODIFY src-tauri/src/sidecar.rs — cfg-split spawn; PRESERVE dev path
### 2.3. Clean-profile install test  [ ]  owner: tester
- accept: installer runs on a fresh Windows user profile; tray + chat + voice + avatar functional without dev tools; uninstall removes binaries (user data %APPDATA%\Allice retained by default with a checkbox)
- how: manual: install → launch → scenario (1) abbreviated; verify uninstaller behavior

## 3. First-run wizard  [ ]  owner: builder
### 3.1. Wizard flow  [ ]  owner: builder
- accept: fresh profile → wizard appears: key check + base URL entry → mic/camera device test buttons → VRM pick with skip → completes into chat; skipped items leave sane defaults and reminders in Settings
- how: CREATE src/pages/settings/wizard.ts — new window label "wizard" (on demand, serial rule); detect first-run via settings.json absent flag; MODIFY windows.rs accordingly

## 4. Diagnostics & polish  [ ]  owner: builder
### 4.1. Diagnostics page  [ ]  owner: builder
- accept: shows sidecar state, GPU name/VRAM, endpoint reachability (GET models), wake/tts model presence, last 50 error lines; copy-to-clipboard works
- how: CREATE core/allice_core/diagnostics.py + GET /diagnostics; CREATE tabs/diagnostics.ts
### 4.2. Streaming emotion tags (live)  [ ]  owner: builder
- accept: split-tag deltas handled by tail-buffer parser (unit test with adversarial splits); chip updates live; final strip confirmed
- how: MODIFY src/pages/chat/chat.ts + src/shared/ (tag parser util); MIRROR logic must match core/allice_core/llm/mood.py regex
### 4.3. Tray states + auto-start  [ ]  owner: builder
- accept: tray icon swaps by state (idle/listening/thinking/speaking/camera/pending); auto-start toggle writes/removes Run key and reflects status
- how: MODIFY src-tauri/src/tray.rs (icon states) + settings toggle → Rust command registry write

## 5. Docs & release  [ ]  owner: documenter
### 5.1. README + safety model  [ ]  owner: documenter
- accept: README covers architecture diagram (3-process reality), dev setup, packaging, trust ladder explanation, privacy posture (all-local audio, local embeddings, no vendor APIs beyond opencode-go)
- how: CREATE README.md — grounded strictly in the landed code; link .aiw/research/options-report.md as background
### 5.2. Release checklist  [ ]  owner: tester
- accept: checklist executed: version bumped, installer built + clean-profile test, E2E suite green, diagnostics exported, tag created
- how: run through the whole Validation Loop below end-to-end and record

## Implementation Blueprint

### Pseudocode (with CRITICAL details)
```rust
// src-tauri/src/sidecar.rs — dev/release split (PRESERVE dev path)
#[cfg(debug_assertions)]
fn spawn() -> Command { uv run python -m allice_core.main (working_dir core) }   // unchanged
#[cfg(not(debug_assertions))]
fn spawn() -> Command { bundled externalBin allice-core.exe next to the app exe }
```
```ts
// tag tail-buffer parser (shared) — CRITICAL: tags split across deltas
function feedDelta(buf: {tail: string}, delta: string): {visible: string} {
  // hold back a trailing partial "[mood:..." until resolved or provably not a tag; on "]" close → emit mood, strip from visible
}
```

## Validation Loop
L1: repo-wide: `pnpm biome check . && pnpm exec tsc --noEmit` (root) · `cargo fmt --check && cargo clippy -- -D warnings` (src-tauri/) · `uv run ruff check . && uv run mypy .` (core/)
L2: `pnpm vitest run` (root) · `uv run pytest -q` (core/) + `uv run pytest -q -m notepad` (core/, local hardware)
L3: `uv run pyinstaller build.spec` (core/) → `pnpm tauri build` → clean-profile install + abbreviated E2E
L3 (manual): full five-scenario E2E + latency/VRAM budget report

## Anti-Patterns
- ❌ Don't "fix" integration issues by changing other sub-plans' contracts silently — defects go back to the owning sub-plan as rulings (with user approval if semantics change).
- ❌ Don't bundle model weights (VRM/onnx) into the installer — download/cache at first run into %APPDATA%\Allice\models.
- ❌ Don't ship dev tooling (uv invocation) in the release spawn path.
- ❌ Don't treat the wizard as a wall — every step must be skippable with defaults.

## Assumptions
- NSIS is bundled with Tauri's CLI (it is); signing is NOT required for personal use (unsigned installer warning accepted).
- The five E2E scenarios cover the approved MVP definition (voice+avatar+memory+basic control per options-report §4).

## Risks
- PyInstaller packaging of the onnx/CUDA stack is the most brittle step — allocate slack; onedir fallback decision point exists.
- Unsigned installer SmartScreen warnings — acceptable for personal distribution; signing noted as future.

## Implementation Notes
- This sub-plan is the set-level gate: its L1 loops run across ALL sub-plan code. Failures here map back to owning sub-plans, not to local hacks.
- Records final defaults for roaming cadence and tray behavior as tunable settings — no magic constants.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:30] Sub-plan created — by: planner — basis: options-report.md Phase 6 + all sibling sub-plans' deferred items (bundling, wizard, diagnostics, tag-polish) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:30] Ruling: sidecar release path is PyInstaller externalBin while the dev path (uv run) is preserved verbatim under cfg(debug_assertions) — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-23 23:13] Minimal wording fix per GR-002: the first-run wizard no longer asks for the opencode base URL — it is confirmed and preconfigured (`https://opencode.ai/inference/go/openai/v1`); the wizard step is now the subscription-key check, model-catalog sync lives in Settings — by: planner — basis: GR-002 · supersedes: none · approved-by: user

CONFIDENCE: 8/10 — integration scope is well-defined and every item has an owner and a check; packaging brittleness (PyInstaller/onnx) is the main open risk with a documented fallback.
