# Sub-Plan: Allice Skills System & Webcam Vision
> Slug: allice-skills-vision · Parent index: .aiw/global-plan.md · Status: Active · Created 2026-10-23, amended 2026-10-29

## Why
Phase 5: self-improvement and sight. Delivers the Agent Skills (SKILL.md folder) system with a confirm-first trust ladder, a sandboxed runner behind capability-gated APIs, git-versioned skill library, a Voyager-lite skill proposal loop, and the webcam capture service feeding the vision-modality model (approved decisions 7 + 3). Exit: an auto-created skill survives restart and runs safely.

## Success Criteria
- [ ] Skills in `<skills root>/<name>/SKILL.md` (+ optional `scripts/`, `assets/`, `metadata.json`) load at boot; the Skills tab lists them with trust level, declared capabilities and where the folder lives. The root is `paths.data_dir() / "skills"` (`%APPDATA%\Allice\skills`), so tests are isolated by the existing `ALLICE_DATA_DIR` fixture.
- [ ] Trust ladder enforced: `draft` asks every run; `reviewed` asks unless `skills.allowTrustedSilent` is true; `trusted` runs silently; `quarantined` refuses to run. Any irreversible/destructive tool call inside a skill always confirms through the **existing confirm window** (`permission.request` → `POST /control/requests/{id}`), whatever the trust level. A policy violation (a call to a tool whose capabilities the skill did not declare, or a sandbox protocol violation) auto-quarantines the skill.
- [ ] Sandboxed runner: a skill script can only act through the capability RPC — `fs.read`/`fs.write`/`fs.delete` (confined to the skill's `allowed_paths`), `uia.read`/`uia.act` (through `uia.*`), `input.send` (through `input.*`), `shell.run`, `proc.run` (through `app.launch`). `screen.capture` is declarable but has no registered tool today (grounding captures internally), so a skill cannot take a screenshot in this sub-plan. `subprocess`, `socket`, `os.system` and the delete/rename `os` surface (`remove`/`unlink`/`rmdir`/`rename`/`replace`, stripped outright, so it fails even inside the workspace) are unavailable in the child; a **write-mode** `open()`/`os.open()`, `os.mkdir`, `os.chmod`/`utime` and `shutil.copyfile` are refused when the target resolves outside the run's workspace and the skill's `allowed_paths`, while reads are not restricted anywhere. Escape tests prove exactly that (including that the refused target is left byte- and mtime-identical), and the criterion claims **no kernel boundary**: this is an in-process audit hook, so the residual in Risks is stated, not hidden.
- [ ] After a successful computer-control task, Allice proposes a new `SKILL.md` + minimal script; the proposal passes lint (secrets/destructive regex deny), a dry-run sandbox, and user review before becoming `reviewed`. Exactly one new SSE name carries it: `skill.proposal`.
- [ ] The skills library is its own git repository: every accepted/edit is a commit with a generated message. A skill run writes `audit.jsonl` rows tagged `via: "skill"`, `skill: <name>`, sharing the run's `taskId`, and renders in the chat task panel through the existing `task.*` events (no new renderer).
- [ ] Webcam: on-demand still capture and a 5 s clip (plus a start/stop watch mode at ~1–2 fps) routed to the `vision` slot; "what do you see?" in chat returns a description; a camera-active indicator is visible; `permissions.webcam` off stops capture within one frame.
- [ ] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy` pass in `core/`; `pnpm lint`, `pnpm typecheck`, `pnpm test` pass at the root; sandbox escape tests pass.

## What
- `skills/loader.py`: `Skill` dataclass + `scan(root)`. Reads the YAML frontmatter of `SKILL.md` with `yaml.safe_load` (PyYAML declared directly), validates `name` against the folder, validates `capabilities` against `ALL_CAPABILITIES` (the closed nine, **not** tool names), rejects `fs.*` without `allowed_paths`, and returns `(skills, errors)` so one malformed folder cannot take the sidecar down. The body is read on demand (progressive disclosure).
- `skills/trust.py`: `TrustLevel` state machine (`draft → reviewed → trusted`, `* → quarantined`, plus the one **user-only** exit `quarantined → draft` through `TrustStore.rearm` — never through `set`, `seed` or a rescan, and it lands on `draft` so a re-armed skill must be reviewed again) persisted in the existing `procedural_skills` table through `MemoryStore.transaction()`. The table already exists in schema v1; **no migration is written**.
- `skills/library.py`: the service object (`SkillLibrary`) the routes call — scan, list, set trust, re-arm a quarantine, describe, reveal, and (from branch 2) run. Mirrors `MemoryService`'s shape.
- `skills/runner.py` + `skills/sandbox.py` + `skills/_sandbox_entry.py`: execute a skill entry in a separate stdlib-only interpreter — the real one (`sys._base_executable`, never the `sys.executable` uv trampoline) launched as a **file path**, `-I -S -B -X utf8 <abs>/_sandbox_entry.py <skill entry>`, never `-m` (which would import `skills/__init__.py` and with it PyYAML and sqlite) — and mediate every action over stdio JSON lines. The host resolves each request to a **tool name**, checks the tool's capabilities are covered by the skill's declaration, asks `Gate.allow`, dispatches through `Registry.dispatch(spec, args)`, then writes an audit row tagged `via`/`skill`. A Windows Job Object (pywin32, already installed through `pywinauto`) kills the whole tree on timeout, built from the pid the child reports in its `ready` frame and verified with `IsProcessInJob` (with `taskkill /T /F` whenever that verification fails); before any skill code runs the child also installs an audit-hook write guard that refuses writes outside its workspace and `allowed_paths`.
- `skills/matcher.py`: embedding match of a user turn against skill descriptions using `MemoryService.embedder` (384-d bge-small); a match starts a run, no match falls through to the normal chat turn.
- `skills/proposer.py`: post-task generation (SKILL.md + script), lint, dry run, and the `skill.proposal` publication + accept path (git commit, trust → `reviewed`).
- `vision/webcam.py`: OpenCV (`opencv-python-headless`, declared explicitly) capture service — still, 5 s clip, start/stop watch — enforcing `permissions.webcam` per capture. Routes are declared **inline inside `create_app`**, like every other route in `app.py`; no `APIRouter` is introduced.
- `control/files.py`: `fs.read`/`fs.write`/`fs.delete` as real `ToolSpec`s produced by `fs_tools(*roots)`, confined to those roots, gated and audited exactly like `uia.*`; deliberately **not** in `_DEFAULT_TOOLS` because they need a root.

## Context & References

### Documentation & References
```yaml
# MUST READ — include these in context window
- file: core/allice_core/control/capabilities.py
  why: the closed nine literals (uia.read, uia.act, input.send, screen.capture, shell.run, fs.read, fs.write, fs.delete, proc.run); ALL_CAPABILITIES + is_capability() are the only validators the loader may use
- file: core/allice_core/control/registry.py
  why: ToolSpec fields (name, description, capabilities:frozenset, callable, irreversible, destructive); Registry.dispatch(tool: str | ToolSpec, args) takes a TOOL, never a capability; register() rejects an unknown or empty capability set
- file: core/allice_core/control/gate.py
  why: policy_for(spec, settings) -> "allow"|"confirm"|"deny"; Gate.allow(spec, *, task_id, summary, args, step) -> bool; Gate.request(...) for a confirmation the ladder demands; CONFIRM_TIMEOUT_SECONDS = 90
- file: core/allice_core/control/audit.py
  why: AuditRecord fields and to_wire() (ts, taskId, step, tool, capabilities, decision, args, outcome, detail, durationMs); AuditLog.append(record | Mapping)
- file: core/allice_core/control/planner.py
  why: _run_tool is the reference order (cancel → budget → gate → dispatch → charge → audit → event); _DEFAULT_TOOLS is the shipped tool set; _grounded_registry() is the pattern for a task-scoped Registry copy
- file: core/allice_core/control/service.py
  why: ControlService.gate / .registry; _vision() shows the real vision route (build_model(ModelResolver().resolve("vision", document)))
- file: core/allice_core/memory/db.py
  why: MemoryStore.transaction() is the only write path; connection is documented "don't write through it"; SCHEMA_VERSION = 1, one-shot executescript, no incremental migration runner
- file: core/allice_core/memory/schema.sql
  why: procedural_skills columns (id, name UNIQUE, path, trust DEFAULT 'draft', last_run_at, success_count, fail_count) — "Schema-only in SP-5: SP-7 owns every write"
- file: core/allice_core/memory/service.py
  why: MemoryService.store property (the public MemoryStore) and MemoryService.embedder (Embedder protocol: dimension, ready, embed(texts) -> FloatMatrix, sync)
- file: core/allice_core/config.py
  why: PermissionSettings (incl. webcam) and Settings (models, voice, memory, permissions, opencode — no skills section yet); extra="ignore", defaults fill gaps, ValidationError falls back to all-defaults
- file: core/allice_core/ipc/events.py
  why: TASK_STARTED/TASK_STEP/TASK_DONE/TASK_ERROR and EVENT_NAMES; a new name must be added to EVENT_NAMES or run_flow tests fail
- file: core/allice_core/app.py
  why: create_app owns every route as an inline @app.<verb> closure (memory block ~1064-1190, control block 1192-1300); no APIRouter anywhere
- file: src/shared/api.ts
  why: CHAT_EVENT_NAMES allow-list and dispatchFrame drops unknown names; decodePayload's switch runs above the turnId guard
- file: src/pages/settings/tabs/memory.ts + src/pages/settings/memoryApi.ts
  why: the async-tab precedent (port discovery via invoke("get_sidecar_port"), fetch to 127.0.0.1, failures as data, POST-only mutations because CORS admits GET/POST/OPTIONS)
- file: src/pages/settings/tabs/permissions.ts
  why: exported pure helper + renderXTab(panel, session) + h()/toast(); literal English strings; persist via session; webcam hint currently says nothing opens the camera
- url: https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview
  why: SKILL.md frontmatter (name, description, license, allowed-tools), progressive disclosure, folder layout (skill + scripts/ + references/)
- url: https://agentskills.io
  why: community spec hub — keep folder/metadata shape interoperable
- url: https://docs.opencv.org/4.x/d8/dfe/classcv_1_1VideoCapture.html
  why: cv2.VideoCapture(0, cv2.CAP_DSHOW) on Windows avoids slow MSMF init; cv2.imencode for JPEG
```

### Current Codebase Structure
```bash
# Measured 2026-10-28 — this is what exists, nothing here is aspirational.
core/allice_core/control/
├── capabilities.py     # closed 9-literal Capability + ALL_CAPABILITIES + is_capability()
├── registry.py         # ToolSpec, Registry (register/get/specs/names/dispatch), control_tool
├── gate.py             # policy_for, Gate.allow/request/resolve, PendingRequest, 90 s timeout
├── audit.py            # AuditRecord (no via/skill yet), AuditLog.append, audit.jsonl
├── planner.py          # _DEFAULT_TOOLS (12 tools), BUDGETED_CAPABILITIES (has fs.*), _run_tool
├── service.py          # ControlService: .gate, .registry, .start_task, .resolve, _vision()
├── uia.py / input.py / screen.py / shell.py / apps.py / grounding.py
core/allice_core/memory/
├── db.py               # open_db (v1 one-shot), MemoryStore.transaction()/connection
├── service.py          # MemoryService: .store, .embedder, .find, record_*; store is public
├── schema.sql          # procedural_skills exists, "SP-7 owns every write"
├── embedder.py         # Embedder protocol (384-d), FastEmbedder.embed(texts) -> FloatMatrix
core/allice_core/ipc/{bus.py,events.py,sse.py}   # EventBus.publish(name, payload); EVENT_NAMES
core/allice_core/{app.py,agent.py,config.py,paths.py,main.py}
core/tests/{control,memory,voice}/ + conftest.py  # no tests/skills, no tests/vision
src/pages/settings/
├── shell.ts            # TABS already lists "skills" (line 25); selectTab has no skills branch → placeholder
├── tabs/placeholder.ts # GENERIC fallback for any unhandled tab — not a skills shim, do not touch
├── tabs/{models,voice,avatar,memory,permissions}.ts
├── memoryApi.ts        # async-tab client precedent (POST-only mutations)
└── settings.css        # block__element / card / field / hint
src/pages/chat/{chat.ts,taskPanel.ts}             # task.* + permission.* renderer
src/shared/{settings.ts,api.ts}                   # SkillSettings exists in TS only; allow-list
# Does not exist yet: core/allice_core/skills/, core/allice_core/vision/,
# core/allice_core/control/files.py, src/pages/settings/tabs/skills.ts,
# src/pages/settings/skillsApi.ts, src/pages/chat/proposalCard.ts
# The repo root has no skills/ directory and .gitignore has no skills entry (and needs none).
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/skills/
├── __init__.py
├── loader.py       # SKILL.md frontmatter parse + validation + scan(root) -> (skills, errors)
├── trust.py        # TrustLevel transitions + TrustStore over MemoryStore.transaction()
├── library.py      # SkillLibrary: scan/list/set_trust/rearm/reveal/status (the routes' collaborator)
├── sandbox.py      # guarded subprocess: stdio RPC, JobObject kill, sanitized env
├── _sandbox_entry.py  # child: import stripping + RPC shim, stdlib only
├── runner.py       # trust → confirmation → RPC loop → gate → dispatch → audit(via/skill) → task.*
├── matcher.py      # SkillIndex over MemoryService.embedder; cosine ≥ MATCH_THRESHOLD
├── proposer.py     # generation, lint, dry run, proposal dir, accept (git commit)
└── gitrepo.py      # git CLI helper with -c identity, init on first accept
core/allice_core/vision/{__init__.py, webcam.py}
core/allice_core/control/files.py          # fs_tools(*roots) -> fs.read/fs.write/fs.delete
core/allice_core/config.py                 # MODIFY: SkillSettings + Settings.skills; fix docstring
core/allice_core/control/audit.py          # MODIFY: optional via/skill + to_wire keys
core/allice_core/control/planner.py        # MODIFY: bounded transcript list on ControlDeps
core/allice_core/control/service.py        # MODIFY: proposer hook on a successful task
core/allice_core/ipc/events.py             # MODIFY: SKILL_PROPOSAL + EventNames + TypedDict
core/allice_core/app.py                    # MODIFY: inline /skills/*, /vision/*, /chat matcher hook
core/allice_core/agent.py                  # MODIFY: skill router + run_vision_turn
core/pyproject.toml                        # MODIFY: pyyaml, opencv-python-headless (declared)
core/tests/skills/{test_loader,test_trust,test_settings,test_files,test_sandbox_escapes,test_runner,test_matcher,test_proposer}.py
core/tests/vision/test_webcam.py
core/tests/skills/fixtures/<name>/SKILL.md (+ scripts/)   # 4 fixture skills
src/pages/settings/tabs/skills.ts + src/pages/settings/skillsApi.ts (+ .test.ts)
src/pages/chat/proposalCard.ts (+ .test.ts)
src-tauri/src/tray.rs                      # MODIFY: apply_camera_icon — swap to the camera icon and restore
src-tauri/src/triggers.rs                  # MODIFY: watch_camera — poll GET /vision/status once a second
assets/icons/tray-camera-32x32.png         # ADD: the camera-marked tray variant (none exists today)
# Not created: skills/api.py (no router exists), repo-root skills/, src/pages/settings/tabs/placeholder.ts change
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (capability vs tool): `uia.click` is a TOOL name (planner.py:448, capability `uia.act`); `uia.read` is both a capability and (via uia.read_tree) a tool family. Registry.dispatch takes a tool name/spec — passing "uia.act" returns `unknown tool`. The sandbox RPC must therefore ask for tool names and the runner must check `spec.capabilities <= skill.capabilities`.
# GOTCHA (fs.*): the literals exist but no tool backs them; BUDGETED_CAPABILITIES already lists them. They are NOT in _DEFAULT_TOOLS because they need a root — a task-scoped Registry copy (see _grounded_registry) is how the runner supplies it.
# GOTCHA (audit): Gate.allow writes its own decision row, then the caller writes the outcome row — two rows per call (measured GR-016). Gate rows cannot carry via/skill without changing gate.py; a skill run is correlated by its `taskId` (`skill-<name>-<hex>`), and only the runner's outcome row carries `via`/`skill`.
# GOTCHA (registry dispatch does not gate): dispatch performs no permission check and no audit. The only gated-and-audited sequence today is planner._run_tool (private). The runner must reproduce that order explicitly; do not add a `gate`/`via` parameter to Registry.
# GOTCHA (memory): procedural_skills already exists in schema v1 — writing a migration would be dead code. All writes go through MemoryStore.transaction(); MemoryStore.connection is documented "don't write through it" (tests only). There is no accessor module yet; trust.py is the first.
# GOTCHA (settings): SkillSettings must use `Field(default=False, alias="allowTrustedSilent")` and be added to Settings; the existing parity test (core/tests/control/test_settings.py:70) only covers PermissionSettings, and its block regex targets the MULTI-LINE permissions block. The skills literal is ONE line in settings.ts:229 — a new matcher is required.
# GOTCHA (settings document): extra="ignore" + defaults mean an old document simply gains `skills` at its default; there is no document version and no migration. Update Settings' docstring, which currently says skills is deliberately kept out.
# GOTCHA (routes): every route is an inline @app.<verb> closure inside create_app; there is no APIRouter. `skills/api.py` cannot exist as planned. CORS admits GET/POST/OPTIONS only, so every mutation is a POST (no DELETE).
# GOTCHA (SSE): api.ts drops frames whose name is absent from CHAT_EVENT_NAMES (:381). Adding `skill.proposal` requires events.py + api.ts + the decode switch in the same change, or the card silently never renders.
# GOTCHA (tab shell): `skills` is already in TABS (shell.ts:25); only selectTab needs a branch. placeholder.ts is the generic fallback for every unhandled tab — replacing it would break other tabs.
# GOTCHA (sandbox launch): the child is launched as a FILE PATH — `<interpreter> -I -S -B -X utf8 <abs>/_sandbox_entry.py <skill entry>` — never `-m allice_core.skills._sandbox_entry`, because `-m` executes `skills/__init__.py` (loader → PyYAML, trust → sqlite) inside a child that must be stdlib-only; `-I` alone does NOT strip the venv's site-packages, `-S` does. Measured: 109 modules in the child, no foreign roots, no site-packages.
# GOTCHA (the trampoline trap): `sys.executable` on this machine is a 46 KB uv trampoline whose pid is not the interpreter's, so a job object assigned to it held neither the interpreter nor what the skill spawned (1 survivor in 6 repeats). Launch `sys._base_executable` (when it is a real file, else `sys.executable`), have the child send `{"type":"ready","pid":…}` before any skill code runs, assign the launched pid AND the reported pid, verify with `win32job.IsProcessInJob`, and run `taskkill /T /F /PID` whenever that verification is false — "the call did not raise" is not evidence.
# GOTCHA (write guard): the child installs `sys.addaudithook` before skill code and refuses write-mode `open`/`os.open`, `os.mkdir`/`chmod`/`utime` and `shutil.copyfile` — plus the `remove`/`rename`/`replace` family — when the target resolves outside the run workspace (named in the `start` frame, so an `os.chdir` cannot move the boundary) or the skill's `allowed_paths`; reads stay allowed everywhere. The delete/rename names are ALSO stripped from `os` by the import hook, so they fail even INSIDE the workspace and a skill cannot clean its own temp files — an open question, not a decision; the audit hook is what catches a freshly re-imported `os`. Neither hook can be uninstalled by skill code (rebinding or deleting `sys.addaudithook` is measured not to lift it). A refusal reaches the script as `SandboxViolation`: `the skill sandbox refused to open <path>: writes are allowed only inside the run's workspace and the skill's allowed_paths (<ws>, <notes>)`.
# GOTCHA (sandbox limit): this is an in-process control, not a kernel boundary — do not write an escape test, docstring or UI string that claims containment (the residual is stated once, in Risks).
# GOTCHA (job kill): psutil is NOT a dependency. pywin32 is, via pywinauto==0.6.9 → win32job/win32api. taskkill /T cannot be relied on to catch a grandchild that already re-parented; it runs whenever the membership check is false (not only when the job API raises), because a process outside the job is exactly the tree the job cannot kill.
# GOTCHA (deps): PyYAML is transitive only (ctranslate2/huggingface-hub) — declare it. python-frontmatter is absent — split on the `---` fences by hand. opencv and psutil are absent; only opencv-python-headless is added.
# GOTCHA (paths): `Path.resolve()` follows junctions/symlinks, which is what makes the containment check meaningful on Windows; compare with `os.path.normcase` (case-insensitive) and `os.path.commonpath` so `C:\root` vs `C:\root-evil` and `C:\ROOT` are both handled.
# GOTCHA (skill root): there is no repo-root skills/ and nothing in .gitignore. The root is paths.data_dir()/"skills"; the autouse ALLICE_DATA_DIR fixture isolates tests for free.
# GOTCHA (mypy): cv2 ships no complete stubs — add `cv2`/`cv2.*` to [[tool.mypy.overrides]] like pywinauto, and import it lazily inside functions.
```

## Task Tree
## 1. Loader + trust ladder  [x]  owner: builder
### 1.1. SKILL.md loader + scan  [x]  owner: builder
- accept: `scan(root)` parses frontmatter (`name`, `description`, `version?`, `trust?`, `capabilities?`, `allowed_paths?`, `entry?`, `timeout_s?`), rejects a name that differs from its folder, a capability outside `ALL_CAPABILITIES`, `fs.*` with no `allowed_paths`, a declared `entry` that does not exist, and a body-less file; a folder without SKILL.md is ignored (not an error); one bad skill never raises out of scan; pytest covers the 4 fixtures.
- how: CREATE `core/allice_core/skills/loader.py` — `yaml.safe_load` between the two `---` fences (no python-frontmatter), `is_capability()` for each declared capability, `os.path.expandvars`+`expanduser` on `allowed_paths` (relative entries resolve against the skill folder), `skills_dir()` added to `core/allice_core/paths.py` as `data_dir()/"skills"`; CREATE four fixtures under `core/tests/skills/fixtures/` — `good/`, `bad-frontmatter/` (unparseable YAML), `bad-capability/` (`uia.click` declared as a capability), `missing-entry/` (`entry` pointing at an absent script); MODIFY `core/pyproject.toml` — ADD `pyyaml>=6` explicitly.

### 1.2. Trust ladder + `skills` settings section (D1)  [x]  owner: builder
- accept: the 4×4 table has **7 legal cells, not 6** — `draft→reviewed`, `reviewed→trusted`, `*→quarantined` (4 cells, of which `quarantined→quarantined` is an idempotent repeat rather than an offer) and the single user-only exit `quarantined→draft` — and the other 9 raise `InvalidTrustTransition` (`draft→draft`, `draft→trusted`, `reviewed→draft`, `reviewed→reviewed`, `trusted→draft`, `trusted→reviewed`, `trusted→trusted`, `quarantined→reviewed`, `quarantined→trusted`); `trusted→reviewed` stays **illegal**, so there is no demote edge; `quarantined→draft` is **absent from `ALLOWED_TRANSITIONS`** and reachable only through `TrustStore.rearm(name)`, which lands on `draft` and never on the level the skill held before (so a re-armed skill asks again) — `set(name,"draft")` still raises, `POST /skills/{name}/trust {"trust":"draft"}` still answers 409 with a body saying nothing is allowed from `quarantined` and that it comes back only through an explicit re-arm, and a frontmatter `trust:` edit plus a rescan leaves it quarantined; `rearm` on a skill that is not quarantined raises `InvalidTrustTransition`; rows persist in `procedural_skills` through `MemoryStore.transaction()` and survive a new `TrustStore` instance; a first scan seeds `trust` from the frontmatter and never overwrites it afterwards; the four-cell silent matrix is asserted (`draft` false, `reviewed` = flag, `trusted` true, `quarantined` refuses); `Settings().skills.allowTrustedSilent is False` and a TS↔Python parity test passes.
- how: CREATE `core/allice_core/skills/trust.py` — `TrustLevel`, `REARM_TARGET`, `ALLOWED_TRANSITIONS`, `TrustStore(MemoryStore)` with `seed/get/list/set/rearm/quarantine/record_run/silent_run(level, settings)`, where `rearm` is the only writer that leaves `quarantined` and is deliberately **not** an `ALLOWED_TRANSITIONS` entry (GR-028); MODIFY `core/allice_core/config.py` — CREATE `SkillSettings(BaseModel)` with `allow_trusted_silent: bool = Field(default=False, alias="allowTrustedSilent")` and `model_config = ConfigDict(extra="ignore", frozen=True, populate_by_name=True)`, ADD `skills: SkillSettings = SkillSettings()` to `Settings`, FIX the `Settings` docstring that claims skills is deliberately excluded; CREATE `core/tests/skills/test_settings.py` — MIRROR the helpers in `core/tests/control/test_settings.py` and add a matcher for the single-line `skills: { allowTrustedSilent: false }` literal.

### 1.3. Skills tab (list, trust, reveal)  [x]  owner: builder
- accept: `GET /skills` returns `{available, detail, skills:[{name, description, trust, capabilities, lastRunAt, successCount, failCount, entry, path}], runner:false}`, rescanned per call; `POST /skills/{name}/trust {trust}` applies only a legal transition (409 otherwise) and is visible on the next `GET`; `POST /skills/{name}/rearm` is the only way out of `quarantined` — it lands on `draft` and answers 409 for a skill that is not quarantined; `POST /skills/reveal` opens the skills root; the tab renders name/description/trust/capabilities/last run, shows `quarantined` in red, and no longer renders the placeholder (shell test pins the branch); per trust level it offers exactly these controls — `draft`: Promote to reviewed + Quarantine; `reviewed`: Promote to trusted + Quarantine; `trusted`: Quarantine only; `quarantined`: Re-arm to draft only — with **no Demote button**, because `trusted → reviewed` is not a legal edge and a demote would offer a button the sidecar must refuse, and the quarantined row explains itself in place ("refuses to run; nothing runs until you re-arm it, and a re-armed skill starts again as a draft") instead of showing a generic action with no reason; Run Now is **not** built here (2.2 owns it).
- how: CREATE `core/allice_core/skills/library.py` (SkillLibrary holding root + TrustStore, `status/list/set_trust/rearm/reveal`; `reveal` is `os.startfile(root)` — the person's own click in their own settings window, not a capability call and not an arbitrary path); MODIFY `core/allice_core/app.py` — INJECT the `/skills` closures (`GET /skills`, `POST /skills/{name}/trust`, `POST /skills/{name}/rearm`, `POST /skills/reveal`) inside `create_app` after the memory block, following the memory routes' `available:false + detail` degrade shape; CREATE `src/pages/settings/skillsApi.ts` — MIRROR `src/pages/settings/memoryApi.ts` (invoke `get_sidecar_port`, POST-only mutations, failures as data); CREATE `src/pages/settings/tabs/skills.ts` — MIRROR `src/pages/settings/tabs/permissions.ts` (pure exported helpers + `renderSkillsTab(panel, session)`, `h()`/`toast()`, literal English strings) with a `trustActions(trust)` table that returns the buttons above and nothing else, styles appended to `src/pages/settings/settings.css`; MODIFY `src/pages/settings/shell.ts` — ADD the `skills` branch in `selectTab` and its import; PRESERVE `src/pages/settings/tabs/placeholder.ts`.

### 1.4. Sandboxed `fs.*` control tools (D4) — NEW NODE  [x]  owner: builder
- accept: `fs_tools(root)` returns three specs named `fs.read`/`fs.write`/`fs.delete` carrying exactly `fs.read`/`fs.write`/`fs.delete`; `fs.delete` is `irreversible=True` and `fs.write` is `destructive=True` (it can overwrite), so `policy_for` answers `confirm` for both while the defaults stand; a path outside the root is refused before any I/O — tests cover `..` traversal, an absolute outside path, `%USERPROFILE%` expansion outside, a junction/symlink pointing outside, a case-swapped path **inside** (allowed) and **outside** (refused), and a sibling prefix (`C:\root-evil` vs `C:\root`); none of the three appears in `_DEFAULT_TOOLS`; each is `_budgeted()`.
- how: CREATE `core/allice_core/control/files.py` — a `_within(root, candidate)` helper using `Path.resolve()` + `os.path.normcase` + `os.path.commonpath`, `@control_tool(name="fs.read"|"fs.write"|"fs.delete", ...)` declarations, and `fs_tools(*roots: Path) -> tuple[ToolSpec, ...]`; CREATE `core/tests/skills/test_files.py` (create the junction with `cmd /c mklink /J` when `os.symlink` raises a privilege error). Reason it lives here: both branch 2's RPC allowlist and branch 1's loader rule ("`fs.*` needs `allowed_paths`") are meaningless without a tool behind the literal, and the binding is per skill, so the tools cannot be global.

## 2. Sandboxed runner  [x]  owner: builder
### 2.1. Sandbox subprocess + job kill  [x]  owner: builder
- accept: escape tests prove `subprocess`, `socket`, `os.system` and `os.remove` are unavailable in the child and that a direct call fails without touching the machine; a write-mode `open`/`os.open` and an `os.mkdir` aimed outside the workspace and `allowed_paths` are **refused** while the victim file keeps its bytes and mtime, and the same write plus `mkdir` inside `allowed_paths` (and inside the workspace) succeed with reads outside still allowed; only the stdio RPC reaches the host; a 2 s fixture is killed with its whole tree on timeout (job object) and the run reports `timeout`, the tree test repeating enough rounds to give the race a chance and asserting the **child-reported interpreter pid** is dead, with no survivor left by a passing or a failing round; a deliberately failed membership check still reaps the child (`taskkill` fallback) and records `tree_kill: false`; a protocol violation (unknown message, bad JSON, a tool outside the declared set) ends the run and quarantines the skill.
- how: CREATE `core/allice_core/skills/sandbox.py` — `interpreter_executable()` returns `sys._base_executable` when it exists as a real file, else `sys.executable`; launch `asyncio.create_subprocess_exec(python, "-I", "-S", "-B", "-X", "utf8", str(Path(__file__).with_name("_sandbox_entry.py")), str(skill.entry), cwd=<temp workspace>, stdin=PIPE, stdout=PIPE, stderr=PIPE, env=sanitized_env())` — the entry as a **file path**, never `-m`, because `-m` would execute `skills/__init__.py` (loader/PyYAML, trust/sqlite) in a child that must be stdlib-only, and `-S` is what strips the venv's site-packages; `asyncio.timeout(skill.timeout_s or DEFAULT_TIMEOUT_S)` with `DEFAULT_TIMEOUT_S = 60.0` as the named fallback; kill via `win32job.CreateJobObject` + `SetInformationJobObject(JobObjectExtendedLimitInformation, {LimitFlags: JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE})` + `win32api.OpenProcess(PROCESS_SET_QUOTA|PROCESS_TERMINATE|PROCESS_QUERY_LIMITED_INFORMATION, False, pid)` in an `attach_tree(job, launched_pid, interpreter_pid)` helper that reads the child's `{"type":"ready","pid":…}` frame (bounded by `HANDSHAKE_TIMEOUT_S`), assigns **both** pids, verifies with `win32job.IsProcessInJob`, records the verdict as `tree_kill`, and only then sends `{"type":"start","workspace":…,"allowedPaths":[…]}` — with `taskkill /T /F /PID` running as well whenever that verdict is false, and a non-Windows `proc.kill()` for tests; CREATE `core/allice_core/skills/_sandbox_entry.py` — stdlib-only, installs the import hook that removes `subprocess`/`socket`/`os.system`/`os.remove`, installs `sys.addaudithook(_write_guard)` **before** `runpy.run_path` (refusing write-mode `open`/`os.open`, `os.mkdir`/`rmdir`/`remove`/`rename`/`replace`/`chmod`/`utime`/`truncate` and `shutil.copyfile` outside the `start` frame's workspace + `allowedPaths`, raising `SandboxViolation`), and speaks `{"type":"cap","id","tool","args"}` / `{"type":"cap.result","id","ok","data"}` / `{"type":"done"}` / `{"type":"error"}`; CREATE `core/tests/skills/test_sandbox_escapes.py`.

### 2.2. Runner, gate integration + audit provenance (D3)  [x]  owner: builder
- accept: a run honours the silent matrix (a confirmation for `draft`, one only when the flag is off for `reviewed`, none for `trusted`, a refusal for `quarantined`); every RPC call passes `Gate.allow` before `Registry.dispatch(spec, args)`; a denied call returns `{"denied":true,"reason":...}` to the child and writes no outcome; the outcome row has `via="skill"` and `skill=<name>` while an ordinary record's `to_wire()` has **no** `via`/`skill` keys; the run publishes `task.started/task.step/task.done` (or `task.error`) with `taskId = f"skill-{name}-{hex8}"`; counters update in `procedural_skills`; the tab's Run Now starts a run and its rows appear in the chat task panel.
- how: MODIFY `core/allice_core/control/audit.py` — ADD `via: str | None = None`, `skill: str | None = None` and emit each key in `to_wire()` only when set (PRESERVE every existing field and the positional order of `task_id, tool, decision`); CREATE `core/allice_core/skills/runner.py` — MIRROR the `_run_tool` order from `control/planner.py` (cancel → gate → dispatch → audit → event), bind `fs_tools(*skill.allowed_paths)` into a copied `Registry` (MIRROR `ControlService._grounded_registry`), `gate.request(ToolSpec(name="skill.run", capabilities=frozenset(skill.capabilities), ...), task_id=run_id, summary=...)` for the run-level confirmation; MODIFY `core/allice_core/app.py` — ADD `POST /skills/{name}/run` in the same `/skills` block; MODIFY `src/pages/settings/tabs/skills.ts` — enable Run Now against that route. Reason D3 lives here: the runner is the only writer that knows both the skill identity and the per-call row; shipping the fields without that writer would be dead code, and the planner must never set them.

## 3. Skill invocation + matching  [x]  owner: builder
### 3.1. Description matching  [x]  owner: builder
- accept: with a deterministic fake embedder, a query whose cosine against a fixture skill's description ≥ `MATCH_THRESHOLD` starts that skill and the chat turn still settles (`reply.delta` + `reply.done` for the turn id, plus `task.started` for the run); an unrelated query falls through to the model (asserted by a fake model's reply); the index rebuilds when the skill set changes and is skipped while `embedder.ready` is false.
- how: CREATE `core/allice_core/skills/matcher.py` — `SkillIndex(embedder).rebuild(skills)`, `embed(["<name>: <description>"])` (sync `Embedder.embed(texts) -> FloatMatrix`, gated on `.ready`), cosine ≥ `MATCH_THRESHOLD = 0.55` (provisional; 6.2 records the measured scores); MODIFY `core/allice_core/agent.py` — `ChatAgent` gains an optional `skill_router: Callable[[str], Skill | None]`; in `run_turn`, before `self._model_provider("chat")`, a match starts the run through the runner and returns a one-line `reply.delta`/`reply.done` for the same `turnId`; PRESERVE the existing no-key and failure paths.

## 4. Skill proposal loop (Voyager-lite)  [x]  owner: builder
### 4.1. Proposal generation + lint  [x]  owner: builder
- accept: given a fixture task transcript, the proposer writes `<data home>/proposals/<id>/SKILL.md` (+ script) and never inside the live skills repo; lint rejects a secret-shaped literal, a destructive command and a shell-escape pattern (three fixture cases) and reports them as data; the dry run executes the proposal in the sandbox with `dry_run=True` (no gate, no real tool call) and records its verdict.
- how: CREATE `core/allice_core/skills/proposer.py` — utility-slot generation (`ModelResolver().resolve("utility", document)` + `build_model`), `lint.py`-style regex rules inline, proposal directory under `paths.data_dir()/"proposals"`; MODIFY `core/allice_core/control/planner.py` — ADD a bounded `transcript: list[StepRecord]` to `ControlDeps` (append in `_run_tool` beside the audit row, cap `MAX_TRANSCRIPT_STEPS = 40`); MODIFY `core/allice_core/control/service.py` — after `run_task` returns an outcome with `ok=True`, hand the transcript to the proposer (no-op when no proposer is configured).

### 4.2. Review card, `skill.proposal` event + git versioning (D2)  [x]  owner: builder
- accept: accepting a proposal writes the skill into the skills root, sets trust `reviewed`, and creates a git commit whose message is generated from the change; a second accept of the same id is a 409; `skill.proposal` is in `EVENT_NAMES` **and** `CHAT_EVENT_NAMES` and a frame carrying it reaches the chat page (the card renders name/description/capabilities/diff and Accept/Dismiss); dismissing writes nothing; exactly one new event name exists in the whole sub-plan.
- how: MODIFY `core/allice_core/ipc/events.py` — ADD `SKILL_PROPOSAL = "skill.proposal"`, its `SkillProposal` TypedDict (`proposalId, name, description, capabilities, diff, lint`) and the `EVENT_NAMES` entry; MODIFY `core/allice_core/app.py` — ADD `POST /skills/proposals/{id}` (`{decision:"accept"|"dismiss"}`) and `GET /skills/proposals`; CREATE `core/allice_core/skills/gitrepo.py` — `git -C <skills root> -c user.name=Allice -c user.email=allice@local init/add/commit`, init on first accept; MODIFY `core/allice_core/skills/proposer.py` — publish `SKILL_PROPOSAL` on success; MODIFY `src/shared/api.ts` — ADD the payload interface, the `CHAT_EVENT_NAMES` entry and the decode branch **above** the `turnId` guard; CREATE `src/pages/chat/proposalCard.ts` + `.test.ts` and subscribe it in `src/pages/chat/chat.ts`.

## 5. Webcam vision  [ ]  owner: builder
### 5.1. Capture service  [ ]  owner: builder
- accept: a still returns base64 JPEG with `width`/`height`/`capturedAt` in <1 s with `cv2.CAP_DSHOW`; the camera is released before the response; a 5 s clip is written under the data home and its path returned; a start/stop watch holds one capture open and reports `cameraActive`/`frames` on `GET /vision/status`; with `permissions.webcam` false every entry point answers `available:false` and an active watch releases within one frame; the **tray icon** shows the camera-active state — it swaps to a camera-marked variant while a capture, a clip or a watch holds the device and returns to the default icon when the device is released, driven by polling `GET /vision/status` once a second (no new SSE name, and no chat chip is required); when the swap itself is unavailable (`tray_by_id` answers `None`, `set_icon` returns an error) the swap is skipped and logged and the capture path is unchanged, because the indicator reports state and never gates it; when the polling fails the icon is not guessed at — a failed poll is not a state observation, and after two consecutive failures the icon returns to the default, because the sidecar that could hold the camera is the one that is unreachable and a stale "camera on" icon would be a lie; the Permissions tab no longer says nothing opens the camera.
- how: CREATE `core/allice_core/vision/webcam.py` — `WebcamService(settings_provider)` reading `settings.permissions.webcam` **per capture/frame** (there is no `webcam` capability, so the gate is not involved), lazy `import cv2`, `cv2.VideoCapture(index, cv2.CAP_DSHOW)`, skip up to 5 warm-up frames, `cv2.imencode(".jpg", ...)` at quality 85, always `release()` in `finally`, `mp4v` writer with an MJPEG fallback; MODIFY `core/allice_core/app.py` — inline `POST /vision/capture`, `POST /vision/clip`, `POST /vision/watch`, `POST /vision/watch/stop`, `GET /vision/status`; MODIFY `core/pyproject.toml` — ADD `opencv-python-headless>=4.10` **and** `cv2`/`cv2.*` to the mypy overrides; MODIFY `src/pages/settings/tabs/permissions.ts` — rewrite the webcam hint; MODIFY `src-tauri/src/triggers.rs` — ADD `pub fn watch_camera(app: &AppHandle)` MIRRORING `watch_tray` exactly (`spawn_named("allice-tray-camera", …)` loop on `TRAY_POLL_INTERVAL` = 1 s at `triggers.rs:57`; `app.try_state::<Sidecar>()?.port()` as `read_state` does at `:172`; `send_request(port, "GET", "/vision/status")` — the private helper at `:264`, so **no** HTTP-client dependency is added and port discovery is **not** duplicated; a `json_bool_field` sibling of `json_string_field` at `:319` reading `cameraActive`; the icon update routed through `app.run_on_main_thread` because a tray handle is main-thread-only), and call it from `tray::init` beside the existing `triggers::watch_tray(app, listen)` at `tray.rs:143`; MODIFY `src-tauri/src/tray.rs` — ADD `apply_camera_icon(app: &AppHandle, active: bool)` doing `app.tray_by_id(TRAY_ID)` then `set_icon(Some(CAMERA_ICON))` or `set_icon(app.default_window_icon().cloned())`, with `const CAMERA_ICON: Image<'static> = tauri::include_image!("../../assets/icons/tray-camera-32x32.png")` (compile-time decode — verified against tauri 2.12.5 source: `include_image!` emits `Image::new(rgba, w, h)`, so neither the `image-png` feature nor `Image::from_bytes` is needed and `Cargo.toml` is untouched); ADD `assets/icons/tray-camera-32x32.png` — a 32×32 camera-marked sibling of the icon `builder.icon(...)` already installs from `app.default_window_icon()` at `tray.rs:133` (no camera asset exists today, and the tray currently wears the app icon); no `#[tauri::command]` and no `src-tauri/capabilities/*.json` change, because the poll and the swap are in-process Rust.

### 5.2. Vision turn integration  [ ]  owner: builder
- accept: a chat message matching the fixed vision phrase list ("what do you see", "qué ves", "look at me", "mírame") captures one frame and returns a description streamed on the normal `reply.*` events; `ModelResolver().resolve("vision", document)` + `build_model` are the route (no `for_modality`); the frame is never written to disk; with the webcam off the turn answers with the refusal instead of an image.
- how: MODIFY `core/allice_core/agent.py` — ADD `run_vision_turn(turn_id, prompt, jpeg)` building a `UserPromptPart` with a PydanticAI `BinaryImage` (MIRROR `core/allice_core/control/grounding.py`), streaming through the same `MoodStreamFilter` and publishing the same `reply.*` events; MODIFY `core/allice_core/app.py` — in the `/chat` closure, dispatch to it when the phrase list matches; PRESERVE `run_turn`'s persistence and cancellation paths.

## 6. Skills + vision validation  [ ]  owner: tester
### 6.1. Test suite  [ ]  owner: tester
- accept: the suites are green — loader (4 fixtures), trust transitions + silent matrix, settings parity, fs escapes (traversal/absolute/symlink/case/prefix), sandbox escapes + timeout, runner provenance (`via`/`skill` present on skill rows, absent on ordinary rows), matcher with a fake embedder, proposer lint cases, webcam with a fake capture; `uv run ruff check .` and `uv run mypy` are clean.
- how: run `uv run pytest -q` in `core/` and the new frontend suites via `pnpm test`; collect the exact counts (`N passed / M deselected`) for the report; CREATE any missing test file listed in Desired Structure — do not edit production code.

### 6.2. Live exit check (Phase 5 exit criterion)  [ ]  owner: tester
- accept: a proposal is accepted, the sidecar is restarted through the tray Quit (the real job-object kill), and the skill runs at `reviewed` without a prompt; a second skill whose declared capability is `fs.delete` still shows the confirm window while its trust is `trusted` and refuses on Deny; every step is labelled `witnessed` / `driven programmatically` / `not run`; **only** SP-6 behaviours measured as PASS are used (a Notepad task per `5.1(a)`), never the OPEN Explorer rename or the 3-app scenario.
- how: manual protocol on the reference machine — Notepad task → proposal card → Accept → tray Quit → relaunch → Run Now; then promote the `fs.delete` fixture to `trusted`, run it, observe the confirm window, Deny, and confirm the file still exists; record measurements and the `audit.jsonl` lines (`via:"skill"`, `skill:`, shared `taskId`).

## Implementation Blueprint

### Data Models
```yaml
# <skills root>/<name>/SKILL.md frontmatter (canonical) — `<skills root>` is %APPDATA%\Allice\skills
name: save-notepad-note          # MUST equal the folder name (lowercase, hyphenated)
description: Save text into a Notepad window and store it on disk. Use when the user asks to write/save notes.
version: 1.0.0
trust: draft                     # draft | reviewed | trusted | quarantined — seeds the DB row ONCE
capabilities: [uia.read, uia.act, fs.write]   # closed nine; uia.click is a TOOL, not a capability
allowed_paths: ["%USERPROFILE%\\Documents\\Allice"]   # required whenever fs.* is declared
entry: scripts/main.py           # optional; absent = instructions-only skill
timeout_s: 30                    # optional wall-clock bound; absent = the sandbox default (60 s)
```

```text
capability        -> the tool the RPC may name
uia.read          -> uia.list_windows / uia.read_tree / uia.get_text
uia.act           -> uia.click / uia.set_text
input.send        -> input.type_text / input.hotkey / input.click_at / input.scroll
proc.run          -> app.launch
shell.run         -> shell.run / shell.run_irreversible (irreversible=True)
fs.read/write/del -> fs.read / fs.write / fs.delete   (new, root-bound, control/files.py)
screen.capture    -> (no registered tool today; grounding captures internally in control/screen.py)
```

```jsonc
// settings.json — the sidecar now reads this section (D1)
"skills": { "allowTrustedSilent": false }
```

```python
class SkillProposal(TypedDict):
    proposalId: str
    name: str
    description: str
    capabilities: list[str]
    diff: str      # unified diff of SKILL.md (+ script) vs. nothing / any previous accepted version
    lint: list[str]  # empty when clean; the card shows them as warnings
```

### Pseudocode (with CRITICAL details)
```python
# core/allice_core/skills/runner.py — the gated path for one RPC call (condensed)
async def _serve(self, run: RunState, msg: CapRequest) -> dict[str, object]:
    spec = run.registry.get(msg.tool)                 # TOOL name, never a capability
    if spec is None:
        raise SandboxViolation(f"unknown tool {msg.tool}")
    if not spec.capabilities <= run.skill.capabilities:
        raise SandboxViolation(f"{msg.tool} needs {sorted(spec.capabilities)}")  # -> quarantine
    # CRITICAL: gate BEFORE dispatch, exactly like planner._run_tool
    allowed = await self._gate.allow(
        spec, task_id=run.task_id, summary=task_summary(spec.name, msg.args),
        args=msg.args, step=run.steps,
    )
    if not allowed:
        return {"denied": True, "reason": "refused by the permission gate"}   # no outcome row
    started = time.perf_counter()
    observation = await run.registry.dispatch(spec, msg.args)                # spec, not capability
    self._audit.append(AuditRecord(
        task_id=run.task_id, tool=spec.name,
        # planner._outcome_decision is private and importing planner pulls pydantic-ai + the
        # control package's DPI setup; the rule is one line, so spell it here.
        decision="denied" if observation.status == "denied" else "allow",
        step=run.steps, capabilities=tuple(sorted(spec.capabilities)), args=msg.args,
        outcome=observation.status, detail=observation.detail or observation.summary,
        duration_ms=round((time.perf_counter() - started) * 1000.0, 1),
        via="skill", skill=run.skill.name,                                   # D3
    ))
    await self._bus.publish(TASK_STEP, TaskStep(
        taskId=run.task_id, index=run.steps, tool=spec.name,
        target=task_summary(spec.name, msg.args), status=observation.status,
    ))
    return {"ok": observation.status == "ok", "data": clip_value(dict(observation.data))}
```

```python
# core/allice_core/control/files.py — containment is checked before any I/O
def _within(root: Path, candidate: Path) -> bool:
    # CRITICAL: resolve() follows junctions/symlinks, so a link inside the root that points
    # outside lands outside; normcase makes the Windows comparison case-insensitive; commonpath
    # refuses a sibling that merely shares a prefix (C:\root-evil vs C:\root).
    resolved_root = Path(os.path.normcase(str(root.resolve())))
    resolved = Path(os.path.normcase(str(candidate.resolve())))
    try:
        return os.path.commonpath([str(resolved_root), str(resolved)]) == str(resolved_root)
    except ValueError:            # different drives
        return False

@control_tool(name="fs.write", description="Write text to a file inside an allowed root.",
              capabilities=["fs.write"], destructive=True)
def write_text(root: Path, path: str, text: str) -> Observation: ...
```

```python
# core/allice_core/vision/webcam.py — the switch is read per capture, never at boot
def capture(self) -> Frame:
    if not self._settings().permissions.webcam:
        return Frame(available=False, detail="the webcam is switched off in Settings")
    import cv2                                   # lazy: importing the sidecar must stay cheap
    cap = cv2.VideoCapture(self._index, cv2.CAP_DSHOW)
    try:
        for _ in range(5):                       # DSHOW's first frames are often black
            ok, frame = cap.read()
        ...
    finally:
        cap.release()                            # privacy: never hold the device between calls
```

## Validation Loop
L1 Syntax & Style: `cd core && uv run ruff check . && uv run mypy`
L1 Syntax & Style (frontend): `pnpm lint && pnpm typecheck`
L2 Unit: `cd core && uv run pytest -q` · `pnpm test`
L2 Live vision (one real image request, `mimo-v2.6-flash` per GR-003/GR-009): `cd core && uv run pytest -q -m live tests/vision -s`
L3 End-to-end: node 6.2 protocol — Notepad task → proposal card → Accept → tray Quit → relaunch → Run Now; then the `fs.delete` fixture at `trusted` → confirm window → Deny → file intact. Record `audit.jsonl` rows with `via`/`skill`.

## Anti-Patterns
- ❌ Don't pass a capability where a tool name is expected (`Registry.dispatch("uia.act")` returns `unknown tool`); map calls to tool names and check `spec.capabilities ⊆ skill.capabilities`.
- ❌ Don't add `fs.*` to `_DEFAULT_TOOLS` — they have no root there; bind them per skill through a copied `Registry`.
- ❌ Don't run skill scripts with raw shell/exec passthrough — the stdio capability RPC is the only action path. And don't claim the sandbox is a kernel boundary: it is an in-process audit hook plus a stripped import surface (no `ctypes`/`subprocess`/`socket`), a sanitized env, a temp cwd and a verified job kill — defence in depth. Say "the ordinary routes are closed", never "the child cannot escape".
- ❌ Don't auto-trust generated skills — proposals enter as `draft`; only the user's Accept promotes to `reviewed`.
- ❌ Don't build a second confirmation path (no tray menu, no chat button that answers): the confirm window + `POST /control/requests/{id}` is the only one (SP-6 R-009).
- ❌ Don't add a second SSE name: `task.*` already renders a skill run, and `skill.proposal` is the only new one; `api.ts` drops anything else silently.
- ❌ Don't replace `placeholder.ts` or add an `APIRouter`/`skills/api.py` — neither exists in this codebase's patterns.
- ❌ Don't write to `MemoryStore.connection` or add a schema migration — `procedural_skills` is already in v1; use `transaction()`.
- ❌ Don't keep the webcam open between captures; don't capture when `permissions.webcam` is off.
- ❌ Don't concatenate every SKILL.md body into the agent prompt — description-only at routing time.

## Assumptions
- The user accepts that the skills library lives under `%APPDATA%\Allice\skills` as its own git repo (not a repo-root folder), so an installed app works and no `.gitignore` entry is needed.
- `git` is on `PATH` for the user's account; the identity is supplied per invocation (`-c user.name=Allice -c user.email=allice@local`) so a missing global config cannot fail a commit.
- The reference machine has one usable camera and a desktop session (the same assumption SP-6's `notepad` marker already carries).
- SP-6's capability registry, gate, audit and vision-slot path are usable as committed (`dd10c92`); the OPEN Explorer/UIA items (GR-024) are not needed by anything in this sub-plan (GR-025).

## Risks
- **The sandbox is an in-process control, not a kernel boundary** — the residual, stated precisely: the audit hook and the import hook both live inside the interpreter they police, so a C extension the child manages to import, a debugger attached to it, or a memory attack is not contained, and an int file descriptor handed in from outside is not path-checked. A skill also cannot delete its own temp files, because `os.remove`/`rmtree` stay blocked even inside the workspace (an open question, not a decision). What is closed is every ordinary route — process creation, the network, the destructive `os` surface and arbitrary file writes — and the real boundary remains the trust ladder, mandatory review and the gate every RPC passes through in 2.2.
- OpenCV on Windows: MSMF/DSHOW quirks and a device that another app holds. `CAP_DSHOW` is the default with a release-per-capture rule; a failure is returned as data, never as a crash.
- `mp4v` encoding depends on the FFmpeg build inside the wheel; the writer falls back to MJPEG and the clip path is reported either way.
- Generated-skill lint cannot catch everything — human review is mandatory by design.
- 5 s clips and watch mode keep a device open by definition; the watch loop re-checks the switch every frame and the indicator is the mitigation.
- The embedding threshold is provisional until 6.2 records measured scores; a false positive costs one confirmed run, not an action.

## Implementation Notes
- Audit provenance is real now: `AuditRecord.via`/`.skill` are written by the runner; the planner never sets them; `Gate`'s decision rows stay untagged and are correlated by the run's `taskId` (`skill-<name>-<hex8>`). Two rows per call is the existing pattern (GR-016).
- A skill cannot take a screenshot in this sub-plan: `screen.capture` has a literal and a switch but no registered tool (grounding captures internally). Do not register a capture tool here — it is named as a follow-up, and `permissions.screenCapture` continues to gate only the grounding capture.
- `permissions.webcam` is enforced in `vision/webcam.py` because the closed vocabulary has no webcam capability and a webcam frame is not a control tool; do not stretch `screen.capture` to cover it.
- `GET /vision/status` is the camera-active signal and the **tray icon is the indicator** (GR-027, R-015): `triggers::watch_camera` polls that route once a second exactly as `watch_tray` polls `GET /voice/status`, so no SSE name is involved and no port discovery is duplicated — the poll reads `app.try_state::<Sidecar>()?.port()`, the same handle the tray check mark already uses. A chat chip is optional and out of scope; the tray is where the state is shown.
- `skills/api.py` is not created; the route closures live in `create_app` beside the memory and control blocks, following the eight `/memory/*` closures added by SP-5.
- Node 1.3 ships without Run Now on purpose: the button is enabled by 2.2, so exactly one node owns the run path.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:26] Sub-plan created — by: planner — basis: options-report.md §2f + approved decisions 7 & 3 · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:26] Ruling: sandbox is a subprocess with stdio capability-RPC + import-surface stripping + job-kill, not an in-process restriction — in-process Python sandboxing is not credible — by: planner — supersedes: none · approved-by: n/a
- R-003 [2026-10-28 23:05] **Stale-fact correction pass.** The plan was written 2026-10-23, before SP-2…SP-6 landed; an explorer survey (2026-10-28) measured 24 contradictions. Corrected here: the frontmatter example (`uia.click` is a tool name `planner.py:448`, capability is `uia.act`); the loader's validator (`ALL_CAPABILITIES`, not registry tool names); `Registry.dispatch(tool, args)` takes a tool, never a capability, and performs no gate/audit; the only gated sequence is `planner._run_tool`; `AuditRecord` had no provenance; `procedural_skills` has no Python accessor and needs no migration (v1); `Settings` has no `skills` section and the existing parity test covers only `PermissionSettings`; `permissions.webcam` exists but nothing reads it; `placeholder.ts` is the generic fallback (not a skills shim); routes are inline `@app.*` closures with no `APIRouter`; `ModelResolver.resolve("vision", document)` (no `for_modality`); PyYAML is transitive only, `python-frontmatter`/`opencv`/`psutil` are absent; `skills/` does not exist and no `.gitignore` entry is needed; tests live in `core/tests/<area>/`. Also corrected: "confirmed via tray" → the SP-6 confirm window (GR-013), and `screen.capture` is a capability with **no registered tool** (grounding captures internally), so the criterion no longer claims a skill can take a screenshot. — by: planner — basis: explorer survey 2026-10-28 (cited file:line) + GR-024/GR-025 · supersedes: the corresponding statements in R-001's plan text · approved-by: n/a (fact correction under GR-026)
- R-004 [2026-10-28 23:05] **D1 placed in 1.2.** A Python `SkillSettings` (`allow_trusted_silent: bool = Field(default=False, alias="allowTrustedSilent")`) is added to `Settings`, plus its own TS↔Python parity test in `core/tests/skills/test_settings.py` — the existing parity test targets the multi-line `permissions` block and the `skills` literal is one line, so reusing its regex silently matches nothing. It lives in the trust node because the silent matrix is the only reader: `reviewed` runs silently only when the flag is true, `trusted` always, `draft` never. — by: planner — basis: GR-026 (1) + `src/shared/settings.ts:145-147,229` + `core/allice_core/config.py:221-260` + `core/tests/control/test_settings.py:70-88` · supersedes: none · approved-by: user (GR-026)
- R-005 [2026-10-28 23:05] **D2 placed in 4.2.** Skill runs publish only the existing `task.started/step/done/error` (the chat panel already renders them); the single new name is `skill.proposal`, added to `core/allice_core/ipc/events.py` (`EVENT_NAMES` + a `SkillProposal` TypedDict) **and** `src/shared/api.ts` (`ChatEventPayloads`, `CHAT_EVENT_NAMES`, the decode branch above the `turnId` guard) in the same change, because `dispatchFrame` drops unknown names (`api.ts:381`). Accept is `POST /skills/proposals/{id}` (CORS admits GET/POST only). No other new SSE name is permitted in this sub-plan, which is why the camera-active signal is a `GET /vision/status` field (R-010). — by: planner — basis: GR-026 (2) + `api.ts:151-189,381` + `events.py:141-162` · supersedes: none · approved-by: user (GR-026)
- R-006 [2026-10-28 23:05] **D3 placed in 2.2.** `AuditRecord` and `to_wire()` gain optional `via` and `skill`, emitted only when set so every existing row stays valid and greppable; the **runner** writes them, because it is the only producer that knows the skill identity and the per-call row. `Gate`'s decision rows stay untagged on purpose (no `gate.py` change): a skill run is correlated by its `taskId`, and two rows per call is the pattern SP-6 measured (GR-016). — by: planner — basis: GR-026 (3) + `control/audit.py:84-107` + `control/gate.py:209-240` · supersedes: none · approved-by: user (GR-026)
- R-007 [2026-10-28 23:05] **D4 placed in new node 1.4** (`core/allice_core/control/files.py`). `fs.read`/`fs.write`/`fs.delete` become real `ToolSpec`s produced by `fs_tools(*roots)`; they are bound per skill into a copied `Registry` (MIRROR `_grounded_registry`) and never added to `_DEFAULT_TOOLS`, because a global registration would have no root to confine to. Confinement is `resolve()` + `normcase` + `commonpath`, refusing traversal, absolute outside paths, env-expanded outside paths, junctions/symlinks, case-swapped outside paths and sibling prefixes; `fs.delete` is `irreversible` and `fs.write` is `destructive` (it can overwrite), so the gate asks for both. It sits in branch 1 because both the loader rule (`fs.*` requires `allowed_paths`) and branch 2's RPC allowlist depend on the tool existing. — by: planner — basis: GR-026 (4) + `capabilities.py:20-30` + `planner.py:174-175,1130-1143` · supersedes: none · approved-by: user (GR-026)
- R-008 [2026-10-28 23:05] **Routing and library location settled.** `skills/api.py` is dropped: routes are inline closures inside `create_app` (matching the eight `/memory/*` closures), and the logic lives in `skills/library.py`. The library root is `paths.skills_dir() == data_dir()/"skills"`, not a repo-root `skills/`: `paths.py` is the single computation of durable state, an installed app has no repo checkout, and a nested repo at the project root would be app-rewritten committed state. Tests inherit isolation from the existing `ALLICE_DATA_DIR` fixture; the root `.gitignore` needs no entry. — by: planner — basis: `app.py:1192-1300` + `paths.py:51-61` + no `skills/` and no ignore entry (measured 2026-10-28) · supersedes: the plan text's `skills/api.py` and repo-root `skills/` · approved-by: n/a (fact correction under GR-026)
- R-009 [2026-10-28 23:05] **Job-kill mechanism: a Windows Job Object through pywin32.** `psutil` is not a dependency; `pywin32` is, because `pywinauto==0.6.9` brings it, so `win32job`/`win32api` are available with no new dependency. `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` kills the child *and its grandchildren* when the handle closes, including on a sidecar crash or a timeout; `taskkill /T /F /PID` stays only as a fallback when the job call fails, because a re-parented grandchild can escape it. Nested jobs are legal on Windows 8+, so assigning is safe even under the shell's own job. — by: planner — basis: `core/pyproject.toml:36-39` (pywinauto pin) + `uv.lock` (no psutil) measured 2026-10-28 · supersedes: the `pywin32 JobObject or psutil-kill` wording · approved-by: n/a (fact correction under GR-026)
- R-010 [2026-10-28 23:05] **Webcam wheel and enforcement.** `opencv-python-headless>=4.10` is added explicitly (it is absent today, neither wheel): headless because nothing uses a GUI window, and the GUI build links Qt plugins that collide with the WebView2/Tauri process on Windows for no benefit; `cv2` joins the mypy overrides like `pywinauto`. `permissions.webcam` is enforced in `vision/webcam.py`, read **per capture/frame** from the settings provider: the closed capability vocabulary has no webcam capability and a webcam frame is not a control tool, so `policy_for` is not the right place (and stretching `screen.capture` would gate the camera on the wrong switch). The camera-active indicator is a chat chip fed by `GET /vision/status`; the tray is not used because D2 allows exactly one new SSE name and a tray poll would duplicate port discovery. — by: planner — basis: GR-026 + `config.py:242` + `gate.py:158-161` (webcam never consulted) + `permissions.ts:60-64` (copy says nothing opens the camera) · supersedes: the `opencv-python` assumption and the tray-indicator clause of criterion 6 · approved-by: n/a (fact correction under GR-026)
- R-011 [2026-10-28 23:05] **1.3 ships the tab without Run Now; 2.2 enables it.** The run path does not exist until the runner does, and a route that answers "not wired" would enshrine a stub in a "done" node. The tab owns list/trust/reveal and renders the button disabled; 2.2 owns enabling it and proving the panel rows. One owner per criterion. — by: planner — basis: dependency order (1.3 → 2.2) + `app.py`'s `available:false` degrade convention · supersedes: the original 1.3 acceptance clause "run now (respects gate)" · approved-by: n/a (plan-internal dependency correction)
- R-012 [2026-10-28 23:05] **6.2 uses only PASSing SP-6 behaviour.** The exit check's creation half runs a Notepad task (`5.1(a)`, measured PASS: 13 steps, 7 charged, file written and model-verified), never the Explorer rename (`5.1(b)`) or the 3-app scenario (`5.1(g)`), which stay OPEN under GR-024. The destructive half uses an `fs.delete` fixture skill at `trusted`, which needs no planner at all. This keeps the Phase-5 exit within SP-7's own evidence. — by: planner — basis: GR-024 (OPEN criteria) + GR-025 (SP-7 started on override) · supersedes: the original "run a task" wording · approved-by: n/a (dependency correction under GR-025)
- R-013 [2026-10-29 01:10] **Node 2.1 aligned with the sandbox that was built and measured (GR-029), and the three claims that said the opposite removed.** The plan described the child as `sys.executable -I -m allice_core.skills._sandbox_entry` with a job object on the launched pid and no write control, and stated as a *residual* that `open()` on an absolute path is not blocked. That is no longer what the code does, so the document is aligned with `core/allice_core/skills/{sandbox.py,_sandbox_entry.py}` and its tests. (1) **Launch** is a file path — `interpreter_executable() -I -S -B -X utf8 <abs>/_sandbox_entry.py <entry>` — never `-m`, because `-m` executes `skills/__init__.py` (loader → PyYAML, trust → sqlite) inside a child that must be stdlib-only, and `-I` alone does not strip the venv's site-packages while `-S` does; the child was measured at 109 modules with no foreign roots and no site-packages. (2) **Kill** targets the real interpreter: `sys.executable` on this machine is a 46 KB uv trampoline whose pid is not the interpreter's, and a job assigned to it left 1 survivor in 6 repeats; the child now sends `{"type":"ready","pid":…}` before any skill code, both pids are assigned, `IsProcessInJob` verifies membership, and `taskkill /T /F /PID` runs as well whenever that verification is false; the tree test repeats 10 rounds (100 rounds clean, no orphans) and asserts the child-reported pid is dead, so "the call did not raise" is no longer accepted as evidence. (3) **Write guard**: the child installs `sys.addaudithook` before skill code and refuses write-mode `open`/`os.open`, the `remove`/`rename`/`replace`/`mkdir`/`rmdir`/`chmod`/`utime`/`truncate` family and `shutil.copyfile` when the target resolves outside the run workspace (named in the `start` frame, so `os.chdir` cannot move it) or the skill's `allowed_paths`; reads stay allowed everywhere, and the hook cannot be lifted by rebinding or deleting `sys.addaudithook`. (4) The residual is now stated precisely and identically in Risks and Gotchas: an in-process control, not a kernel boundary — a C extension, a debugger or a memory attack inside the child is not contained, an int fd handed in from outside is not path-checked, and a skill cannot clean its own temp files because `os.remove`/`rmtree` stay blocked even inside the workspace (an open question, not a decision). Amended: criterion 3's residual clause, the anti-pattern line, the "sandbox reality" gotcha (replaced by launch / trampoline / write-guard / limit entries), the job-kill gotcha's fallback clause, Risks bullet 1, the `## What` sandbox sentence, and node 2.1's `accept:` (adds: refused write leaves the victim byte- and mtime-identical while a write and `mkdir` inside `allowed_paths` succeed, `os.mkdir` outside refused, the tree test asserts the child-reported pid under repeats, a forced failed membership check still reaps the child) and `how:`. Not changed: every other node, both branch shapes, and R-001/R-002 — R-002's architecture (separate interpreter + stdio capability RPC + job kill) still stands and is **not** superseded; the audit hook is added *inside* that child as hardening so that no claim rests on in-process policing alone. CONFIDENCE stays 8/10 because branch 2 (node 2.2) is still unbuilt and the residual is now located rather than closed. — by: planner — basis: GR-029 (2026-10-29 00:40) + the measured code `core/allice_core/skills/sandbox.py`, `core/allice_core/skills/_sandbox_entry.py` and `core/tests/skills/test_sandbox_escapes.py` (`TREE_REPEATS = 10`; `test_a_write_outside_the_workspace_is_refused_and_allowed_paths_stay_writable`; `test_a_failed_membership_check_still_kills_the_child`) · supersedes: criterion 3's "`open()` on an absolute path is not blocked" clause; the "don't claim `open()` is blocked when it is not" anti-pattern; the "sandbox reality" gotcha; the job-kill gotcha's "only as a fallback when the job API fails" clause; **R-009's "`taskkill /T /F /PID` stays only as a fallback when the job call fails" clause** (its pywin32/KILL_ON_JOB_CLOSE/nested-jobs content stands); Risks bullet 1; node 2.1 `accept:` and `how:`; the `## What` `-m` launch sentence · approved-by: n/a (fact correction under GR-029)

