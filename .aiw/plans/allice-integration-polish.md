# Sub-Plan: Allice Integration, Packaging & E2E Polish
> Slug: allice-integration-polish Â· Parent index: .aiw/global-plan.md Â· Status: Draft (refreshed 2026-10-29 against the as-built tree) Â· Created 2026-10-23

## Why
Phase 6: turn seven landed sub-plans into one shippable Windows app and close every thread the set still owes. Concretely: a sidecar that ships inside the installer so no dev toolchain is needed, a cross-feature E2E that proves the seams rather than the units, the four measured defects the control loop is still carrying, the first-run/diagnostics/tray surfaces that make an installed build usable by a person, documentation that describes what was built, and the dependency pass GR-010 deferred to exactly here. It is also the set-level gate: failures found here belong to the owning sub-plan, not to local patches.

## Success Criteria
- [ ] **Packaging.** `pnpm sidecar:build` then `pnpm tauri build` produces an NSIS `Allice_0.1.0_x64-setup.exe`. Installed on a Windows user profile with **no uv, no Python, no Node and no Rust**, Allice launches from the Start menu, the tray icon appears, chat answers a real `mimo-v2.6-flash` turn, the avatar renders, a voice turn completes after the wizard's "Prepare speech" step, and memory recalls a fact across a restart. Uninstalling removes the install directory and leaves `%APPDATA%\Allice` byte-identical.
- [ ] **Cross-feature E2E.** The offline journey test (`-m e2e`) passes in one run, and each of the five live scenarios is recorded PASS or BLOCKED-with-reason in `docs/e2e-runbook.md`; the packaged build's voice latency is sampled and reported against GR-005's `pipeline_ms` p95 â‰¤ 3600 ms (reported, never promised).
- [ ] **SP-6 criterion 1** is either **closed with evidence** (one task touching â‰¥3 apps, a terminal `task.done`/`task.error`, the charged/free arithmetic, the launched pids) or recorded as an **accepted gap** with the measured numbers and the named next lever. No third state.
- [ ] **Crash and channel defects.** Each of (a) a task ending with no terminal event when the sidecar restarts, (b) the restart killing the apps the task launched, (c) `uia.set_text` reaching a listing cell named `Name` instead of the dialog's `File name:`, and (d) the confirm window outliving its own decision has a regression test that fails before the fix and passes after; (b) additionally has a live proof that a Notepad started by a task survives a sidecar kill.
- [ ] **Copy debt.** `permissionStateLine` no longer claims the webcam switch is inert; the README describes the product as built (no wake word, no VRM, no roaming, every tab functional, memory on by default, current gate numbers); the global Goal line's "wake word" is escalated for the orchestrator; and `ALLICE_DATA_DIR` is honoured by the Rust settings store, so an isolated run leaves `%APPDATA%\Allice\settings.json` byte-identical.
- [ ] **Dependency hygiene.** `.github/dependabot.yml` exists for npm, cargo and uv; every alert is patched or recorded as unreachable/held with a reason **and a gate**; no entry on GR-010's do-not-bump list has moved.
- [ ] **All gates green** at or better than the recorded baselines: core **1380 pytest / 14 deselected**, mypy 139 files, ruff clean, `-m notepad` 6 passed; biome 90 files, tsc clean, **492 vitest / 30 files**; cargo fmt/clippy clean, **82 tests**.

## What
Integration, packaging and polish only â€” no new product capability except the wizard, diagnostics, tray states, auto-start and the model-acquisition path packaging makes unavoidable.

**Delivered elsewhere, therefore dropped from this sub-plan** (each with its evidence, so nothing disappears silently):
- **Wake word.** Removed by GR-004; entry is the global PTT hotkey, the tray *Listening* toggle and open-mic VAD (`src-tauri/src/tray.rs:6-9`, `core/allice_core/voice/__init__.py:22`).
- **VRM model pick + roaming cadence.** Replaced by the bundled Live2D pack and a fixed bottom-right anchor (GR-006/GR-007). `avatar.roam`/`roamIntervalSec` no longer exist; `settings.rs:346` says so.
- **Streaming emotion tags (old node 4.2).** The tag is transport, not content: `MoodStreamFilter` holds it back server-side so `reply.delta` never contains it (`core/allice_core/llm/mood.py:111-151`, README:141), and `reply.mood` is the only mood input to both the chat chip (`src/pages/chat/chat.ts:91`) and the overlay (`src/pages/overlay/main.ts:314`). A client-side mid-stream parser is impossible by construction â€” see R-011.
- **Camera tray indicator.** SP-7 delivered the icon swap (`tray.rs:47-48,160-204`); this sub-plan adds only the voice/pending variants (R-014).
- **"Only Models works" settings copy.** All six tabs are real (`src/pages/settings/shell.ts:21-30`).
- **Installer "retain user data" checkbox.** Not a Tauri NSIS feature without hooks; the uninstaller simply does not touch `%APPDATA%\Allice`. Stated in the docs instead of promised as a control.
- **800 ms p50 latency criterion.** Re-anchored by GR-005 to `pipeline_ms` p95 â‰¤ 3600 ms; the old figure measured hosted TTFT, not the pipeline.

**Kept and rewritten against the tree:**
- **Packaging**: PyInstaller **onedir** sidecar shipped through `bundle.resources` (not onefile through `externalBin` â€” R-005), a release spawn path that keeps the dev `uv run` path byte-identical, NSIS `currentUser` install, and a clean-profile install test.
- **Model acquisition** (new, unavoidable): `prefetch.py` is build-time only (`voice/prefetch.py:1-11`) and a packaged install has no uv, so an installed app cannot obtain whisper/Kokoro weights at all today. `POST/GET /voice/prefetch` closes that (R-016).
- **Cross-feature E2E**: one offline journey test over `create_app`'s injection seams (`core/allice_core/app.py:1111-1125`) plus a five-scenario live runbook executed on the installed build.
- **First-run wizard**: no base URL (GR-002), no key entry (env-only, `main.rs:16`), bundled Live2D pick instead of VRM, mic/camera checks, "Prepare speech".
- **Diagnostics**: a bounded error ring + `GET /diagnostics` (no file log exists â€” `main.py:75-79` logs to stderr only, and the supervisor keeps one line, `sidecar.rs:537-559`), plus a Diagnostics tab and auto-start.
- **Data-home parity**: the Rust settings store learns `ALLICE_DATA_DIR` (R-006, node 5.5), which is what makes an isolated live run leave `%APPDATA%\Allice\settings.json` untouched instead of restoring it by hand.
- **Tray states**: idle / listening / thinking / speaking / confirmation-pending, alongside SP-7's camera variant.
- **Copy & docs**: permissions state line, README, safety model, release checklist.
- **Dependency hygiene**: the GR-010 pass, re-mapped to the manifests as built.

**Branch 8 (GR-035):** the packaged run of 2026-10-30 measured five defects - a 3-app task that cannot find the window `uia.list_windows` reported, a failed dry run that is still accepted/promoted/run, self-triggered turns and a double turn per tray click, Portuguese facts for a Spanish conversation, and windows that do not reflow - and they are fixed here, before docs and release, rather than recorded as gaps.

## Context & References

### Documentation & References
```yaml
# MUST READ â€” include these in context window
- url: https://v2.tauri.app/develop/resources/
  why: map notation for directories (`"../dist-sidecar/allice-core/": "sidecar/"` copies the tree into $RESOURCE/sidecar/); `app.path().resolve("sidecar/allice-core.exe", BaseDirectory::Resource)`
  critical: list notation preserves directory structure, map notation with a directory target is what puts the onedir tree under one stable name

- url: https://v2.tauri.app/distribute/windows-installer/
  why: NSIS `installMode` (default `currentUser` â†’ %LOCALAPPDATA%, no admin), `webviewInstallMode: embedBootstrapper`, `nsis.languages`
  critical: do NOT add a `languages` array without checking NSIS's list; the default follows the OS language, which is what the reference machine wants

- url: https://v2.tauri.app/develop/sidecar/
  why: externalBin expects `binaries/<name>-<target-triple>`; the bundler strips the suffix and copies it next to the app exe (verified in tauri-bundler `copy_binaries`)
  critical: externalBin copies ONE file â€” an onedir tree cannot go through it (R-005)

- url: https://pyinstaller.org/en/stable/spec-files.html
  why: `Analysis(datas=..., hiddenimports=...)`, `COLLECT` for onedir
- url: https://pyinstaller.org/en/stable/hooks.html
  why: `collect_all(pkg)` â†’ (datas, binaries, hiddenimports); `copy_metadata(pkg)` for importlib.metadata consumers
  critical: never build the sidecar with --windowed/--noconsole: stdout IS the ALICE_PORT handshake (main.py:93, sidecar.rs:481-531)

- file: src-tauri/src/sidecar.rs
  why: :461-478 spawn() is uv-only (no cfg split); :708-743 core-dir resolution; :773-853 the kill-on-close job; :436-448 Session::drop
- file: src-tauri/src/settings.rs
  why: :63-75 roaming_root() is the ONLY Rust consumer of app.path().data_dir(); :184-187 an absent document is never created (the wizard's first-run signal)
- file: core/allice_core/paths.py
  why: :11-13 the docstring that becomes false once R-006 lands; :38 DATA_DIR_ENV; :67-72 data_dir()
- file: core/allice_core/voice/assets.py
  why: :59 ALLICE_ASSETS_DIR; :161-180 asset_roots() â€” `parents[3]/assets` is meaningless in a frozen build
- file: core/allice_core/control/uia.py
  why: :881-924 _set_text_job; :897-903 the dialog-scoped listing guard; :1129-1159 _is_listing_cell; :1247-1297 _find_control; :1300-1314 _preference; :123 UIA_TIMEOUT_SECONDS
- file: core/allice_core/control/apps.py
  why: :309-334 _spawn is the only process creation in control/ and passes no creation flags
- file: core/allice_core/control/planner.py
  why: :178 MAX_TASK_STEPS=12; :187 MAX_TASK_REFUSALS=6; :198 MAX_TASK_ERRORS=6; :240 _FREE_OUTCOMES={"denied","error"}; :1105-1127 _spent()
- file: core/allice_core/control/service.py
  why: :412-440 pending/resolve; :470-499 start_task (task ids live only in memory)
- file: core/allice_core/control/gate.py
  why: :294-318 the request leaves the queue in the waiter's finally, after the future resolves
- file: src/pages/confirm/confirm.ts
  why: :198-222 poll-and-close; :325-354 choose(); :337-343 any non-ok reply re-enables both buttons
- file: src/pages/confirm/confirmApi.ts
  why: :254-278 decideRequest â€” only 409 is "already answered"; 404 is a plain failure
- file: src/pages/chat/taskPanel.ts
  why: :120-139 startTask sets data-state="running"; :188-202 setFooter; :396-410 attachTaskPanel's four task.* subscriptions
- file: src/shared/api.ts
  why: :230-239 SUPERVISOR_EVENT + SupervisorStatus; :267-277 BackendClientOptions.watchSupervisor; :535-562 onSupervisor; :662-673 connect/on
- file: src/pages/settings/tabs/permissions.ts
  why: :82-90 permissionStateLine â€” the sentence GR-030 says is false for the webcam switch
- file: core/allice_core/voice/prefetch.py
  why: :1-11 "at build time â€” the runtime never downloads"; :109-188 the two downloaders
- file: core/allice_core/app.py
  why: :1111-1125 create_app's injection seams (voice/memory/control/skills/webcam/model_provider/bus) â€” the E2E harness's only tool
- file: README.md
  why: :5-9 status, :21-22 "no bundled sidecar", :68-88 stale gate table, :130-154 IPC table, :202-218 "only persisted state", :233-249 "only Models is functional", :392-402 roadmap
```

### Current Codebase Structure
```bash
# verified 2026-10-29
src-tauri/
â”œâ”€â”€ Cargo.toml                 # tauri 2.x, windows-sys 0.61 (JobObjects + WindowsAndMessaging), no externalBin
â”œâ”€â”€ tauri.conf.json            # bundle: targets "all", icons only â€” NO externalBin, NO resources, NO windows.nsis
â”œâ”€â”€ capabilities/{default,overlay,confirm}.json
â””â”€â”€ src/{main,sidecar,settings,tray,triggers,windows}.rs
src/
â”œâ”€â”€ shared/{api,settings,catalog,avatar}.ts
â””â”€â”€ pages/{chat,settings,overlay,confirm}/
core/
â”œâ”€â”€ pyproject.toml             # 22 runtime deps; dev group: httpx/mypy/pytest/pytest-asyncio/ruff â€” NO pyinstaller
â”œâ”€â”€ uv.lock                    # 112 packages (was 85 when GR-010 mapped it)
â””â”€â”€ allice_core/{app,agent,config,main,paths}.py + {llm,voice,memory,control,skills,vision,ipc}/
scripts/{generate-icons,generate-tray-icon}.ps1
assets/icons/                  # 32x32, 128x128, icon.ico, tray-camera-32x32.png
public/{live2d,models/allice}/ # Live2D runtime + the bundled pack (embedded by Vite)
.github/                       # ABSENT â€” no dependabot.yml, no CI, no SECURITY.md, no CODEOWNERS
```