- R-014 [2026-10-29 01:45] **Quarantine stops being terminal: exactly one user-only edge out, `quarantined → draft` (GR-028).** The 1.2 table said six legal cells of sixteen and `quarantined` able to reach only itself, so one false-positive policy violation disabled a skill for good, the only recovery being a hand-deleted `procedural_skills` row. Nodes 1.2 and 1.3 are amended to the shipped branch-1 code (`core/allice_core/skills/{trust.py,library.py}`, `app.py:1348-1396`, `src/pages/settings/tabs/skills.ts:34-60`): (1) **1.2** now states the delta explicitly — **7 legal cells of 16**, six of them `set`'s (`draft→reviewed`, `reviewed→trusted`, `*→quarantined`, whose `quarantined→quarantined` member is an idempotent repeat rather than an offer) plus `quarantined→draft`, which lives only in `TrustStore.rearm` and is deliberately **absent** from `ALLOWED_TRANSITIONS`, so `set`, `seed` and a rescan cannot lift a quarantine; it lands on `draft`, never on the level the skill held, so the ladder is walked again from the bottom and the next run asks; `trusted→reviewed` stays illegal, so there is no demote edge; the other 9 pairs still raise `InvalidTrustTransition`. (2) **1.3** carries the route (`POST /skills/{name}/rearm` → `SkillLibrary.rearm` → `TrustStore.rearm`, 409 for a skill that is not quarantined) and the per-level control set, which **1.3 states verbatim and is the only place that does** — promote where the ladder allows it, Quarantine at every level that can still run, Re-arm to draft only at `quarantined`, and **no Demote button** because there is no legal `trusted → reviewed` edge — plus a sentence on the quarantined row saying why it refuses and that a re-armed skill starts again as a draft, so the person is never offered a generic action with no reason. (3) The `What` bullet and the 1.2 `how` are aligned to the shipped names (`seed`, not `upsert`; `REARM_TARGET` added), which is drift correction, not new scope. Everything else in the ladder stands: `draft → reviewed → trusted`, `* → quarantined`, every other pair raises, and a quarantined skill still refuses every run. — by: planner — basis: GR-028 + `core/allice_core/skills/trust.py:72-80,100-124,281-307` (`ALLOWED_TRANSITIONS`, the 409 wording and its re-arm hint, `rearm`) + `core/allice_core/skills/library.py:178-190` + `core/allice_core/app.py:1373-1396` + `src/pages/settings/tabs/skills.ts:47-60` (the shipped control table) + `core/tests/skills/test_trust.py` · supersedes: the 1.2 acceptance clause authored under R-001 ("`draft→reviewed→trusted` allowed, `*→quarantined` allowed, everything else raises" — i.e. `quarantined` terminal) and the matching `What` bullet; no later ruling restated it, so R-002…R-013 are untouched · approved-by: user (GR-028, 2026-10-28)
- R-015 [2026-10-29 01:45] **The camera-active indicator is a tray icon swap, and R-010's chip clause is withdrawn (GR-027).** R-010 replaced criterion 6's tray indicator with a chat chip on two grounds — "a tray poll would duplicate port discovery" and D2 allows exactly one new SSE name. The first is contradicted by shipped code: `triggers::watch_tray` already polls `GET /voice/status` once a second from a named tray worker, reading `app.try_state::<Sidecar>()?.port()` through a private `send_request`, so a second poll duplicates no port discovery and creates no event at all — exactly GR-027's point. Node 5.1 is amended: the icon swaps to a camera-marked variant while a capture, a clip or a watch holds the device and returns to `app.default_window_icon()` when it is released, driven by polling `GET /vision/status`; the swap is skipped and logged when `tray_by_id` answers `None` or `set_icon` fails, because the indicator reports state and never gates capture; and a failed poll is not a state observation — after two consecutive failures the default icon returns, since the sidecar that could hold the camera is the one that is unreachable and a stale "camera on" icon would be a lie. The node's `how` names the mechanism, verified against tauri 2.12.5 source rather than assumed: `AppHandle::tray_by_id` (`tauri-2.12.5 src/app.rs:846`) + `TrayIcon::set_icon(Option<Image>)` (`src/icon.rs:199`), the camera asset compiled in with `tauri::include_image!` (which emits `Image::new(rgba, w, h)` at compile time, so no `image-png` runtime feature and no `Cargo.toml` change is needed), a new `assets/icons/tray-camera-32x32.png` because no camera-marked asset exists, and no new `#[tauri::command]` or `src-tauri/capabilities/*.json` entry because the poll and the swap are in-process Rust. Capture, clip, watch and the per-capture `permissions.webcam` rule are untouched, and criterion 6 stands as written. R-010's other content — the headless OpenCV wheel and per-capture enforcement — still stands. — by: planner — basis: GR-027 + `src-tauri/src/triggers.rs:57,172,264,319` (`TRAY_POLL_INTERVAL`, `read_state`, `send_request`, `json_string_field`) + `src-tauri/src/tray.rs:133` (`default_window_icon`) + tauri 2.12.5 `src/app.rs:846` / `src/icon.rs:199` / `tauri-macros` `include_image` + `assets/icons/` listing (no camera variant) · supersedes: R-010's "the camera-active indicator is a chat chip; the tray is not used" clause, and with it the 5.1 clause "MODIFY the chat page — add the camera-active chip" and the Implementation Notes line that said the tray is not used · approved-by: user (GR-027, 2026-10-28)

CONFIDENCE: 8/10 — branch 1 (1.1–1.4) is 9/10 and executable as written: every function it calls exists (`MemoryStore.transaction`, `is_capability`, `policy_for`, `Registry.register`, `app.py` closures), and the two new files it needs are fully specified. The residual 1 point is branch 2's sandbox depth — launch, write guard and tree kill are now measured (GR-029), but it remains an in-process control, so containment of a C extension, an attached debugger or a raw fd is not claimed — plus branch 4's generated-skill lint, both mitigated by defence in depth and mandatory review; raising it needs node 2.2's gated run and one real proposal end-to-end in 6.2.