### Desired Structure (files to add/modify)
```bash
core/allice_entry.py                 # frozen entry: calls allice_core.main.main()
core/allice-core.spec                # PyInstaller onedir spec (collect_all for the ML stack)
core/allice_core/diagnostics.py      # bounded error ring + GPU/endpoint probes
core/allice_core/voice/prefetch_job.py  # POST/GET /voice/prefetch job (R-016)
core/tests/e2e/test_journey.py       # marker: e2e (deselected by default)
core/tests/control/test_restart.py   # breakaway + terminal-event regression (Python half)
docs/e2e-runbook.md                  # the five live scenarios + evidence slots
docs/release-checklist.md            # version, build, install, E2E, tag
scripts/build-sidecar.ps1            # freeze (onedir) + stage core/dist-sidecar for bundle.resources
scripts/measure-task.py              # charged/free arithmetic from audit.jsonl
.github/dependabot.yml               # npm /, cargo /src-tauri, uv /core
.github/SECURITY.md, .github/CODEOWNERS
src/pages/settings/tabs/diagnostics.ts  # 7th tab: health, GPU, endpoint, models, errors, startup
src/pages/settings/wizard.ts         # first-run wizard (own window label "wizard")
src-tauri/src/diagnostics.rs         # registry Run-key + diagnostics commands
assets/icons/tray-{listening,thinking,speaking,pending}-32x32.png
# MODIFY: src-tauri/src/{sidecar,settings,main,tray,triggers,windows}.rs, tauri.conf.json,
#         package.json, src/shared/api.ts, src/pages/chat/{chat,taskPanel}.ts,
#         src/pages/confirm/confirm.ts, src/pages/settings/tabs/permissions.ts,
#         core/allice_core/{app.py,control/uia.py,control/apps.py,paths.py},
#         core/pyproject.toml, README.md
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (Tauri externalBin): it copies a SINGLE file and strips the target-triple suffix. An onedir
# PyInstaller tree cannot be expressed as externalBin; use bundle.resources with a directory target.

# GOTCHA (PyInstaller + stdout): --windowed/--noconsole removes the console streams, and the
# ALICE_PORT handshake travels on stdout (main.py:93). The sidecar exe must keep stdout; the
# console window is suppressed by the RUST spawn (CREATE_NO_WINDOW, sidecar.rs:85), not by the freeze.

# GOTCHA (PyInstaller + ML): onnxruntime-gpu, ctranslate2, fastembed and kokoro-onnx ship DLLs and
# data files that static analysis misses. Use collect_all() per package and prove the freeze with a
# standalone run (ALICE_PORT line + /health 200), never by "the build exited 0".

# GOTCHA (frozen asset paths): voice/assets.py:169 resolves `Path(__file__).parents[3]/assets`,
# which points inside the bundle once frozen. Set ALLICE_ASSETS_DIR from the release spawn instead of
# changing Python (R-017).

# GOTCHA (onefile): every launch extracts the whole tree to %TEMP%\_MEIxxxx. With the CUDA wheels
# that is ~1.5 GB per launch against a 20 s CONNECT_CEILING (sidecar.rs:63).

# GOTCHA (NSIS): default installMode is currentUser -> %LOCALAPPDATA%, no admin. `targets: "all"`
# also builds an MSI, which needs the WiX toolset downloaded on first build.

# GOTCHA (job objects): a child inherits its parent's job unless it is created with
# CREATE_BREAKAWAY_FROM_JOB *and* the job allows it (JOB_OBJECT_LIMIT_BREAKAWAY_OK). Without the flag
# CreateProcess fails with ERROR_ACCESS_DENIED, so Rust must change first (R-009).

# GOTCHA (UIA timeout): asyncio.wait_for abandons the worker thread; the COM call keeps running
# (uia.py:363-379). The 8 s bound is a latency bound, NOT a crash guard â€” never claim it fixes a
# process loss.

# GOTCHA (restart): the new sidecar gets a NEW port and knows nothing about the old process's task
# ids (service.py keeps them in memory). A task cannot be re-attached; it can only be failed honestly.

# GOTCHA (data home): Python's data_dir() honours ALLICE_DATA_DIR and expanduser()s it; Rust's
# roaming_root() ignores it and would not expand `~`. Both must agree or two processes read different
# settings documents (paths.py:11-13 says exactly this today).

# GOTCHA (pytest markers): addopts uses --strict-markers and excludes gpu/embedding/live/notepad
# (pyproject.toml:151-171). A new `e2e` marker must be declared or collection fails.

# GOTCHA (vitest): include is `src/**/*.test.ts` (vitest.config.ts) â€” a new test outside src/ is
# silently not run.

# GOTCHA (biome): scoped away from src-tauri/, core/, assets/ and .aiw/; a new docs/*.md is not linted.
```

## Task Tree
> 7 branches / 29 nodes (R-018 corrected R-004's 27 to 28: the `ALLICE_DATA_DIR` fix needed its own node, 5.5; R-020 adds 4.5, the sandbox's frozen entry).
> Branch 4 (packaging) is deliberately independent of branch 1/2 (control-loop reliability); only the
> live E2E (3.3) and the release checklist (6.3) wait for both.
> Branch 8 (2026-10-30, GR-035) adds **6 nodes, 8.1-8.6**: the five defects the packaged E2E measured
> (2.2/3.3's run on the installed build), then the branch gate that rebuilds and re-runs. Total: **8
> branches / 35 nodes**. Nodes 6.2, 6.3 and 7.5 wait behind branch 8, because the README's "Known
> limitations" and the release checklist must describe the fixed tree.

## 1. Control-loop reliability â€” the four measured defects  [x]  owner: builder
### 1.1. `uia.set_text` must resolve the element's owning dialog, not the resolved window  [x]  owner: builder
- accept: (a) an offline fake-tree test proves that a write addressed to the **owner window** by a name that only a listing cell carries (`"Name"`) returns `status="error"`, `data.listingCell=true`, and names the dialog's `Edit "File name:" [1001]`; (b) the live `-m notepad` test opens Save As and proves the refusal *and* that writing to `File name:` still succeeds; (c) `_get_text_job` still reads a listing cell (that stays legitimate) and `_click_job`'s zero-area guard is unchanged; (d) the stopping call from GR-032 is quoted in the worklog with its new answer.
- how: MODIFY core/allice_core/control/uia.py â€” add `_owning_dialog(node)` (bounded ancestry walk, same stop rules as `_is_listing_cell`) and use it in `_set_text_job` in place of `_is_dialog(hit)`; make a listing cell lose the exact-name tie in `_preference` when a non-listing value-bearing control matches, and refuse when the only match is a listing cell inside any dialog â€” PRESERVE `_find_control`'s automation-id â†’ exact â†’ substring order and the "one resolver for get and set" rule. MODIFY core/tests/control/test_uia.py + test_uia_notepad.py.

### 1.2. A task whose sidecar restarts must end as *interrupted*, not stay "running"  [x]  owner: builder
- accept: (a) a vitest drives a fake backend through `task.started` + `task.step`, then a supervisor status with a **different port**, and asserts the panel shows an interrupted footer, `data-state="error"`, and ignores a later `task.step` for that id; (b) a `reconnecting` status with the **same** port does not interrupt; (c) a task started after the reconnect paints normally; (d) no new SSE event name is added and `api.ts`'s allow-list is untouched.
- how: MODIFY src/shared/api.ts â€” forward the raw `SupervisorStatus` (add `onSupervisor(handler)` to `BackendClient`, reusing what `onSupervisor` at :535-562 already receives); MODIFY src/pages/chat/taskPanel.ts â€” record the port a task started under and add `markInterrupted(root, detail)`; MODIFY src/pages/chat/chat.ts â€” wire the two. Copy rule: "the backend restarted; this task's outcome is unknown" â€” never claim it failed.

### 1.3. Applications launched by a task must survive a sidecar restart  [x]  owner: builder
- accept: (a) a Rust unit test asserts the job's `LimitFlags` are `KILL_ON_JOB_CLOSE | BREAKAWAY_OK`; (b) a Python test asserts `_spawn` passes `creationflags=CREATE_BREAKAWAY_FROM_JOB` and retries with `0` on `OSError`/`PermissionError`, recording which path ran; (c) the live proof: a task launches Notepad, the sidecar interpreter is killed, Notepad is still there and the supervisor restarts; (d) the skill sandbox's tree-kill test (`TREE_REPEATS = 10`) stays green â€” a skill child must still die with the job.
- how: MODIFY src-tauri/src/sidecar.rs â€” add `JOB_OBJECT_LIMIT_BREAKAWAY_OK` in `limit_kill_on_close` and say in the doc comment that only a child that asks (one function, `apps._spawn`) leaves the job; MODIFY core/allice_core/control/apps.py â€” `_spawn` gains the flag; CREATE core/tests/control/test_restart.py for the `creationflags` assertions and the pid-survival helper; MODIFY core/tests/control/test_apps.py only where it pins `Popen`'s arguments.

### 1.4. The confirm window must not outlive its own decision  [x]  owner: builder
- accept: (a) a vitest proves that after any terminal outcome â€” 200, 409, 404, or the request leaving the queue â€” the page reaches a closed/waiting state and **both buttons are permanently disabled**; (b) a pytest proves `GET /control/pending` no longer lists a request once `POST /control/requests/{id}` answered it, within one event-loop turn (not "eventually"); (c) the measured mechanism is recorded in the worklog (which of the two halves actually reproduced GR-030's window), and only the half that reproduced is changed; (d) `gate.resolve`'s "first answer wins" semantics are unchanged.
- how: MODIFY src/pages/confirm/confirm.ts â€” treat 404 and a 409 as terminal, latch `sending` after a recorded answer, and never re-enable the buttons after a terminal status; MODIFY core/allice_core/control/gate.py OR control/service.py only if (c) shows the queue retains a decided request â€” PRESERVE the 409/404 status-code contract in app.py:2128-2152.

### 1.5. Branch gate: full core gate + the live restart proof  [x]  owner: tester
- accept: ruff clean Â· mypy 139+ files Â· `pytest -q` green Â· `-m notepad` 6 passed Â· biome/tsc/vitest/cargo green Â· the live proof recorded with pids before/after the kill and the panel's interrupted row captured.
- how: run the whole Validation Loop's L1/L2 as written; then, on the reference machine: start a task that launches Notepad (`app.launch("notepad")`), note the Notepad pid, kill the sidecar's interpreter (`taskkill /PID <interpreter> /F`), wait for `connected` on a new port, and capture (i) Notepad still in the process list, (ii) the panel's interrupted footer, (iii) `sidecar_status.restarts`. Record the four artefacts in the worklog â€” do not edit files.

## 2. SP-6 criterion 1 â€” the three-application task  [x]  owner: tester
### 2.1. Measurement harness for one task's budget arithmetic  [x]  owner: builder
- accept: `scripts/measure-task.py <taskId>` reads `audit.jsonl` + a saved SSE log and prints per-call `tool`, `outcome`, `charged`, then the totals (calls / charged / free) and the terminal event; run against GR-032's (b) rows it reproduces **23 calls / 11 charged / 12 free**; it uses the shipped `planner._spent`, never a re-implementation.
- how: CREATE scripts/measure-task.py â€” resolve tool specs from `allice_core.control.registry`, call `_spent(spec, args, observation)`, group by `taskId`; CREATE docs/e2e-evidence/ (git-ignored raw logs, quoted excerpts in the docs).

### 2.2. One bounded live attempt at scenario (g)  [ ]  owner: tester
- accept: exactly one attempt at a natural-language task touching **â‰¥3 applications**, with the fixes of branch 1 in place; the run records: every call and its charge, whether a terminal event arrived, the launched pids, the three apps actually reached, and â€” if it stops â€” the stopping call verbatim. The only permitted mid-run lever is GR-023/GR-031 point 3: if the measured cost exceeds `MAX_TASK_STEPS = 12` with no failed/refused calls charged, the ceiling may rise to the smallest value that fits with one action of headroom, capped at 20, and the new value is recorded.
- how: run on the reference machine with the subscription key set; drive the task from the chat composer's **Run as task** (`chat.ts:16`), not an HTTP script, so the panel is part of the evidence; save the audit rows and the SSE log for 2.1.

### 2.3. Record the verdict  [x]  owner: documenter
- accept: this sub-plan and the worklog carry either "criterion 1 CLOSED" with the three apps, the terminal event, the charged/free numbers and the pids, or "ACCEPTED GAP" with the same numbers plus the next lever named; SP-6's criterion 1 is quoted, never restated; no code changes in this node.
- how: MODIFY .aiw/plans/allice-integration-polish.md (Implementation Notes) + .aiw/worklogs/allice-integration-polish.md â€” append, never rewrite.

## 3. Cross-feature E2E  [~]  owner: tester
### 3.1. Offline journey test over the app's own seams  [x]  owner: builder
- accept: `core/tests/e2e/test_journey.py` (marker `e2e`, deselected by default) runs in one process and covers, in order: chat turn â†’ memory write â†’ retrieval on the next turn; a control task â†’ `skill.proposal` â†’ accept â†’ run under the runner; a webcam turn with a fake capture; a restart simulation proving a fact survives (same data home, new app instance); every event the journey relies on is asserted on the bus, and the whole module finishes in < 60 s with no network.
- how: CREATE the module + declare the `e2e` marker in core/pyproject.toml; build the app with `create_app(settings_provider=..., model_provider=..., voice=..., memory=..., control=..., skills=..., webcam=...)` â€” MIRROR the fake wiring already used by core/tests/control/test_control_api.py and core/tests/memory/test_api.py rather than inventing a new harness; PRESERVE the autouse `_isolated_data_home` fixture.

### 3.2. Live runbook for the installed build  [x]  owner: documenter
- accept: `docs/e2e-runbook.md` lists the five scenarios with preconditions, exact steps, the evidence each step must leave (event, audit row, file, screenshot slot) and a PASS/BLOCKED/FAIL line per scenario; scenario 1 is re-cut to PTT/VAD (no wake word), scenario 3 is the SP-7 proposal loop, scenario 2 is SP-6's multi-app verdict.
- how: CREATE docs/e2e-runbook.md â€” grounded in the landed behaviour, not the 2026-10-23 draft; link the SP-6 and SP-7 worklogs as prior evidence.

### 3.3. Execute the runbook on the installed build  [~]  owner: tester
- accept: every scenario PASS or BLOCKED-with-reason; the packaged build's 10-turn voice sample reports `pipeline_ms` p50/p95 against GR-005's 3600 ms; the report names the model that actually served each live call (`mimo-v2.6-flash` per GR-003/GR-009); results land in docs/e2e-runbook.md and the worklog.
- how: run against the installer from 4.4; use `uv run pytest -q -m live tests/control/test_image_capability.py -s` only for the image-capability re-check if a scenario needs it.

## 4. Packaging  [ ]  owner: builder
### 4.1. Freeze the sidecar as an onedir bundle  [x]  owner: builder
- accept: `uv run pyinstaller allice-core.spec` (in `core/`) yields `dist-sidecar/allice-core/allice-core.exe`; run standalone it prints exactly one `ALICE_PORT=<n>` line, answers `/health` 200, and loads whisper + Kokoro from `%APPDATA%\Allice\models`; the `assets/vad` graph is reachable through `ALLICE_ASSETS_DIR`; no `--windowed`/`--noconsole`. **(R-020) The tree this produces is the installer's CPU shape, and both device paths are proven on it:** it carries **no `nvidia/` tree and no `onnxruntime/capi/onnxruntime_providers_cuda.dll`**, so standalone with no payload it reports `sttDevice:"cpu"`, `sttComputeType:"int8"` and the detail `whisper medium int8 on cpu (CPU fallback: degraded)` (`stt.py:148-156,324-392`), Kokoro's session reports `providers:["CPUExecutionProvider"]` through the existing log line (`tts.py:550-562`), `/health` stays 200 and no load raises; the measured tree is **≤ 0.5 GB** — the CUDA build was 3 364 975 347 B / 1 259 files, and the `nvidia` tree (2 456.3 MB) plus the 358.4 MB GPU `onnxruntime` contribution are exactly what leave it — with bytes, file count and freeze time recorded in the worklog; the **same exe**, launched with a payload already staged under `%APPDATA%\Allice\payload\cuda\<version>\` (hand-copied from `core/dist-payload/1`, the exact tree 4.2 installs), loads whisper on **CUDA int8** (`sttDevice:"cuda"`), which is the only proof that the download earns its 2.4 GB; `.gitignore` ignores `core/dist-sidecar/` and `core/build/`, so `git status` shows neither the bundle nor PyInstaller's work directory.
- how: CREATE core/allice_entry.py (calls `allice_core.main.main()`), core/allice-core.spec (onedir `COLLECT`, `collect_all` for onnxruntime/ctranslate2/fastembed/kokoro_onnx/misaki/phonemizer/sounddevice/pywinauto/comtypes/cv2/pyautogui, `copy_metadata` for the packages that read it), scripts/build-sidecar.ps1; MODIFY core/pyproject.toml â€” add `pyinstaller` to the `dev` group only. **(R-020)** MODIFY core/allice-core.spec — REMOVE `"nvidia"` from `COLLECT_ALL` and the `"nvidia"` hiddenimport, and drop every `binaries`/`datas` entry whose basename is `onnxruntime_providers_cuda.dll` (keep `onnxruntime_providers_shared.dll`; `onnxruntime`, `ctranslate2` and every other package stay collected exactly as today). Do **not** try to install the CPU `onnxruntime` wheel instead: `pyproject.toml:72-77`'s `exclude-dependencies = ["onnxruntime"]` exists because the two distributions collide in `site-packages`, so the CPU shape is reached by not shipping the CUDA provider, not by a second venv and not by a lockfile change. MODIFY scripts/build-sidecar.ps1 — `$requiredFiles` drops the two `nvidia/...` entries and gains two **negative** assertions (`nvidia/cublas/bin/cublas64_12.dll` and `onnxruntime/capi/onnxruntime_providers_cuda.dll` must be absent), so a spec edit that forgets the filter fails the build instead of shipping 2.8 GB; the total it prints is the number the accept line quotes. MODIFY .gitignore — `core/dist-sidecar/` and `core/build/` under the Python section (measured 2026-10-29: neither is ignored, and the tree is 3.13 GB untracked).

### 4.2. A model-acquisition path the installed app can actually use  [x]  owner: builder
- accept: `POST /voice/prefetch` starts one job (`{"state":"running"}`) and is idempotent while running; `GET /voice/prefetch` reports `idle|running|done|error` plus the per-family state (whisper/kokoro/**cuda**) and a bounded `detail`; it never runs automatically, at boot or on a settings change; `voice/enabled` is not required to prefetch; a second POST while running returns the same job; the routes are testable offline with `prefetch()` monkeypatched. **(R-020) The `cuda` family is the download 4.1 left out of the installer:** (a) **source** — one env var, `ALLICE_PAYLOAD_SOURCE`: `https://`/`http://` is a base URL and every manifest entry is fetched as `<base>/<version>/<path>`; anything else is a filesystem path (absolute, or relative to the process CWD and documented as dev/test-only, the same rule 5.5 gives `ALLICE_DATA_DIR`) and every entry is copied from `<path>/<version>/<path>`. The release spawn always sets it (4.3) and a dev run falls back to `core/dist-payload`; no URL is compiled in and there is no other configuration. (b) **artifacts** — `<source>/<version>/manifest.json` lists every file with `path`, `size` and `sha256`, generated by `scripts/build-payload.ps1` from the build venv's `site-packages/nvidia`; the six subtrees are exactly `stt.py:218-225`'s `_CUDA_DLL_SUBDIRS` (`cublas`, `cudnn`, `cuda_nvrtc`, `cuda_runtime`, `cufft`, `curand`) and `totalBytes` is the sum of what it lists (**2 456.3 MB** as measured inside the 3 364 975 347 B bundle), which the control names before it starts. (c) **destination** — `%APPDATA%\Allice\payload\cuda\<version>\nvidia\<package>\bin\…`, i.e. `paths.data_dir()/"payload"/"cuda"/<version>`: a sibling of `models/` (the whisper/Kokoro weights) inside the data home the uninstaller leaves alone, with the `nvidia/<package>/bin` layout preserved verbatim because that is what `register_cuda_libraries` walks. (d) **verification** — each file is written to `<dest>/.tmp/<name>.part`, then `size` and `sha256` are compared with the manifest, then `os.replace` puts it in place; a mismatch deletes the part file and ends the family `error` naming the file; a family is `done` only when every entry verifies **and** a `.complete` marker carrying the manifest's own sha256 exists, so a half-downloaded payload can never read as installed; the manifest is the trust root (TLS for a URL, the file itself for a path) and no signature scheme is claimed. (e) **apply** - `register_cuda_libraries()` takes the installed payload's `nvidia/` directory as one more location (lazy import, the same `nvidia/<package>/bin` walk, the same `PATH` + `os.add_dll_directory` pair, the same `_cuda_registered` latch at `stt.py:182-186,227-229`), so a payload that lands while the sidecar runs cannot take effect: the job sets `restartRequired:true` on `cuda` `done`, the UI says "Quit and reopen Allice to use GPU speech", and nothing restarts the sidecar by itself. (f) **surface** — the same job and the same routes: the Voice tab keeps "Prepare speech" (whisper + kokoro) and gains one explicit "Add GPU acceleration (2 456 MB)" control that POSTs `{"families":["cuda"]}`; `families` is optional and defaults to `["whisper","kokoro"]`, so no multi-GB transfer starts by accident and 5.1's wizard step keeps meaning speech only; nothing downloads at boot, at first launch, on a settings change or after a voice failure — the only trigger is a POST, and a build with no source configured answers `error` with the value it looked for.
- how: CREATE core/allice_core/voice/prefetch_job.py; MODIFY core/allice_core/app.py â€” two closures inside `create_app` beside the other `/voice/*` routes, no new SSE name, no new CORS method; MODIFY src/pages/settings/tabs/voice.ts â€” a "Prepare speech" button with the same job-state copy. **(R-020)** CREATE core/allice_core/voice/payload.py — `payload_source()`, `load_manifest()`, `install_family()` (stream-or-copy to `.part`, verify, `os.replace`, write `.complete`), `cuda_roots() -> tuple[Path, ...]`, `cuda_state()`; MIRROR `prefetch.py:89-96`'s `UrlOpener` seam so a URL source and a directory source are both testable with no network. MODIFY core/allice_core/voice/prefetch_job.py — the job gains the `cuda` family and `restartRequired`; the three families run in a fixed order (cuda, whisper, kokoro) and one failing family does not cancel the others. MODIFY core/allice_core/voice/stt.py - INJECT the payload root into `locations` before the `_CUDA_DLL_SUBDIRS` walk at `stt.py:194-206`: build `locations` from `find_spec("nvidia")` exactly as today, then `locations += [str(root) for root in cuda_roots()]`, where `cuda_roots()` returns the payload's **`nvidia/` directory** (`<dest>/nvidia` - the same level `find_spec("nvidia")` reports as its location, so the existing `Path(location)/package/leaf` walk finds `<dest>/nvidia/cublas/bin` with no new rule); a failed `find_spec` must no longer `return ()` before the payload roots are appended; the lazy `from allice_core.voice.payload import cuda_roots` sits inside the function (exactly like the `faster_whisper` import at `stt.py:240`). PRESERVE the signature, the `_CUDA_DLL_SUBDIRS` walk, the `PATH`/`add_dll_directory` pair and the idempotence latch. CREATE scripts/build-payload.ps1 — stage `core/dist-payload/1/nvidia/<package>/bin/...` from the venv's `site-packages`, hash every file, write `manifest.json`, print the total; MODIFY package.json — `"payload:build"`. MODIFY src/pages/settings/tabs/voice.ts — the GPU control with its size, the `restartRequired` line, and the same job-state copy as "Prepare speech".

### 4.3. Tauri bundle wiring: resources, NSIS, release spawn  [x]  owner: builder
- accept: `tauri.conf.json` declares `bundle.resources` (the onedir tree â†’ `sidecar/`, `assets/vad` â†’ `assets/vad`), `bundle.targets: ["nsis"]`, and `bundle.windows.webviewInstallMode: {type: "embedBootstrapper"}`; the release build spawns `<resource_dir>/sidecar/allice-core.exe` with `ALLICE_ASSETS_DIR=<resource_dir>/assets` and **no** `ALLICE_DATA_DIR`; the dev build's `uv run` path is byte-identical (a source test pins both branches); `pnpm tauri build` produces `Allice_0.1.0_x64-setup.exe`; the bundle contains no `core/` sources. **(R-020)** The release spawn also sets `ALLICE_PAYLOAD_SOURCE` — the inherited `ALLICE_PAYLOAD_SOURCE` when it is set and non-empty, else `<resource_dir>/payload` — so an installed build has a discoverable source with no URL compiled in, and a local copy can simply be dropped into the install directory; the dev branch gains nothing (still `uv run`, still byte-identical). `pnpm tauri build` must now run **`makensis` to completion**: the measured failure `Internal compiler error #12345: error mmapping file (1659175640, 33554432) is out of range` must not recur, the produced setup is **< 1.2 GB** (the failed one was 1 659 175 640 B), and its size and sha256 are recorded in the worklog.
- how: MODIFY src-tauri/tauri.conf.json; MODIFY src-tauri/src/sidecar.rs â€” `spawn` takes the `AppHandle`, `#[cfg(debug_assertions)]` keeps `uv run` + `core_dir`, `#[cfg(not(debug_assertions))]` resolves the resource and sets the env; MODIFY package.json â€” `"sidecar:build"`, `"bundle": "pnpm sidecar:build && pnpm tauri build"`. **(R-020)** MODIFY src-tauri/src/sidecar.rs — `bundled_command(exe, assets)` gains a third argument (the payload source) and one `command.env(PAYLOAD_SOURCE_ENV, ...)` line beside `ASSETS_DIR_ENV`, with `pub const PAYLOAD_SOURCE_ENV: &str = "ALLICE_PAYLOAD_SOURCE"`; the pass-through rule is read once in `spawn` (`std::env::var(PAYLOAD_SOURCE_ENV).ok().filter(|value| !value.trim().is_empty())`, falling back to `<resource_dir>/payload`); PRESERVE `dev_command` and `ENTRY_ARGS` byte-for-byte, and extend the existing release-spawn test (`sidecar.rs:1236-1313`) to pin the new variable, its fallback and the continued absence of `ALLICE_DATA_DIR`.

### 4.4. Clean-profile install test  [x]  owner: tester
- accept: on a Windows user profile with no uv/Python/Node/Rust: the installer runs **without admin**, Allice starts from the Start menu, the tray appears, the wizard opens on first launch, a real chat turn streams, the avatar renders, "Prepare speech" completes and one voice turn answers, a memory fact survives a tray Quit + relaunch; the uninstaller removes the install directory and `%APPDATA%\Allice` is byte-identical after it (hash the tree before/after). **(R-020)** The run covers the split in four recorded states: (a) **the installer itself** — the setup is < 1.2 GB and installs without downloading anything of its own; (b) **before any download** — the first voice turn works on **CPU STT**: `/voice/status` reports `sttDevice:"cpu"` with the `(CPU fallback: degraded)` detail and `GET /voice/prefetch` reports `cuda:"idle"`, with no crash, no dialog and chat unaffected; (c) **the download step** — `ALLICE_PAYLOAD_SOURCE` is pointed at a locally staged payload directory (the same tree a host would serve, since this project has no hosting), "Add GPU acceleration" runs to `cuda:"done"` with `restartRequired:true`, and after a tray Quit + relaunch `/voice/status` reports `sttDevice:"cuda"`; **or**, when the payload cannot be staged, the step is recorded **BLOCKED** with the exact `GET /voice/prefetch` detail while (b) and (d) still pass — a machine without the payload is a degraded machine, never a failed install; (d) **the uninstall keeps the download** — the hash comparison covers `%APPDATA%\Allice\models` **and** `%APPDATA%\Allice\payload`, and a reinstall reads `cuda:"done"` on its first `GET /voice/prefetch` instead of downloading 2 456 MB again.
- how: manual, on a second local user (`net user` needs one elevated shell to create the account; if the machine cannot create one, record the scenario BLOCKED and do the next-best: uninstall â†’ delete install dir + %APPDATA%\Allice â†’ reinstall â†’ re-run). Save `%APPDATA%\Allice` hashes and the installer log. **(R-020)** Also save: the setup's size and sha256, both `/voice/status` payloads (the CPU one from (b), the CUDA one after the relaunch in (c)), the `GET /voice/prefetch` payload after the download, and the first `GET /voice/prefetch` of the reinstall.

### 4.5. A packaged build can run a skill: the sandbox gets its own frozen entry  [x]  owner: builder
- accept: (a) `Sandbox.command()` returns `[<allice-sandbox.exe>, "<entry>"]` when frozen and today's `[<python>, "-I", "-S", "-B", "-X", "utf8", <_sandbox_entry.py>, <entry>]` when not — one test pins both, so the dev argv stays byte-identical; (b) `interpreter_executable()` returns the sibling `allice-sandbox.exe` of `sys.executable` when frozen (`sys.frozen` checked **before** `sys._base_executable`) and never the sidecar exe; (c) the built artifact sits beside `allice-core.exe` in `core/dist-sidecar/allice-core/`, is **< 25 MB**, and carries no `site-packages`/`allice_core` modules - it is the stdlib-only `_sandbox_entry.py` executed as a script exactly as today, so the child's isolation is the freeze itself rather than `-S`; (d) with the entry missing the run fails with a named detail ("this build has no sandbox entry") instead of launching the sidecar exe - which would start a second server, answer the protocol with `ALICE_PORT=<n>` on stdout and end the run as a timeout violation that names nothing; (e) the tree-kill test (`TREE_REPEATS = 10`, GR-029) and the audit-hook write guard stay green, because the job object, the timeout and the entry's own `sys.addaudithook` are unchanged; (f) **end to end in the packaged build**: a skill proposed and accepted in the installed app runs to `task.done` — which is what SP-7's exit property needs and what today's build cannot do at all, since `sandbox.py:434-443` launches `_sandbox_entry.py` by path with `sys.executable`, which frozen is `allice-core.exe`.
- how: MODIFY core/allice-core.spec - a second `Analysis(["allice_core/skills/_sandbox_entry.py"])` plus a onefile `EXE(..., name="allice-sandbox", console=True)` (no `COLLECT`), landing at `core/dist-sidecar/allice-sandbox.exe`; the entry script is used **as a script** so `__name__ == "__main__"` and no `allice_core` package import is pulled in (verified stdlib-only: `_sandbox_entry.py` imports only `contextlib`, `io`, `json`, `os`, `runpy`, `sys`, `traceback`, `types`, `importlib`, `pathlib`, `typing`), which is what keeps the child as isolated as the `-I -S` launch it replaces; onefile is chosen for a ~10 MB stdlib tree so the entry can sit beside the sidecar exe and ship through the existing resource map, and the per-run `%TEMP%` extraction is the accepted cost. MODIFY scripts/build-sidecar.ps1 - move the onefile exe next to `allice-core.exe` inside the onedir tree and assert it in `$requiredFiles`. MODIFY core/allice_core/skills/sandbox.py - `interpreter_executable()` and `command()` branch on `sys.frozen` as (a)/(b) say, and `run()`'s spawn failure path names the missing entry; PRESERVE the public `Sandbox.executable`/`command` contract and every behaviour of `_sandbox_entry`. MODIFY core/tests/skills/test_sandbox_escapes.py - pin both argvs and the missing-entry detail.

## 5. First-run and shell polish  [x]  owner: builder
### 5.1. First-run wizard  [x]  owner: builder
- accept: on a profile with no `settings.json` the wizard opens once before the chat is usable, and on a profile that has one it never opens; steps: welcome â†’ subscription key **detected?** (read-only, with the PowerShell line to set it and a Re-check) â†’ microphone check (`GET /audio/devices` + one `POST /voice/preview`) â†’ camera check (`POST /vision/capture`, refused-with-reason when the switch is off) â†’ "Prepare speech" (4.2's job) â†’ avatar opt-in with the bundled pack picker (default off, "skip" allowed) â†’ memory explanation (on by default, switch) â†’ done; every step is skippable and leaves a sane default; finishing writes the document, which is what makes the wizard not reappear.
- how: CREATE src/pages/settings/wizard.ts + wizard.html + a Vite input; MODIFY src-tauri/src/windows.rs â€” a `wizard` label with the same single-flight pattern as `show_confirm`; MODIFY src-tauri/src/main.rs â€” open it from `setup` when `settings_snapshot().exists == false`; MODIFY src-tauri/capabilities/default.json â€” add the `wizard` window (it needs the store + http permissions the other pages have).

### 5.2. Diagnostics backend: bounded error ring + probes  [x]  owner: builder
- accept: `GET /diagnostics` returns `{sidecar:{version,pid,port}, voice, memory, control, vision, models:{chat,vision,utility}, gpu:{available,name,totalMb,usedMb,detail}, endpoint:{state,detail}, errors:[{at,level,logger,message}]}`; the ring keeps the newest 200 records and never grows; a record's message is redacted like every other detail; the GPU probe runs `nvidia-smi` with a 2 s timeout and `CREATE_NO_WINDOW`, and its absence is `available:false` with a reason, never an error; the endpoint probe is a **separate** `POST /diagnostics/endpoint` that makes exactly one `GET .../v1/models` and reports the HTTP status; installing the ring twice does not duplicate handlers.
- how: CREATE core/allice_core/diagnostics.py; MODIFY core/allice_core/main.py â€” install the ring in `main()` (not in `create_app`, so tests never touch the global logging tree); MODIFY core/allice_core/app.py â€” the routes, with an injectable `diagnostics=` seam on `create_app`.

### 5.3. Diagnostics tab + auto-start toggle  [x]  owner: builder
- accept: a 7th tab renders the payload above, shows the newest 50 errors with a level filter, and a "Copy diagnostics" button puts the whole JSON on the clipboard; the Startup card holds "Start Allice when I sign in", reflects the real registry state on open, and is **disabled with a reason** in a debug build (the exe path is not the installed one); toggling writes/removes `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\Allice` with the quoted exe path and reads it back to confirm; a refused write shows the error and leaves the checkbox where the registry says it is.
- how: CREATE src/pages/settings/tabs/diagnostics.ts; MODIFY src/pages/settings/shell.ts â€” `TABS` gains `{id:"diagnostics", label:"Diagnostics"}` (7 entries; update the pinned length in settings.ui.test.ts); CREATE src-tauri/src/diagnostics.rs â€” `autostart_get`/`autostart_set` over `windows-sys` `Win32_System_Registry` (add the feature to the existing `windows-sys` dependency; no new crate); MODIFY src-tauri/src/main.rs â€” register both commands.

### 5.4. Tray icons for the shell's own states  [x]  owner: builder
- accept: the tray icon shows idle (default), listening, thinking, speaking and confirmation-pending, driven by the existing 1 s polls (`triggers.rs:189`, and one new `/control/pending` poll); SP-7's camera variant still wins while the camera is held and restores the *current* state icon (not always the default); every new PNG is 32Ã—32 8-bit RGBA and a test asserts it (the camera test's shape); a missing asset or a refused `set_icon` is logged and skipped, never fatal; the menu, its order and the check items are untouched.
- how: MODIFY scripts/generate-tray-icon.ps1 â€” emit the four variants; CREATE the four PNGs; MODIFY src-tauri/src/tray.rs â€” a `ShellIcon` enum + `apply_shell_icon`, with `apply_camera_icon` remembering the shell state to restore; MODIFY src-tauri/src/triggers.rs â€” one poll that maps `voice.state` (+ pending) to the icon.

### 5.5. The Rust settings store honours `ALLICE_DATA_DIR`  [x]  owner: builder
- accept: (a) with `ALLICE_DATA_DIR=<temp>`, `settings_snapshot()` reports `<temp>/settings.json` and a save through the store lands there, leaving `%APPDATA%\Allice\settings.json` byte-identical (hash before/after); (b) unset, the path is exactly today's `%APPDATA%\Allice\settings.json` (the existing tests stay green, unchanged); (c) the legacy `memory.enabled` migration, `avatar_config` and `settings_quarantine` all follow the override, because they go through the same function; (d) an empty or whitespace value is treated as unset; (e) a relative value is resolved against the current directory and the behaviour is documented, not silently guessed; (f) the Python and Rust resolutions agree on the same input (a test that asserts the shared rule, not a second implementation).
- how: MODIFY src-tauri/src/settings.rs - extract a pure `data_home_in(override: Option<&Path>, roaming_root: &Path) -> PathBuf` and make `roaming_root` call it with `std::env::var_os(DATA_DIR_ENV)`, where `DATA_DIR_ENV: &str = "ALLICE_DATA_DIR"` is a new `pub const` in this module (there is no Rust `paths` module; the Python name is only a mirror); PRESERVE `data_dir_in`/`settings_file_in`'s signatures (their tests are the contract) and `appDirectoriesOverride` in `tauri.conf.json`; MODIFY the module docstring's "Two independent mechanisms" paragraph to name the third.

## 6. Copy, docs and release  [~]  owner: documenter
### 6.1. Copy debt  [x]  owner: builder
- accept: `permissionStateLine` says what is true â€” computer control gates *actions*, the webcam switch is independent, and with control off the camera still works when its own switch is on; the Voice tab and `core/README.md` keep "there is no wake word" (already true) and no shipped string claims a wake word, a VRM model, roaming, or "only Models works"; `settings.ts:226-227`'s comment matches GR-011; `paths.py:11-13` no longer claims the Rust shell ignores `ALLICE_DATA_DIR`.
- how: MODIFY src/pages/settings/tabs/permissions.ts (:82-90) + its test; MODIFY src/shared/settings.ts (comment only); MODIFY core/allice_core/paths.py (docstring only) â€” PRESERVE every user-visible sentence that is already true.

### 6.2. README + safety model  [x]  owner: documenter
- accept: the README describes the product as built: three processes and the packaged fourth shape; every one of the six tabs with what it does; the real IPC surface (all `EVENT_NAMES`, not the SP-1 subset); where data lives (`settings.json`, `allice.db`, `models/`, `skills/`, `clips/`, `audit.jsonl`) and that memory is on by default; the trust ladder and the sandbox's honest limit (in-process audit hook, no kernel boundary); the packaged install and the first-run wizard; the current gate table (1380/139/492/30/82); a "Known limitations" list that no longer says "no bundled sidecar" or "no installer".
- how: CREATE/REPLACE README.md â€” grounded in the tree, every claim traceable to a file; keep the existing architecture and conventions sections where they are still true; link `.aiw/research/options-report.md` as background only.

### 6.3. Release checklist  [~]  owner: tester
- accept: `docs/release-checklist.md` executed end to end on the final tree: version bumped in `package.json` + `Cargo.toml` + `tauri.conf.json`, dependency pass closed (branch 7), `pnpm bundle`, clean-profile install re-run, E2E green, diagnostics exported, `git tag` created; the checklist records the artifact's sha256 and the gate numbers it shipped with.
- how: CREATE docs/release-checklist.md; run it; append the result to the worklog.

## 7. Dependency hygiene (GR-010)  [~]  owner: builder
### 7.1. Re-map the manifests as built  [~]  owner: explorer
- accept: `.aiw/research/dependency-map-2026-10.md` lists every manifest/lockfile with counts measured today (`uv.lock` **112** packages, `Cargo.lock` **507** crates, `package.json` 5 runtime + 7 dev), the shipped-vs-dev split, every dependency added since 2026-10-27 (`fastembed`, `sqlite-vec`, `opencv-python-headless 4.14.0.94`, `pywinauto`, `pyautogui`, `pyperclip`, `mss`, `pyyaml`, `pywin32`, `comtypes`, `pillow`, `pyscreeze`, â€¦), the cross-platform-only packages that are **unreachable on Windows** (`pyobjc-*`, `python-xlib`, `python3-xlib`), and the structural hazards still present (`reqwest` 0.12.28 + 0.13.5; `windows-sys` 0.45/0.52/0.59/0.61; `indexmap` 1.9.3 + 2.14.2; `numpy` 2.4.6/2.5.4).
- how: `pnpm list --depth Infinity`, `cargo tree -d`, `uv tree`, plus the lockfiles; write the map; do not bump anything.

### 7.2. Arm the net  [x]  owner: builder
- accept: `.github/dependabot.yml` has exactly three `updates:` entries (npm `/`, cargo `/src-tauri`, uv `/core`) with weekly schedules and a group per ecosystem; `.github/SECURITY.md` says how to report; `.github/CODEOWNERS` names the maintainer; `pnpm-workspace.yaml`'s `minimumReleaseAgeExclude` is joined by a real `minimumReleaseAge` (or the exclude list is removed and the reason recorded); a note in the map says there is still **no CI**, so every bump's evidence is a pasted transcript.
- how: CREATE the three files; MODIFY pnpm-workspace.yaml; one commit.

### 7.3. Batches: npm dev-only, Tauri lockstep, cargo leaves, cargo runtime  [~]  owner: builder
- accept: one commit per batch; npm dev-only patch/minor bumps keep `biome`/`tsc`/`vitest` green; the `tauri` 2.x family moves **together** (`tauri`, `tauri-build`, `tauri-plugin-*`, `@tauri-apps/api`/`cli`/`plugin-*`) and `cargo test` + `pnpm tauri build --no-bundle` + a capability smoke pass; cargo leaf bumps keep `cargo tree -d` from growing; cargo runtime-critical bumps (`rustls`/`ring`/`reqwest`/`serde`/`tokio`) are followed by one live HTTPS path (`/health` + one `mimo-v2.6-flash` turn); any bump that touches the do-not-bump list is reverted, not forced.
- how: `pnpm up --latest`/`cargo update -p <crate>` per batch; record the before/after versions in the worklog; no lockfile regeneration outside its batch.

### 7.4. Batches: uv dev-only, uv runtime, uv native/CUDA  [x]  owner: builder
- accept: one commit per batch; `uv lock --upgrade-package <pkg>`; `onnxruntime-gpu` stays `<1.27`, the cu12 wheels stay, `pydantic-ai-slim` stays `==2.61.0`, the `exclude-dependencies` guard stays, Python stays 3.13; after the native batch `uv run pytest -q -m gpu` is run (or recorded as BLOCKED with the reason) and one live turn is made; `uv sync --locked` reproduces the environment from a clean venv.
- how: batches 6-8 of GR-010's order; each batch's gate pasted into the worklog.

### 7.5. Triage record: every alert patched, unreachable, or held  [x]  owner: documenter
- accept: `.aiw/research/dependency-alerts-2026-10.md` has one row per alert with `package`, `ecosystem`, `severity`, `reachable?` (shipped/dev/cross-platform-only), and the verdict â€” `patched (commit)`, `unreachable (why)`, or `held (reason + gate)` â€” plus the still-unidentified moderate advisory named from the repository's security tab or recorded as "not identifiable from the tree" with who must look; the success condition is quoted from GR-010 verbatim.
- how: CREATE the file; every "held" row names the test or live check that would catch a regression.

## 8. The packaged build's measured defects (GR-035)  [~]  owner: builder
> One node per defect, then the gate that proves them on a rebuilt installer. The measured artefact
> each node must re-check is named in its acceptance, because the whole branch exists to close what
> `task.error`/`/memory/facts`/the tray actually produced on 2026-10-30, not to look plausible on
> paper. **No ceiling and no gate value moves in this branch** - `MAX_TASK_STEPS = 12`,
> `MAX_TASK_REFUSALS = 6`, `MAX_TASK_ERRORS = 6` (`planner.py:178,187,198`), GR-005's 3 600 ms and
> `ECHO_TAIL_MS`/`ECHO_BARGE_IN_THRESHOLD` (`loop.py:142-145`) are read and pinned, never retuned.

### 8.1. A task must be able to find the window `uia.list_windows` reported  [x]  owner: builder
- accept: **(a) the inventory survives the renderer.** A test builds a fake desktop of **12** windows (one titled `File Explorer`, pid 9256, `CabinetWClass`; the rest Notepad-shaped) and asserts that `uia.list_windows`'s rendered observation carries every title with its pid and class - or an explicit `(+N more)` marker that names the count - so a model can never be shown a list that has silently lost the window it needs. It cannot today: `MAX_OBSERVATION_CHARS = 500` clamps **every** observation and `_reduce` shrinks `data` lists to at most 12, 9, 7, ... 1 items (`planner.py:245,256-266,1292-1330,1333`), while `uia_windows` emits a four-key object per window (`uia.py:475-482`, `WindowInfo` at `uia.py:130-146`) - so a 12-window desktop arrives as a handful of objects with clipped titles. This is the root cause: the run made **5** read-only calls (`worklog 3.3`, attempt 2: read-only 5, denied 1, error 5), so the model *did* look, and still could not see `File Explorer`. **(b) a miss names the candidates.** `uia.read_tree("Explorador de archivos")` against that desktop returns `status="error"`, `data.targetMissing=true`, `data.candidates` a bounded list of `{title,pid,class}` (at most 8, foreground first) and a `detail` that quotes them; today `_find_window` reports only `len(windows)` and the advice to list (`uia.py:1083-1086`) - it enumerates every window and then throws the names away. **(c) identity is not the display title.** The one resolver (`_find_window`, `uia.py:1043-1086`) accepts `title:`, `pid:`, `class:` and `exe:` prefixes (bare text keeps exactly today's title matching), each proven by a fake-tree test; two windows on one pid resolve to the frontmost, and `read_tree`/`click`/`set_text`/`get_text` inherit it because they all go through that resolver. **(d) the measured run is the regression test.** A test replays attempt 2's fingerprint - the errors that ended it, the last a `uia.read_tree` miss, from titles guessed as `Explorador de archivos`, `Documentos`, `Inicio`, `Home`, `Quick access` and `Este equipo` (`worklog 3.3`, issue 1) - and ends with a task that can act instead of `task.error {"detail":"failed 6 times without acting — stopping (the last was uia.read_tree)"}`; a second test pins the three ceilings and `ErrorBudgetExceeded`'s sentence unchanged, so the fix cannot be read as a ceiling change. **(e)** `app.launch` still quotes the real title on "already running" (`apps.py:288-307`), and the prompt tells the model to address a window by `pid:`/`class:` when its title is in another language (`planner.py:278-279,561-564`) - pinned by a prompt-content test.
- how: MODIFY core/allice_core/control/registry.py - `ToolSpec` (`registry.py:74-90`) gains `observation_chars: int = MAX_OBSERVATION_CHARS`; MODIFY core/allice_core/control/planner.py - `_render` takes the spec's budget (`:1053` calls it, `:1292-1330` implements it) and `uia.list_windows` declares `WINDOW_LIST_CHARS = 1_500`, while every other tool keeps 500; MODIFY core/allice_core/control/uia.py - `_windows_job` emits one bounded `"{title} ({class_name}, pid {pid})"` line per window in Z-order with `(+N more)` when the cap bites, `_find_window` gains the four prefixes over the **same** `_desktop().windows()` walk, and the miss builds `data["candidates"]` from the windows it already enumerated; PRESERVE `_find_window`'s exact-before-substring order, the nested-dialog rule (`:1076-1081`), the `_Hit` contract and every existing payload field. MODIFY core/tests/control/test_uia.py + core/tests/control/test_planner.py. Do **not** raise `MAX_TASK_ERRORS` or `MAX_TASK_STEPS`: `planner.py:178,187,198` and `:240` are read, never written.

### 8.2. A failed dry run blocks accept, promotion and the silent run  [x]  owner: builder
- accept: **(a) the refusal is server-side.** `POST /skills/proposals/{id}` with `{"decision":"accept"}` on a proposal whose `dryRun.status` is `failed`, `timeout` or `violation` answers **422** with the dry-run sentence (and `stderrTail` clipped) and writes **nothing** - no library folder, no `procedural_skills` row, the proposal still `pending`; `ok` and `skipped` still accept. `Proposal.ok` already states this rule (`proposer.py:327`) and is consulted nowhere on the accept path (`decide`/`_accept`, `proposer.py:1336-1422`), so the test fails before the fix. **(b) promotion reads the same record.** `POST /skills/{name}/trust` (`app.py:2162`) to `trusted` is refused with a **409** when the skill's originating proposal recorded a blocking dry run; the ladder's own edge (`trust.py:74`) is unchanged. **(c) an already-`trusted` skill is quarantined, not left running.** At the next library scan a `trusted` skill whose originating proposal recorded a blocking dry run moves to `quarantined` (a legal edge from `trusted`, `trust.py:75`) with the reason on the row and in the log; a test seeds `trusted` plus that proposal and asserts the row and the reason. On the reference machine the artefact is `notepad-write-verify-text` (`13426f41aa0744c189e54f7bde07ef33`, `worklog 3.3` issue 4): after 8.6's install it must read `quarantined` and must not run. **(d) the card does not offer a decision it will not honour.** The chat proposal card disables **Accept** with the dry-run sentence visible when the verdict is blocking, and the Skills tab shows the quarantine reason (`src/pages/settings/tabs/skills.ts`); a vitest pins both states. **(e)** `dismiss`, the 409/422 contract (`app.py:2335-2349`), the ladder's four levels and every event name are unchanged.
- how: MODIFY core/allice_core/skills/proposer.py - add one pure `dry_run_block(proposal) -> str | None` and call it in `_accept` **before** `_copy_proposal` (`:1380-1387`), raising `ProposalRejected(f"the dry run failed: {detail}")`, which the app already maps to 422 (`app.py:2342-2343`); MODIFY core/allice_core/skills/library.py - `set_trust` (`:182-200`) refuses a `reviewed -> trusted` move when `dry_run_block` blocks, with the reviewer/queue injected (never a second store), and the scan path quarantines per (c); MODIFY core/allice_core/app.py - the promote route (`:2162-2186`) maps that refusal to 409 and the skills listing carries `dryRunBlocked` + reason; MODIFY src/pages/chat/chat.ts + the proposal card's drawn state, and src/pages/settings/tabs/skills.ts, for the reason. PRESERVE `Proposal.ok`, `TRUST_LEVELS`, `ALLOWED_TRANSITIONS` and every existing refusal sentence. MODIFY core/tests/skills/test_proposals.py and the card's vitest.

### 8.3. A playback boundary must not be able to start, or double, a turn  [~]  owner: builder
- accept: **(a) a barge-in must outlast a blip.** The driver defers a `speech_start` received while playback is active (or inside the tail) until the utterance has lasted `BARGE_IN_MIN_VOICED_MS` (new, 240 ms, the driver's own clock); a shorter blip is dropped when its `speech_end`/`end_of_utterance` arrives. A fake-clock test feeds a playback boundary, then a 100 ms `speech_start` at score 0.80, and asserts **no turn and no barge-in**; then 400 ms at 0.95 and asserts exactly one barge-in. Today the first *is* a barge-in: the reducer accepts any `speech_start` at `score >= ECHO_BARGE_IN_THRESHOLD` while `speaking` (`loop.py:242`) and `_is_echo` explicitly refuses to drop that case (`:657-658`), so all five packaged barge-ins read `"barge-in at vad 0.80"` (`worklog 3.3`, issue 2) - the app's own TTS crossed the threshold and nothing measured duration. **(b) one acoustic event, one turn.** A manual trigger that captured **no voiced frames** ends without running a turn (the `utterance_overflow` path must not `run_turn` on an empty utterance), and an open-mic `speech_start` while a manual utterance is open belongs to that utterance; a test drives `manual_listen` then the same spoken question and asserts exactly one turn. The packaged session transcribed and answered one question twice from one tray click (`worklog 3.3`, issue 3: "started a turn **and** the injected speech also opened a VAD turn"), so the node records in the worklog **which** of the two paths produced the second turn before changing either - 1.4's rule. **(c)** the existing echo rules stay: a start within `ECHO_TAIL_MS` of a playback boundary is dropped, `note_playback` from `/voice/preview` still counts (`loop.py:533-545`), and playback active in a non-`speaking` state is her voice (`:659-660`); one test pins each. **(d)** the counters are re-measured, not asserted: the worklog carries the packaged session's `17 ok / 11 failed / 5 barged-in / 1 cancelled` and the new run's numbers, and `11 failed ("no speech recognised")` must not be reproduced by the same gate. **(e)** SP-3 criterion 5(a) ("zero self-triggered turns from any playback path") is **quoted**, never restated; `ECHO_TAIL_MS = 250`, `ECHO_BARGE_IN_THRESHOLD = 0.8` and GR-005's 3 600 ms are unchanged and pinned by a test.
- how: MODIFY core/allice_core/voice/loop.py - a `_pending_barge_in` (start event + clock stamp) in `VoiceDriver._dispatch_locked` (`:590-636`) resolved on `speech_end`/`end_of_utterance`, a reducer rule that `utterance_overflow` on an utterance with no voiced frames ends `idle` without `run_turn` (`:226-230`), and `_is_echo` unchanged except for one comment naming the new rule; PRESERVE `Transition`, `VoiceEvent`, every existing action name and `_is_echo`'s three rules (`:641-653`). MODIFY core/tests/voice/test_loop.py (fake clock, event replay) and add the empty-utterance test there. Do **not** touch `ECHO_TAIL_MS`, `ECHO_BARGE_IN_THRESHOLD`, the VAD model or `stt.py`'s thresholds: a louder gate is not a fix.

### 8.4. Extracted facts are written in the conversation's language  [~]  owner: builder
- accept: **(a) the language is stated, not inferred.** `turn_prompt` carries one explicit sentence naming the turn's resolved language, and `EXTRACTION_INSTRUCTIONS` writes in that language instead of the ambiguous "in the language the user writes in" (`extractor.py:373`) - ambiguous because the prompt carries **two** authors and the utility model is free to pick either (`turn_prompt`, `extractor.py:430-448`). A test feeds the exact Spanish turn from the packaged run and asserts the resolved language is `es` and that the word appears in both the instructions and the prompt. **(b) the same rule for summaries** (`SUMMARY_INSTRUCTIONS`, `extractor.py:388-396`, `:392`). **(c) a mismatch is re-asked, not post-filtered.** If the returned ops are confidently in another language, the extractor raises once and the service's existing one-retry (`service.py:14-15,77-84`) re-asks with the language restated; the test proves exactly one re-ask and that no op is silently dropped. **(d) the measured rows are the regression artefact.** The packaged run wrote ids **2** `"O utilizador chama-se Luis."` and **3** `"Luis vive em Sevilha (Sevilla), Espanha."` from a Spanish turn (`worklog 3.3`, scenario 5 / issue 6); after 8.6 the same turn's rows must be Spanish in `/memory/facts` and the recall answer unchanged. **(e)** `MemoryOps`' schema, `source_msg_ids` provenance and the `MAX_KNOWN_FACTS` bound are unchanged.
- how: MODIFY core/allice_core/memory/extractor.py - a dependency-free `detect_language(text) -> str` beside `turn_prompt`, `EXTRACTION_INSTRUCTIONS`/`SUMMARY_INSTRUCTIONS` rewritten to take the resolved language, `turn_prompt` naming it, and `UtilityExtractor.extract` raising a named mismatch error once; PRESERVE the pydantic output types (`MemoryOps`), `MAX_KNOWN_FACTS` and the utility-slot-only rule (`:399-418`, R-002). MODIFY core/tests/memory/test_extractor.py. Do not add a language-detection package: script + stopword evidence is enough for es/pt/en, and the test states which languages it can tell apart.

### 8.5. The shipped pages reflow at three window sizes  [x]  owner: builder
- accept: **(a) the measurement.** With a seeded conversation of **200** messages and a list of **50** items (skills, facts, errors), every shipped page (chat, settings, overlay, confirm, wizard) is measured at **1280×800, 1024×640 and 800×560**: no clipped control (every visible button's rect inside its scroll container and non-zero), **no horizontal document scroll** (`documentElement.scrollWidth == clientWidth`), the composer and the page's primary action reachable without scrolling the document, and each long list scrolling inside its own container rather than the window. The numbers are recorded per size and per page (rects as JSON + one screenshot per size) in the worklog and `docs/e2e-evidence/raw/`. **(b) the contract test.** A vitest reads the five CSS files and asserts the invariants that caused the defect, so the regression is caught without a browser: `.chat`'s grid keeps exactly one `minmax(0, 1fr)` track and no unbounded `auto` track can exceed the viewport (`chat.css:44-49`), every capped list keeps its own `overflow-y` (`:163-172,302-316,433-446`), the settings grid gives its content column `min-height: 0` (`settings.css:41-49,118`), and the wizard's `190px`/`220px` assumptions are declared as bounded (`wizard.css:35-37,103`). It fails on today's CSS. **(c) no new dependency and no framework change**: the measurement uses the agent's existing browser tooling against `pnpm dev`, and `package.json` is unchanged. **(d)** the fix is per page, not one element: chat's five `auto` rows (`chat.css:48`), the task panel's `168px` caps (`:163-172`), the proposal slot's `46vh` (`:302-316`), the diff's `white-space: pre` scroller (`:433-446`), settings' fixed `--rail-width` grid (`settings.css:46-49`), the wizard (`wizard.css:35-37,83,103`) and confirm's `overflow: auto` page (`confirm.css:41,133`) are each checked at the three sizes.
- how: MODIFY src/pages/chat/chat.css - bound every non-scrolling row (`minmax(0, max-content)` + `min-height: 0` on the flex/grid children) so the `1fr` conversation row can never be crushed and the composer never leaves the viewport; MODIFY src/pages/settings/settings.css (`min-height: 0` on the content column, list containers own their scroll), src/pages/settings/wizard.css, src/pages/confirm/confirm.css, src/pages/overlay/styles.css; CREATE a vitest beside the existing page tests that reads the CSS text (path via `new URL(...)`, the convention the settings tests already use for source assertions). PRESERVE every class name, every element the TS queries, and the existing cap values where they are the cap that works (state in the worklog which cap moved and why).

### 8.6. Branch gate: rebuild, re-run, and the verdicts written down  [~]  owner: tester
- accept: (a) the full L1/L2 gate on the fixed tree (ruff, mypy, pytest, `-m notepad`, biome/tsc/vitest, cargo) with the new test counts recorded; (b) `pnpm bundle` produces a **new** setup whose size and sha256 are recorded and **differ** from `159 797 690 B` / `609D9C26...4C8AA1EC`, installed non-elevated over the 4.4 method, launched with an isolated home (`ALLICE_DATA_DIR`, the 3.3 method) and a stripped `PATH`; (c) **scenario 2 re-run** with the same 173-character Spanish prompt: the attempt either reaches three applications and a `task.done`, or stops for a reason that is **not** the 8.1 fingerprint (no `failed 6 times without acting ... uia.read_tree`), with the call/charge arithmetic (`scripts/measure-task.py`) and the window keys the model used; (d) **scenarios 1, 3 and 5 re-run** because 8.2/8.3/8.4 touch them (voice counters, the proposal loop on a knowingly-broken dry run, Spanish facts), and scenario 4 gets a `/vision/status` smoke only; (e) 8.5's three-size measurement re-taken on the installed build's WebView, not only on `pnpm dev`; (f) `docs/e2e-runbook.md` and the worklog carry each verdict with the raw artefact, and any scenario that still fails is written as FAIL with its numbers - no PASS is inferred.
- how: run the Validation Loop's L1/L2 as written; then `pnpm bundle`, record bytes + sha256, install and repeat 3.3's method (isolated home, CDP-driven UI, tray via UIAutomation) for scenarios 1, 2, 3, 5 and the layout sweep; use `uv run pytest -q -m live tests/control/test_image_capability.py -s` only if scenario 4 needs a re-check. Edit only `docs/e2e-runbook.md`, `docs/e2e-evidence/raw/*` and the worklog - no source, no plan.

## Implementation Blueprint

### Data Models
```python
# core/allice_core/diagnostics.py
@dataclass(frozen=True, slots=True)
class ErrorRecord:
    at: float          # unix seconds
    level: str         # DEBUG/INFO/WARNING/ERROR/CRITICAL
    logger: str
    message: str       # already redacted via control.redact.redact_text

class ErrorRing(logging.Handler):   # bounded: collections.deque(maxlen=200)
    def emit(self, record: logging.LogRecord) -> None: ...
    def snapshot(self) -> tuple[ErrorRecord, ...]: ...

@dataclass(frozen=True, slots=True)
class GpuInfo:
    available: bool
    name: str | None
    total_mb: int | None
    used_mb: int | None
    detail: str | None            # "nvidia-smi is not installed" / "timed out after 2 s"
```

```python
# core/allice_core/voice/prefetch_job.py
PrefetchState = Literal["idle", "running", "done", "error"]

@dataclass(slots=True)
class PrefetchJob:
    state: PrefetchState = "idle"
    started_at: float | None = None
    finished_at: float | None = None
    stt: bool = False             # whisper weights present
    tts: bool = False             # kokoro graph + voices present
    detail: str | None = None
    _task: asyncio.Task[None] | None = None
```

```ts
// src/shared/api.ts â€” the only addition to the transport surface
export interface BackendClient {
  // â€¦existingâ€¦
  /** Every supervisor status, unchanged; the chat page compares ports to spot a replaced sidecar. */
  onSupervisor(handler: (status: SupervisorStatus) => void): () => void;
}
```

### Pseudocode (with CRITICAL details)
```rust
// src-tauri/src/sidecar.rs â€” release vs dev (PRESERVE the dev path byte-identically)
fn spawn(app: &AppHandle, core_dir: Option<&Path>) -> Result<Child, String> {
    #[cfg(debug_assertions)]
    let mut command = {
        let dir = core_dir.ok_or("no core/ sources")?;
        let mut c = Command::new("uv");
        c.args(ENTRY_ARGS).current_dir(dir);
        c
    };
    #[cfg(not(debug_assertions))]
    let mut command = {
        // GOTCHA: resources live under resource_dir(), NOT next to the exe.
        let exe = app.path().resolve("sidecar/allice-core.exe", BaseDirectory::Resource)?;
        let assets = app.path().resolve("assets", BaseDirectory::Resource)?;
        let mut c = Command::new(exe);
        // GOTCHA: assets.py:169's parents[3] is meaningless once frozen.
        c.env("ALLICE_ASSETS_DIR", assets);
        // Deliberately NOT ALLICE_DATA_DIR: the data home must match the Rust store's.
        c
    };
    command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    command.creation_flags(CREATE_NO_WINDOW);
    command.spawn().map_err(|e| format!("could not launch allice-core: {e}"))
}
```

```rust
// src-tauri/src/sidecar.rs â€” the job must ALLOW a child to leave it (R-009)
info.BasicLimitInformation.LimitFlags =
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
// BREAKAWAY_OK does not move anything by itself: only a CreateProcess call that passes
// CREATE_BREAKAWAY_FROM_JOB escapes. There is exactly one such call (apps._spawn).
```

```python
# core/allice_core/control/apps.py â€” the one spawn (PRESERVE the argv/stdio contract)
CREATE_BREAKAWAY_FROM_JOB = 0x0100_0000

def _spawn(executable: str) -> int:
    base = dict(stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, close_fds=True, shell=False)
    try:
        # A task's app must outlive a sidecar restart; the job allows it (sidecar.rs).
        process = subprocess.Popen([executable], creationflags=CREATE_BREAKAWAY_FROM_JOB, **base)
    except OSError:
        # A job that does not allow breakaway answers ACCESS_DENIED; launching is still the point.
        process = subprocess.Popen([executable], creationflags=0, **base)
    return int(process.pid)
```

```ts
// src/pages/chat/taskPanel.ts â€” a replaced sidecar cannot be re-attached (R-010)
let taskPort: number | null = null;

backend.onSupervisor((status) => {
  if (panel.dataset.state !== "running" || panel.dataset.taskId === undefined) return;
  // Only a CONNECTED status carrying a different port proves the process was replaced; a
  // transient "reconnecting" on the same port proves nothing and must not kill a live task.
  if (status.state === "connected" && status.port !== null && taskPort !== null && status.port !== taskPort) {
    markInterrupted(panel, "the backend restarted; this task's outcome is unknown");
  }
});
// markInterrupted: data-state="error", footer tone "stopped", no further task.step accepted,
// and NO claim that the task failed â€” the old process may have finished the step.
```

```ts
// src/pages/confirm/confirm.ts â€” every terminal outcome ends the page (R-007)
const choose = async (verb: DecisionVerb) => {
  if (answering || closed) return;
  answering = true; setBusy(true);            // latched: never re-enabled after this point
  const outcome = await decideRequest(request.requestId, verb, api);
  if (outcome.ok || outcome.status === 404) { // 409 is already ok in confirmApi.ts:266
    startPolling();                            // the queue, not the POST, says when to close
    return;
  }
  setStatus(status, outcome.detail ?? "the decision was not accepted", "error");
  setBusy(false); answering = false;           // a transport failure keeps the surface usable
};
```

## Validation Loop
L1 Syntax & Style
```bash
pnpm biome check .                      # baseline: 90 files, clean
pnpm exec tsc --noEmit                  # baseline: clean
cd src-tauri && cargo fmt --check && cargo clippy --all-targets -- -D warnings   # clean
cd core && uv run ruff check . && uv run mypy .   # clean Â· 139 files
```
L2 Unit / integration
```bash
pnpm vitest run                         # baseline: 492 passed / 30 files
cd src-tauri && cargo test              # baseline: 82 passed
cd core && uv run pytest -q             # baseline: 1380 passed / 14 deselected
cd core && uv run pytest -q -m notepad  # baseline: 6 passed (needs a desktop session)
cd core && uv run pytest -q -m e2e      # NEW (3.1) â€” offline journey, < 60 s
```
L3 End-to-end / packaged
```bash
cd core && uv run pyinstaller allice-core.spec
./dist-sidecar/allice-core/allice-core.exe        # must print ALICE_PORT=<n>, then /health 200
pnpm sidecar:build && pnpm tauri build            # -> Allice_0.1.0_x64-setup.exe
# install on the clean profile (4.4), run docs/e2e-runbook.md (3.3)
```
L3 manual (once, recorded)
```bash
uv run pytest -q -m live tests/control/test_image_capability.py -s   # only if a scenario needs it
# the five-scenario runbook on the installed build + the 10-turn voice latency sample
```

## Anti-Patterns
- âŒ Don't change another sub-plan's contract here. A defect found in SP-3/SP-6/SP-7 behaviour goes back as a ruling; only the four measured defects in branch 1 are this sub-plan's to fix.
- âŒ Don't ship a onefile sidecar "because it is simpler" â€” every launch would re-extract the CUDA tree against a 20 s ceiling.
- âŒ Don't freeze with `--windowed`/`--noconsole`: it deletes the `ALICE_PORT=` handshake and the supervisor then restarts a healthy process forever.
- âŒ Don't set `ALLICE_DATA_DIR` in the release spawn: the Rust store and Python must read the same document.
- âŒ Don't widen `JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK`: every descendant would escape the job and "nothing outlives Allice" would stop being true.
- âŒ Don't synthesise a `task.error` for an interrupted task as if the sidecar had reported it; the honest word is "interrupted â€” outcome unknown".
- âŒ Don't add a new SSE event name for the confirm/tray/diagnostics work: `api.ts` drops unknown names silently, so a new name is a silent no-op until both sides land together.
- âŒ Don't let the diagnostics probe run `nvidia-smi` or the endpoint test on page load; both are explicit actions.
- âŒ Don't bump anything on GR-010's do-not-bump list to make an alert disappear.
- âŒ Don't call the clean-profile test done because the installer exited 0.
- âŒ Don't claim SP-6 criterion 1 closed on a run that reached two apps, or that produced no terminal event.
- Don't paper over a locality, language or echo mismatch by moving a ceiling or a threshold. `MAX_TASK_ERRORS` fired at 6 because the model guessed six window titles, not because 6 is too few; `ECHO_BARGE_IN_THRESHOLD = 0.8` fired because the app heard its own TTS, not because 0.8 is too low; a Portuguese fact is not fixed by widening the field. Fix what is wrong - what the observation carries, what the gate refuses, when a turn may start, which language is asked for - and leave every constant where it is.

## Assumptions
- The reference machine can create a second local Windows user (one elevated shell) for the clean-profile test; if not, 4.4 records BLOCKED and uses the delete-and-reinstall fallback.
- The subscription key is present in the launching process environment for every live scenario (env-only by design, `main.rs:16`).
- `nvidia-smi` exists on the reference machine (it has a CUDA device); the probe's absence path is tested by injection, not by uninstalling a driver.
- The installer stays unsigned; the SmartScreen warning is accepted for personal use.
- The dependency pass runs **before** the final release build (6.3), so the artifact ships the triaged set.
- `%APPDATA%\Allice\settings.json` on the reference machine is a real document; every isolated run that touches it hashes it before and after.

## Risks
- **PyInstaller + the CUDA/onnx stack is the most brittle step in the project.** `collect_all` may miss a provider DLL or a ctranslate2 data file; the freeze can build and still fail at model load. Mitigation: 4.1's acceptance is a standalone run with a real model load, not a build exit code; the onedir fallback is already the chosen shape; if a provider cannot be frozen, record it and ship CPU-only STT with the reason (voice still works, slower).
- **The `uia.set_text` process loss is not explained.** GR-032 recorded no WER dump and the mechanism is undetermined. 1.1 removes the write that preceded it and makes the guard unconditional, but does not claim to fix a crash it cannot reproduce; if the loss recurs in 2.2, it becomes the accepted-gap reason with the new evidence attached.
- **The confirm-window mechanism is likewise unproven from the tree.** R-007 fixes the *contract*; 1.4 must measure which half reproduces GR-030 before changing it, or it will "fix" the wrong side.
- **Dependency bumps can break the packaged build late.** Mitigation: 7's gates run per batch, and 6.3 rebuilds after the pass.
- **The wizard is the only new user-facing surface and the only one that can lock a person out.** Mitigation: every step skippable, the document is written at the end, and a settings entry reopens it.
- **`MAX_TASK_STEPS` may still be one short for the 3-app task** (GR-024's 13-action estimate). The ceiling rule is approved and capped at 20; if it is not enough, criterion 1 is an accepted gap, not a fourth mechanism.

## Implementation Notes
- **Ordering.** Branch 4 (packaging) starts immediately and independently. Branch 1 runs in parallel; branch 2 waits for 1. Branch 5 can be built in dev but its verification rides on 4.4. Branch 3's live half needs 4.4 + 5. Branch 6 needs 5. Branch 7 runs in parallel and must close before 6.3.
- **Why the wizard is its own window** rather than a settings tab: a first-run flow must be able to be the only thing on screen, and `settings` is created on demand and closable; `wizard` mirrors `confirm`'s single-flight pattern (`windows.rs:382`).
- **Why diagnostics is a 7th tab** rather than a card inside another tab: it is the only surface about *this machine*, it carries the error log and the startup toggle, and `TABS` is already the single source of the settings shell's shape (`shell.ts:21-30`).
- **Why `scripts/measure-task.py` is not in `core/`**: it reads `audit.jsonl` and the registry but is a measurement tool, not part of the package; `scripts/` already holds the repo's PowerShell tooling.
- **The global Goal line** (`.aiw/global-plan.md:5`) still says "local voice loop (STT/TTS/wake word)". It is orchestrator-owned and is **not** edited here; GR-004 already supersedes it and GR-006 flagged it. 6.1 fixes every shipped string; the Goal line is escalated in the manifest.
- **SP-6 criterion 1's verdict** is written into 2.3 and this section, never into SP-6's plan (its criteria are append-only and its closure is GR-032's).
- **Baselines** quoted in the criteria are the 2026-10-29 tree's; every branch gate re-measures rather than quoting them.
- **SP-6 criterion 1 is CLOSED** on the measured evidence of node 2.2 (one attempt, 2026-10-29, driven from the chat composer's **Run as task**). Three application processes were reached with the pids their audit rows carry - Notepad **21732**, Explorer **5184**, Calculator **19016** (the UWP process behind it is `CalculatorApp.exe` **20752**) - the task ended on `task.done {"ok":true,"steps":71}` with no early stop, and the shipped harness measured **71 calls / 6 charged / 65 free (read-only 61, denied 3, error 1)**, which fits at **`MAX_TASK_STEPS = 12`** with 6 actions of headroom; the ceiling lever (2.2's only permitted mid-run lever) was never used, so the constant is unchanged at **12**. The page a reader can decide from is `docs/e2e-evidence/criterion-1-verdict.md`; its raw captures are git-ignored under `docs/e2e-evidence/raw/`. The limits are stated plainly there, not in a footnote, and are repeated here so this section cannot be read as a clean pass: Explorer was **reached and read but never navigated** - its address bar read `Quick access` (12 characters, step 24), the `Documents` click at step 10 returned `ok` without moving the pane, and the listing the answer used came from `shell.run` (steps 13 and 32), so "three apps reached" is true and "three apps driven" is not; **38 of the 71 calls were a pointless `-Filter` loop** (steps 26, 33, 35-70) run after step 32 had already listed the files, and `run_task` bounds charges, refusals and errors but has **no total-call or wall-clock bound**, so free reads are unmetered and "71 steps" is not "71 actions" (6 changed anything) - carried, not fixed, in R-019; **no `input.*` call appears among the 71**, so the SendInput-fallback half of the criterion is not evidenced by this run (it is evidenced by GR-032's (b), and the page says so); and the verdict is a **dev build** (`pnpm tauri dev`), not the installer, which is 3.3's job. Ticking SP-6's own box stays SP-6's owner's edit and the roll-up is the orchestrator's; 2.3 records the verdict and changes no code.

- **Branch 8's order (GR-035).** 8.1 first, because it is the release blocker and its two runs are the only FAIL on the installer; 8.2, 8.3, 8.4 and 8.5 are independent of each other and of 8.1 (different files, different tests) and can run in parallel behind it; 8.6 is last and needs all five. 8.6 also needs a **new** `pnpm bundle`: the shipped installer `159 797 690 B / sha256 609D9C26...4C8AA1EC` predates every fix in this branch, so re-running the runbook on it would prove nothing.
- **What waits on branch 8.** 6.2 (README), 6.3 (release checklist) and 7.5 (triage record) stay `[ ]`/`[~]` until 8.6 passes: the README's "Known limitations" and the checklist must describe the fixed tree, and 7.5's "held" rows must not name a defect this branch closes. Nothing else waits - branches 1, 2, 4, 5, 6.1 and 7.1-7.4 keep their recorded state.
- **8.1's root cause, concluded from the code and not from the symptom.** Of the four candidates, three are the defect and one is not. (a) The window inventory never reaches the model whole: `MAX_OBSERVATION_CHARS = 500` clamps every observation and `_reduce` shrinks `data` lists to 1-12 items (`planner.py:245,256-266,1292-1330`), while `uia_windows` emits a four-key object per window (`uia.py:475-482`), so a 12-window desktop arrives as a few objects with clipped titles - and the run's **5** read-only calls prove the model *did* look. (b) A miss reports a count, not the names it just enumerated (`uia.py:1083-1086`). (c) The only key is the display title (`uia.py:1043-1086`), which is exactly the string the UI language changes. (d) The failure counter is **not** a defect: `status="error"` is deliberately free (`planner.py:240`) and six of them are the loop bound GR-031 asked for; it fired because (a)-(c) made six identical guesses the only thing a model could do. So no ceiling moves. Recorded as R-022.
- **SP-3, SP-6 and SP-7 stay `[x]`.** Their contracts are not rewritten: 8.2/8.3/8.4 close defects *found through* their features with the evidence attached, and the criteria they are measured against (SP-3 5(a), SP-6 criterion 1, SP-7's loop) are quoted, never re-worded.

## Plan Rulings (append-only â€” never edit or delete a ruling)

- R-001 [2026-10-23 15:30] Sub-plan created â€” by: planner â€” basis: options-report.md Phase 6 + all sibling sub-plans' deferred items (bundling, wizard, diagnostics, tag-polish) Â· supersedes: none Â· approved-by: n/a
- R-002 [2026-10-23 15:30] Ruling: sidecar release path is PyInstaller externalBin while the dev path (uv run) is preserved verbatim under cfg(debug_assertions) â€” by: planner â€” supersedes: none Â· approved-by: n/a
- R-003 [2026-10-23 23:13] Minimal wording fix per GR-002: the first-run wizard no longer asks for the opencode base URL â€” it is confirmed and preconfigured (`https://opencode.ai/inference/go/openai/v1`); the wizard step is now the subscription-key check, model-catalog sync lives in Settings â€” by: planner â€” basis: GR-002 Â· supersedes: none Â· approved-by: user
- R-004 [2026-10-29 15:10] **Refreshed against the as-built tree: 7 branches / 27 nodes replace 5 / 12.** Nine 2026-10-23 statements were invalidated and rewritten or dropped with evidence: wake-word scenario 1 (GR-004); VRM pick and roaming cadence (GR-006/GR-007); live emotion tags (the tag never reaches the client â€” `mood.py:111-151`); "only Models works" (`shell.ts:21-30`); the 800 ms p50 gate (GR-005 re-anchored it); the installer "retain data" checkbox (not an NSIS feature without hooks); `externalBin` onefile (R-005); "models downloaded at first run" (nothing downloads â€” R-016); and the camera tray indicator (SP-7 delivered it). Every drop is listed in `## What` with its file:line, so nothing disappears silently. The scope was approved by the user on 2026-10-29 ("everything outstanding"); the design choices inside are the planner's. â€” by: planner â€” basis: explorer survey 2026-10-29 of every surface cited (sidecar.rs, settings.rs, tray.rs, triggers.rs, uia.py, apps.py, planner.py, service.py, confirm.ts, confirmApi.ts, taskPanel.ts, api.ts, permissions.ts, README.md, the three manifests, the lockfiles) Â· supersedes: the 2026-10-23 body of this sub-plan Â· approved-by: user (scope, 2026-10-29)
- R-005 [2026-10-29 15:10] **Packaging ships an onedir sidecar through `bundle.resources`, not a onefile binary through `externalBin`.** PyInstaller onefile re-extracts the whole tree on every launch; with the CUDA wheels that is ~1.5 GB against a 20 s `CONNECT_CEILING` (`sidecar.rs:63`), and `externalBin` copies a single file anyway (verified: tauri-bundler's `copy_binaries` strips the target triple and copies one path). The resource map notation puts the directory at `$RESOURCE/sidecar/` and `app.path().resolve(..., BaseDirectory::Resource)` finds it; the dev `uv run` path stays byte-identical under `cfg(debug_assertions)`. Fallback if a resource path cannot be resolved in an installed build: record it and fall back to onefile, not to a dev-toolchain dependency. â€” by: planner â€” basis: Context7 (tauri docs: resources map notation + `resource_dir`; sidecar/externalBin; tauri-bundler source) + pyinstaller docs (onefile extraction) + `sidecar.rs:461-478` (today's spawn is uv-only) Â· supersedes: R-002 Â· approved-by: n/a (planner)
- R-006 [2026-10-29 15:10] **`ALLICE_DATA_DIR` is honoured by the Rust settings store â€” fixed, not documented away.** `settings.rs:63-75` is the only Rust consumer of `app.path().data_dir()`; `paths.py:67-72` already honours the override, and `paths.py:11-13` states the opposite of what will be true. One function (`roaming_root` â†’ a pure `data_home_in(override, roaming_root)`) plus tests makes an isolated run leave `%APPDATA%\Allice\settings.json` untouched, and makes every "byte-identical APPDATA" claim in a live how-to true. `appDirectoriesOverride` stays (it serves `app_data_dir()` for anything else); no `~` expansion is added in Rust (documented instead). â€” by: planner â€” basis: `settings.rs:32-75`, `paths.py:11-13,38,67-72`, GR-030 carry-forward (1) Â· supersedes: none Â· approved-by: n/a (planner)
- R-007 [2026-10-29 15:10] **The confirm window must not outlive its decision â€” the contract is decided, the mechanism is measured.** Any terminal outcome (200, 409, 404, expiry, the request leaving the queue) closes the page and leaves no answerable control; the buttons are latched after an answer is recorded. Which half reproduced GR-030 â€” the page re-enabling on a 404 (`confirm.ts:337-343`, `confirmApi.ts:266` treats only 409 as terminal) or the gate's queue retaining a decided request until the waiter resumes (`gate.py:294-318`) â€” is node 1.4's to measure, and only the half that reproduces is changed. â€” by: planner â€” basis: `confirm.ts:198-222,325-354`, `confirmApi.ts:254-278`, `gate.py:294-318`, `app.py:2128-2152`, GR-030 carry-forward (2) Â· supersedes: none Â· approved-by: n/a (planner)
- R-008 [2026-10-29 15:10] **`uia.set_text`'s listing-cell rule is anchored to the element's owning dialog, and a listing cell never wins a name tie against a form field.** Today the guard is scoped to `_is_dialog(hit)` (`uia.py:897`), so a write addressed to the owner window can reach a listing cell of its owned dialog; and `_preference` ranks a column-cell `Edit` exactly like the real field (`uia.py:1300-1314`). Both are changed; the automation-id â†’ exact â†’ substring order and the one-resolver-for-get-and-set rule are preserved. The `UIA_TIMEOUT_SECONDS` bound is *not* claimed as a crash guard: `asyncio.wait_for` abandons the thread (`uia.py:363-379`). â€” by: planner â€” basis: GR-032's stopping call (`uia.set_text(..., "Name", â€¦)` in a Save As dialog), `uia.py:881-924,1129-1159,1247-1297,1300-1314` Â· supersedes: none Â· approved-by: n/a (planner)
- R-009 [2026-10-29 15:10] **Apps launched by a task break away from the sidecar's job object.** The job gains `JOB_OBJECT_LIMIT_BREAKAWAY_OK` (`sidecar.rs:773-853`) and `apps._spawn` (`apps.py:309-334`) passes `CREATE_BREAKAWAY_FROM_JOB`, retrying without it if the job refuses. Consequence stated: any descendant *could* now leave the job, but only a call that explicitly asks does â€” the skill sandbox child does not, so "nothing outlives Allice" still holds for the sidecar's own tree, and the existing tree-kill test stays green. `SILENT_BREAKAWAY_OK` is rejected: it would let everything escape. â€” by: planner â€” basis: GR-032 carry-forward (2) + `sidecar.rs:436-448,773-853` + `apps.py:326-334` Â· supersedes: none Â· approved-by: n/a (planner)
- R-010 [2026-10-29 15:10] **A task whose sidecar restarts ends as *interrupted*, synthesised client-side.** No re-attach (task ids live only in the dead process, `service.py:470-499`), no new SSE name (`api.ts` drops unknown names), and no claim that the task failed. The transport already receives every `SupervisorStatus` (`api.ts:535-562`); it is forwarded (`onSupervisor`) and the chat panel compares the port the task started under with the port after `connected` â€” a transient `reconnecting` on the same port must not interrupt. â€” by: planner â€” basis: GR-032 carry-forward (1) + `api.ts:230-239,267-277,535-562` + `taskPanel.ts:120-139,396-410` Â· supersedes: none Â· approved-by: n/a (planner)
- R-011 [2026-10-29 15:10] **"Live emotion tags" is dropped as already delivered.** The mood tag is transport, not content: `MoodStreamFilter` holds it back so `reply.delta` never carries it, and `reply.mood` is published after `reply.done`. A client-side mid-stream parser is therefore impossible by construction, and the behaviour the old node wanted (a chip that appears, a face that reacts) exists in `chat.ts:91` and `overlay/main.ts:314`. â€” by: planner â€” basis: `mood.py:44-49,111-151`, README:141, `chat.ts:90-91`, `overlay/main.ts:309-333` Â· supersedes: the old `## What` "Streaming emotion tags" bullet and old node 4.2 Â· approved-by: n/a (planner)
- R-012 [2026-10-29 15:10] **The five E2E scenarios are re-cut to the product as built.** (1) cold start â†’ push-to-talk/VAD â†’ spoken question â†’ streamed spoken reply with the avatar's emotion; (2) the multi-app control task (SP-6's verdict, whatever it is); (3) skill proposal â†’ review â†’ restart â†’ silent run (SP-7's loop); (4) "what do you see?" webcam turn; (5) memory recall across a restart. The old latency criterion is replaced by a *reported* sample against GR-005's `pipeline_ms` p95 â‰¤ 3600 ms on the packaged build. â€” by: planner â€” basis: GR-004/GR-005/GR-030 + `docs/e2e-runbook.md` (to be written) Â· supersedes: old Success Criterion 1's wake-word scenario and old Criterion 5 Â· approved-by: n/a (planner)
- R-013 [2026-10-29 15:10] **Dependency hygiene is the GR-010 pass, re-mapped to today's manifests.** `.github/` does not exist, so alerts can exist while no PR can and no CI gates a bump â€” arming that is batch 1. Measured today: `uv.lock` **112** packages (85 when GR-010 mapped it; the additions are SP-5/6/7 feature deps, listed in 7.1), `Cargo.lock` **507** unchanged, `package.json` 5 + 7. The do-not-bump list is carried verbatim (`@jannchie/pixi-live2d-display` 1.4.0, `pixi.js` 8.x, the `tauri` 2.x family in lockstep, `windows-sys` 0.61, `onnxruntime-gpu <1.27`, the cu12 stack, `pydantic-ai-slim ==2.61.0`, the `exclude-dependencies` guard, Python 3.13). Success is "every alert patched, or documented as unreachable or held with a reason and a gate", never zero alerts. The open moderate advisory still cannot be named from the tree and must be read off the repository's security tab. â€” by: planner â€” basis: GR-010 + 2026-10-29 lockfile measurements (`uv.lock`, `Cargo.lock`, `package.json`, `pnpm-workspace.yaml`) Â· supersedes: none Â· approved-by: user (2026-10-29, "everything outstanding")
- R-014 [2026-10-29 15:10] **Tray states: the camera variant stays SP-7's; this sub-plan adds voice-state and pending variants, and auto-start uses `windows-sys`, not a plugin.** Four 32Ã—32 RGBA icons (listening/thinking/speaking/pending) generated by the existing script; the camera variant keeps priority and restores the *current* shell state rather than the default. Auto-start writes `HKCU\â€¦\Run\Allice` through `windows-sys`'s registry API (add the `Win32_System_Registry` feature to the crate already present) â€” `tauri-plugin-autostart` is rejected as a new dependency, a new capability and a JS surface for one boolean. The toggle is disabled with a reason in debug builds, where the exe path is not the installed one. â€” by: planner â€” basis: `tray.rs:21-26,47-48,160-204`, `Cargo.toml:33-42`, `scripts/generate-tray-icon.ps1` Â· supersedes: the old node 4.3's "tray icon swaps by state" as written (it predates both SP-7's swap and the confirm channel) Â· approved-by: n/a (planner)
- R-015 [2026-10-29 15:10] **First-run detection is the absence of `settings.json`, and the wizard neither asks for the base URL nor for the key.** The Rust boot migration never creates the document (`settings.rs:184-187` and its `an_absent_document_is_not_created` test), so absence is a reliable "never configured" signal; finishing the wizard writes the document, which is what stops it reappearing. The key is env-only (`main.rs:16`), so the step *checks* it and shows the PowerShell line with a Re-check button; the base URL is preconfigured (GR-002). The avatar step picks from the bundled Live2D pack (GR-006) and defaults to off. â€” by: planner â€” basis: `settings.rs:184-187`, `main.rs:16-37`, GR-002, GR-006, GR-007 Â· supersedes: the old node 3.1 (VRM pick, base-URL entry) Â· approved-by: n/a (planner)
- R-016 [2026-10-29 15:10] **Packaging adds a model-acquisition path: `POST/GET /voice/prefetch`.** `prefetch.py` is explicitly build-time only and the runtime never downloads, so a packaged install has no way at all to obtain whisper/Kokoro weights â€” the old draft's "downloaded at first run" was never true. The job runs the existing `prefetch()`/`prefetch_kokoro()` in a worker, is idempotent while running, never starts by itself, and publishes no SSE event. It is the only new HTTP surface this sub-plan adds, and it is what makes "voice works on a clean profile" achievable. â€” by: planner â€” basis: `prefetch.py:1-11,109-188`, `assets.py:143-158`, `stt.py:113,311-319`, `tts.py:709-720` Â· supersedes: the old gotcha "onnx models â€¦ downloaded at first run" Â· approved-by: n/a (planner)
- R-017 [2026-10-29 15:10] **The frozen sidecar learns where its VAD graph is from `ALLICE_ASSETS_DIR`, set by the release spawn â€” no Python change.** `asset_roots()` ends with `Path(__file__).parents[3]/assets` (`assets.py:169`), which points inside the bundle once frozen; the env override already exists and is documented as the relocated-install path (`assets.py:59,161-166`). The release spawn sets it to `<resource_dir>/assets`; `tauri.conf.json` ships `assets/vad` there. â€” by: planner â€” basis: `assets.py:59,161-180`, `sidecar.rs:461-478` Â· supersedes: none Â· approved-by: n/a (planner)
- R-018 [2026-10-29 15:35] **R-004's node count is corrected: 28, not 27 â€” the `ALLICE_DATA_DIR` decision (R-006) needed an owner.** R-006 decided *what* to do but the first cut assigned it to no node, which would have left the fix unexecutable and the success criterion unmeetable. New node **5.5** ("The Rust settings store honours `ALLICE_DATA_DIR`", owner: builder) carries it with six lettered acceptance items and a `how:` that extracts a pure `data_home_in(override, roaming_root)` and preserves `data_dir_in`/`settings_file_in`'s signatures. Branch count is unchanged at 7; nothing else moves. â€” by: planner â€” basis: R-006 + a self-check of the seven scope areas against the Task Tree (area 5 had no node) Â· supersedes: R-004's "7 branches / 27 nodes" figure only Â· approved-by: n/a (planner)

- R-019 [2026-10-29 17:20] **The `-Filter` loop and the unmetered free calls are carried as a defect, not fixed here, and no ceiling change is made.** Node 2.2 measured **38 of 71 calls** as a `-Filter` loop over a folder step 32 had already listed, and `run_task` bounds charges (`MAX_TASK_STEPS = 12`), refusals (`MAX_TASK_REFUSALS = 6`) and failures (`MAX_TASK_ERRORS = 6`) but has **no total-call or wall-clock bound**, so a model that keeps reading spends nothing and can keep going. Branch 1 of this sub-plan fixes exactly the four measured defects and nothing else, so the finding is recorded as a **carried defect**: the named next lever is a **total-call or wall-clock bound in `run_task`** (a `MAX_TASK_CALLS` / task deadline beside the three existing ceilings, `core/allice_core/control/planner.py:178-198`), to be scheduled as its own work with its own tests — not smuggled into a verification node and not "fixed" by moving the ceiling that already exists. **`MAX_TASK_STEPS` stays 12**: the measured run used 6 charges with 6 actions of headroom, the ceiling lever was never needed, and nothing in this evidence justifies changing it. The verdict page states the same limit in plain words (`docs/e2e-evidence/criterion-1-verdict.md`, limit 2 and "What this page does not decide"), so a reader is not told the loop is harmless. — by: planner — basis: 2.2's measured arithmetic (71 calls / 6 charged / 65 free; 38 `-Filter` calls at steps 26, 33, 35-70), `core/allice_core/control/planner.py:178,187,198,240` (the three bounds and `_FREE_OUTCOMES`), `docs/e2e-evidence/criterion-1-verdict.md` · supersedes: none · approved-by: n/a (planner)

- R-020 [2026-10-29 18:40] **The heavy payload is downloaded at install/first run; the installer carries the sidecar without it.** User decision 2026-10-29 (final, not to be re-opened): the measured onedir bundle cannot ship as it stands — `uv run pyinstaller allice-core.spec` yields 3 364 975 347 B / 1 259 files, and `pnpm tauri build` builds the release binary (3m 18s) then dies in `makensis` with `Internal compiler error #12345: error mmapping file (1659175640, 33554432) is out of range` — NSIS's ~2 GB ceiling against a 3.13 GB payload whose `site-packages/nvidia` is 2 456.3 MB and whose GPU `onnxruntime` contribution is 358.4 MB. **The split:** the installer ships the Tauri shell plus the same onedir sidecar with `nvidia/` removed and `onnxruntime/capi/onnxruntime_providers_cuda.dll` not bundled (≈0.38 GB of the measured 3.13 GB, target ≤0.5 GB), so its ONNX Runtime can only offer `CPUExecutionProvider` and its ctranslate2 has no CUDA runtime to link; the 2 456.3 MB CUDA payload — `nvidia/{cublas,cudnn,cuda_nvrtc,cuda_runtime,cufft,curand}/bin`, exactly `stt.py:218-225`'s `_CUDA_DLL_SUBDIRS` — is fetched file by file from a configurable `ALLICE_PAYLOAD_SOURCE` (an https base URL **or** a local path, because this project has no hosting), verified against a `manifest.json` (size + sha256, written to `.part`, then `os.replace`d, `.complete` marker last) and installed under `%APPDATA%\Allice\payload\cuda\<version>`, a sibling of `models/` inside the data home the uninstaller leaves alone. A true CPU `onnxruntime` wheel is **not** swapped in because `pyproject.toml:72-77`'s `exclude-dependencies = ["onnxruntime"]` exists precisely because the two distributions collide in `site-packages`: "CPU onnxruntime" here means *the shipped ORT can only offer the CPU provider*, not a second venv and not a lockfile change. **Rejected by the user:** pruning the CUDA payload (costs voice quality and latency), a CPU-only build (gives up the measured CUDA STT path), and MSI/WiX (a different bundler for the same payload). **Latency consequence, stated rather than promised:** GR-005's binding gate is `pipeline_ms` p95 ≤3600 ms with `stt_ms` ≤1850 ms, measured on CUDA int8; on a machine that has not downloaded the payload STT runs the last rung of the `int8 → … → cpu` ladder (`stt.py:324-392`, `degraded=True`, detail `(CPU fallback: degraded)`), so 3.3 must report the sampled `stt_ms` and `pipeline_ms` **with the device that produced them** (`/voice/status.sttDevice`) and record the gate as MET on CUDA or NOT MET on CPU — never one number as if both machines were the same. TTS is CPU in every configuration of this split (its CUDA provider cannot load without the runtime it would need), so `tts_synth_ms` p95 ≤900 ms is measured and reported too, and a miss there is SP-3's gate to re-decide rather than something this sub-plan absorbs. **R-005 stands for what the installer carries:** onedir through `bundle.resources` is unchanged and is still the reason the payload is a download rather than a onefile extraction; only the *shape* of the shipped tree changed. The job is 4.2's existing `POST/GET /voice/prefetch` with an opt-in `cuda` family (never automatic; `restartRequired` after it lands, because `register_cuda_libraries` latches on `_cuda_registered`, `stt.py:182-186`); 4.4 now covers the CPU path, the download-or-BLOCKED step, and an uninstall that keeps `models/` **and** `payload/`. Two gaps the decision exposed are owned here: the sandbox's frozen-entry defect becomes new node **4.5** (`sandbox.py:434-443` launches `_sandbox_entry.py` by path with `sys.executable`, which frozen is `allice-core.exe`, so a packaged build cannot run a skill at all and SP-7's exit property breaks silently), and `.gitignore` gains `core/dist-sidecar/` and `core/build/` (measured: neither is ignored, 3.13 GB untracked) inside 4.1. Node count 28 → **29**. No Success Criterion was edited, because none became unachievable: criterion 1's voice turn still completes (on CPU STT) and criterion 2 already says "reported, never promised". — by: planner — basis: node 4.1's measured build (3 364 975 347 B / 1 259 files / 4.67 min cold; one `ALICE_PORT=` line, `/health` 200, whisper CUDA int8 warmup 1049 ms, Kokoro 5732 ms from `%APPDATA%\Allice\models`, VAD only with `ALLICE_ASSETS_DIR`; `makensis` failure at 1 659 175 640 B) + user decision 2026-10-29 (download at install/first run; pruning, CPU-only and MSI/WiX rejected) + `stt.py:168-231,324-392`, `prefetch.py:1-30,89-107`, `pyproject.toml:72-77`, `sandbox.py:156-173,423-443`, `tts.py:107-110,550-562`, `tauri.conf.json`, `sidecar.rs:512-581` · supersedes: none — R-005's onedir reasoning and R-016's job contract (idempotent, never automatic, no new SSE) both stand and are extended, not withdrawn · approved-by: user (2026-10-29)

- R-021 [2026-10-30 21:20] **Branch 8 exists because GR-035 measured five defects on the installed build and the user decided to fix all of them before docs and release.** The branch is 8.1-8.5, one node per defect, plus 8.6 as the gate that rebuilds the installer and re-runs the scenarios the fixes touch; 8.1 is first because it is the only FAIL in `docs/e2e-runbook.md` (scenario 2, twice, 2 of 3 apps), and 8.2/8.3/8.4/8.5 are independent of each other so they may run in parallel. Nodes 6.2 (README), 6.3 (release checklist) and 7.5 (triage record) move behind 8.6, because their text must describe the fixed tree; SP-3, SP-6 and SP-7 stay `[x]` and their criteria are quoted, not rewritten. Nothing existing is re-opened: branch 8 only adds nodes, and the tree still shows 3.3 `[~]`, 4.4's clean-profile precondition BLOCKED, 6.2/6.3 `[ ]` and 7.5 `[~]`. - by: planner - basis: GR-035 (user decision 2026-10-30 20:10) + `worklog 3.3` (the five verdicts and the arithmetic) + `docs/e2e-runbook.md` (scenario 2 FAIL ×2) - supersedes: none - approved-by: user (GR-035)

- R-022 [2026-10-30 21:20] **8.1's real defect is that the window inventory the model is told to trust never reaches it whole, and the miss that follows names nothing; the failure ceiling is not the defect and does not move.** Three of the four candidate causes are code-proven and are fixed together because each alone leaves the loop reachable: the 500-character observation clamp with a list reducer that walks down to one item (`planner.py:245,256-266,1292-1330`) against a four-key object per window (`uia.py:475-482`, `WindowInfo` at `uia.py:130-146`); a miss that reports `len(windows)` and no names although it has just enumerated them (`uia.py:1083-1086`); and a resolver keyed only on the display title (`uia.py:1043-1086`), the one string the UI language rewrites. The fourth - "the failure counter treats a nonexistent window like a real failure" - is **rejected as the defect**: a failed call is deliberately free of the action budget (`planner.py:240`, GR-031) and six free failures is that ruling's own loop bound; it fired at 6 because (a)-(c) left the model nothing but guesses, as the run's **5** read-only calls show it did look. **No ceiling is renegotiated**: `MAX_TASK_STEPS = 12`, `MAX_TASK_REFUSALS = 6` and `MAX_TASK_ERRORS = 6` (`planner.py:178,187,198`) are pinned by a test, and the two measured runs' fingerprint (`failed 6 times without acting — stopping (the last was uia.read_tree)`) is the regression test's input. The mechanism chosen is a per-tool observation budget (`ToolSpec.observation_chars`, `registry.py:74-90`) with `uia.list_windows` at 1 500 characters and a compact one-line-per-window form, because raising the global cap would spend every other tool's context on a tree. - by: planner - basis: `planner.py:240-266,1053,1292-1330,178,187,198`, `uia.py:130-146,475-482,1043-1086`, `registry.py:74-90`, `apps.py:288-307`, `worklog 3.3` (attempt 2: 14 calls / 3 charged / 11 free; read-only 5; the six titles) - supersedes: none - approved-by: user (GR-035 scope; mechanism is the planner's)

- R-023 [2026-10-30 21:20] **8.2's gate is server-side at accept and at promotion, and an already-`trusted` skill whose dry run failed is quarantined at the next scan.** `Proposal.ok` already says a `failed`/`timeout`/`violation` dry run is not acceptable (`proposer.py:327`) and nothing on the accept path reads it (`decide`/`_accept`, `proposer.py:1336-1422`), which is how `notepad-write-verify-text` reached `reviewed`, survived a restart, was promoted to `trusted` and ran silently into the same `AttributeError`. A client-side disable would be a courtesy, not a gate, so the refusal is `ProposalRejected` in `_accept` before the copy (mapped to 422 by `app.py:2342-2343`) and a 409 on `POST /skills/{name}/trust` (`app.py:2162`). The ladder is not changed: `trusted -> quarantined` is already legal (`trust.py:75`), so the already-trusted case needs no new edge and no new level - the scan quarantines it with the recorded reason, which is why the card must show the reason and the Skills tab must show the quarantine. `dismiss`, the 409/422 sentences and `ALLOWED_TRANSITIONS` are preserved. - by: planner - basis: `proposer.py:259-286,327,1336-1422`, `app.py:2162-2186,2306-2360,2342-2349`, `trust.py:62-80,151-176`, `worklog 3.3` (scenario 3 verdict; issue 4) - supersedes: none - approved-by: user (GR-035 scope; mechanism is the planner's)

- R-024 [2026-10-30 21:20] **8.3 closes the echo by making a barge-in earn its place, not by moving the threshold, and it settles the tray double turn by measuring which path fired.** The guard is a scalar: any `speech_start` at `score >= ECHO_BARGE_IN_THRESHOLD` while `speaking` is a barge-in (`loop.py:242`) and `_is_echo` refuses to drop that case on purpose (`:657-658`), so a webcam mic hearing the app's own TTS at 0.80 (all five packaged barges read `"barge-in at vad 0.80"`) cuts the reply and starts a turn. Fixing that by raising 0.8 or lengthening the 250 ms tail (`loop.py:142-145`) is the anti-pattern this branch names: it moves the boundary a real voice has to cross instead of removing the false event. The change is a duration requirement in the driver (`BARGE_IN_MIN_VOICED_MS`, resolved on `speech_end`/`end_of_utterance`) plus "an utterance with no voiced frames runs no turn", which is also what produced the double turn: one tray click's manual turn plus the same acoustic event's open-mic turn (`worklog 3.3`, issue 3). Because two paths could each explain the second turn, the node must record which one fired before changing either - 1.4's rule applied again. `ECHO_TAIL_MS`, `ECHO_BARGE_IN_THRESHOLD` and GR-005's 3 600 ms are pinned unchanged. - by: planner - basis: `loop.py:140-145,215-245,533-545,590-636,638-668`, `triggers.rs:162-177,189-209`, `worklog 3.3` (17 ok / 11 failed / 5 barged-in / 1 cancelled; issues 2 and 3) - supersedes: none - approved-by: user (GR-035 scope; mechanism is the planner's)

- R-025 [2026-10-30 21:20] **8.4 states the fact language explicitly and re-asks once on a mismatch instead of filtering rows afterwards.** The instruction already says "in the language the user writes in" (`extractor.py:373`) and the facts still came out Portuguese for a Spanish turn (`"O utilizador chama-se Luis."`, ids 2/3), because the prompt it applies to carries two authors (`turn_prompt`, `extractor.py:430-448`) and nothing names the language the extraction must use. Deterministic detection over the user's own text (no new dependency) becomes one sentence in the instructions and the prompt, and the summary prompt gets the same sentence (`:388-396`). A mismatched answer raises once into the service's **existing** one-retry (`service.py:14-15,77-84`) rather than being dropped: dropping would silently lose the fact the user asked to remember, which is worse than one extra utility call. The row ids from the packaged run are the regression artefact. - by: planner - basis: `extractor.py:365-386,388-396,399-418,430-448`, `service.py:12-22,77-84`, `worklog 3.3` (scenario 5; issue 6) - supersedes: none - approved-by: user (GR-035 scope; mechanism is the planner's)

- R-026 [2026-10-30 21:20] **8.5 is a per-page layout contract, measured at three sizes, with a CSS-invariant vitest as the regression and no new dependency.** The complaint is not one control: chat is a five-row grid whose four `auto` rows can sum past the viewport and crush the `1fr` conversation row while the composer leaves the screen (`chat.css:44-49`), with hard pixel caps at 168 px and 220 px and a `white-space: pre` diff that scrolls sideways (`:163-172,433-446`); settings is a two-column grid with a fixed rail and a content column that scrolls the document instead of the list (`settings.css:41-49,118`); the wizard hard-codes `190px`/`220px` (`wizard.css:35-37,103`) and confirm scrolls the whole page (`confirm.css:41,133`). The acceptance is therefore measured - 1280×800, 1024×640, 800×560, 200 messages, 50 items, rects and screenshots recorded - and the regression is a vitest that reads the CSS and pins the invariants (exactly one `minmax(0, 1fr)` track, every capped list owns its `overflow-y`, settings' content column has `min-height: 0`). The measurement drives `pnpm dev` with the agent's existing browser tooling, so `package.json` gains nothing and the framework is not changed. - by: planner - basis: `src/pages/chat/chat.css:21-49,163-172,302-316,433-446`, `src/pages/settings/settings.css:24-49,118,388`, `src/pages/settings/wizard.css:10-12,35-37,83,103`, `src/pages/confirm/confirm.css:21,41,133`, `src/pages/overlay/styles.css:12-16`, `package.json` (no Playwright dependency) - supersedes: none - approved-by: user (GR-035 scope; mechanism is the planner's)

CONFIDENCE: 7/10 â€” every cited surface was read on 2026-10-29 and the packaging shape is verified against the Tauri/PyInstaller docs, but three things are honestly unknown until executed: whether the CUDA/onnx tree freezes cleanly (the classic failure), which half of the confirm-window defect actually reproduces, and whether the 3-app task fits `MAX_TASK_STEPS` even after the fixes. Each has a decision point and a recorded fallback; a clean freeze on the first attempt would raise this to 8. **2026-10-30, branch 8 (GR-035): held at 7/10** - the two 2026-10-29 unknowns that were resolved moved out (the tree freezes and ships at 159 797 690 B; the confirm-window half was measured in 1.4), and branch 8's five nodes are grounded in code read today: the observation clamp (`planner.py:245,1292-1330`), the count-only miss (`uia.py:1083-1086`), `Proposal.ok` consulted nowhere (`proposer.py:327,1359-1422`), the scalar barge-in rule (`loop.py:242,657-658`) and the layout's `auto` rows (`chat.css:44-49`). It does not go up because two mechanisms are still measured rather than known - which path produced the tray's second turn, and how far the layout pass spreads across five pages - and because nothing in this branch is real until 8.6 rebuilds the installer and scenario 2 stops ending in `uia.read_tree`; a clean 8.6 (three apps, or a stop that is not this fingerprint) is what raises it to 8.
