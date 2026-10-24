# Sub-Plan: Allice Skills System & Webcam Vision
> Slug: allice-skills-vision · Parent index: .aiw/global-plan.md · Status: Draft · Created 2026-10-23

## Why
Phase 5: self-improvement and sight. Delivers the Agent Skills (SKILL.md folder) system with a confirm-first trust ladder, a sandboxed runner behind capability-gated APIs, git-versioned skill library, a Voyager-lite skill proposal loop, and the webcam capture service feeding the vision-modality model (approved decisions 7 + 3). Exit: an auto-created skill survives restart and runs safely.

## Success Criteria
- [ ] Skills in `skills/<name>/SKILL.md` (+ optional scripts/, assets/, metadata.json) load at boot; skills tab lists them with trust level and capabilities.
- [ ] Trust ladder enforced: `draft` asks every run; `reviewed` runs silently (when `skills.allowTrustedSilent` = reviewed included); `trusted` runs silently; any destructive op inside a skill always confirms via tray regardless of trust; policy violations auto-quarantine the skill.
- [ ] Sandboxed runner: skill scripts can only call the capability API (fs.read/fs.write whitelisted dirs, ui.click, screen.capture, proc.run-with-confirm) — direct subprocess/shell access is blocked (escape tests prove it).
- [ ] After a successful computer-control task, Allice proposes a new SKILL.md + minimal script; the proposal passes lint (secrets/destructive regex deny), a dry-run sandbox, and user review before becoming `reviewed`.
- [ ] `skills/` is a git repo: every auto-edit = commit with generated diff message; chat log records which skill ran and when (audit integration).
- [ ] Webcam: on-demand still capture (and optional 5 s clip / 1–2 fps periodic mode) routed to the vision-modality model; "what do you see?" in chat returns a description; tray indicator shows camera-active state; privacy toggle kills all capture.
- [ ] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` pass; sandbox escape tests pass.

## What
- `skills/loader.py`: parses SKILL.md YAML frontmatter (name, description, version, trust, capabilities, allowed_paths) + validates against the Agent Skills convention (progressive disclosure: description tells the agent when to use it; body loaded only on selection).
- `skills/trust.py`: trust state machine (draft → reviewed → trusted; → quarantined on violation) persisted in the procedural_skills memory table (created in the memory sub-plan).
- `skills/runner.py` + `skills/sandbox.py`: executes skill scripts (Python or PowerShell) inside a restricted subprocess with a capability RPC server exposed over stdin/stdout JSON lines; scripts NEVER get raw OS access.
- `skills/proposer.py`: post-task skill generation (SKILL.md + script), lint rules, dry-run, review dialog in chat.
- `vision/webcam.py`: OpenCV capture service; endpoints `POST /vision/capture` (still), `POST /vision/clip` (5 s), mode toggle for periodic; frames → vision model (opencode-go vision modality via the resolver); webcam permission + tray state.
- Skills selection: user request → description-embedding match (memory embedder) → load SKILL.md body → execute with args.

## Context & References

### Documentation & References
```yaml
- url: https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview
  why: Agent Skills open convention — SKILL.md frontmatter fields (name, description, license, allowed-tools semantics), progressive disclosure pattern, folder layout (skill + scripts/ + references/)
- url: https://agentskills.io
  why: community spec hub — keep folder/metadata shape interoperable so skills work across harnesses
- url: https://docs.opencv.org/4.x/d8/dfe/classcv_1_1VideoCapture.html
  why: cv2.VideoCapture(0, cv2.CAP_DSHOW) on Windows avoids slow MSMF init; frame→JPEG encode for the vision model
- file: .aiw/plans/allice-computer-control.md
  why: control registry + gate are the capability backends skills call through; runner MUST reuse registry dispatch, not bypass it
- file: .aiw/plans/allice-memory.md
  why: procedural_skills table + embedder singleton for skill matching; memory db migration pattern
- file: .aiw/research/options-report.md
  why: §2f recommended safe-first architecture (trust ladder, generation loop steps a–c, capability-gated runtime, git audit)
```

### Current Codebase Structure
```bash
core/allice_core/control/{registry.py, gate.py, audit.py}   # capability tools + permission gate + audit
core/allice_core/memory/{db.py, embedder.py}                # procedural_skills table, embeddings
core/allice_core/{agent.py, app.py, config.py}              # chat agent + SSE bus
src/pages/settings/tabs/placeholder.ts                      # Skills tab placeholder to replace
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/skills/
├── __init__.py
├── loader.py       # SKILL.md parse + validation + library scan
├── trust.py        # ladder state machine + persistence (procedural_skills)
├── sandbox.py      # restricted subprocess: capability RPC over stdio, no network/fs beyond grants
├── runner.py       # orchestrate: gate → sandbox exec → result + audit + memory counters
├── matcher.py      # embedding match request → skill (description field)
├── proposer.py     # Voyager-lite: generate SKILL.md draft, lint, dry-run, review
└── api.py          # /skills/* endpoints
core/allice_core/vision/webcam.py   # capture service
core/tests/skills/{test_loader.py, test_trust.py, test_sandbox_escapes.py, test_proposer.py}
core/tests/vision/test_webcam.py
skills/.gitignore  (work dir only; skills/ itself is committed)
src/pages/settings/tabs/skills.ts
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (Agent Skills convention): `name` must match folder name (lowercase, hyphens); `description` is what the model sees at routing time — keep it a one-line capability statement with trigger hints; SKILL.md body only loaded on use (progressive disclosure — do not concatenate all bodies into prompts).
# GOTCHA (sandboxing): Python cannot be truly sandboxed in-process — the ONLY sane design is a separate subprocess with a minimal RPC surface (stdin/stdout JSON lines), no user-site imports beyond a stdlib allowlist, cwd = temp workspace, and the host performing every real action via registry.dispatch. Windows job objects (via pywin32 JobObject or psutil-kill) enforce kill-on-timeout.
# GOTCHA (git on Windows): commits from the sidecar need git available in PATH; use git CLI (not a lib) with `-c user.name=Allice -c user.email=allice@local` so a missing global git config doesn't fail; skills/ must be its own git repo (nested) so app-repo history stays clean.
# GOTCHA (lint of generated skills): deny regexes must include shell metacharacter escapes, hidden encoding tricks (base64 decode → exec), token env reads, and known destructive cmdlets (Remove-Item -Recurse, reg delete, format, del /s).
# GOTCHA (cv2 + DSHOW): CAP_DSHOW opens faster and avoids MSMF 2–5 s stalls; releasing the camera promptly matters (privacy + the mic/echo interplay).
# GOTCHA (privacy): webcam capture and TTS/mic share devices — a camera-active tray badge + hard-off permissions.webcam toggle are required UX (approved decision 8).
# PATTERN: destructive-op confirmation reuses control/gate.py exactly — never build a second confirm path.
```

## Task Tree
## 1. Loader + trust ladder  [ ]  owner: builder
### 1.1. SKILL.md loader  [ ]  owner: builder
- accept: parses frontmatter (name/description/version/trust/capabilities/allowed_paths); rejects malformed folders; scans skills/ at boot; pytest with 3 fixture skills (good, bad-frontmatter, missing-scripts)
- how: CREATE core/allice_core/skills/loader.py — YAML frontmatter via python-frontmatter or manual PyYAML; validate name==folder, capabilities ⊆ registry capabilities
### 1.2. Trust ladder  [ ]  owner: builder
- accept: state machine transitions enforced (draft→reviewed→trusted; any→quarantined on violation); persisted in procedural_skills; pytest covers all transitions incl. invalid
- how: CREATE core/allice_core/skills/trust.py — trust.get/set over memory db.py connection; violation hook from sandbox/audit
### 1.3. Skills tab  [ ]  owner: builder
- accept: lists skills (name, description, trust, last run); buttons: run now (respects gate), trust promote/demote, open folder; quarantined shown red
- how: REPLACE src/pages/settings/tabs/placeholder.ts (skills section) — CREATE tabs/skills.ts; CREATE core/allice_core/skills/api.py

## 2. Sandboxed runner  [ ]  owner: builder
### 2.1. Sandbox subprocess  [ ]  owner: builder
- accept: escape tests prove: script calling os.remove / socket / subprocess directly is denied or unavailable; only capability RPC works; kill-on-timeout works (2 s fixture)
- how: CREATE core/allice_core/skills/sandbox.py — spawn `python -m allice_core.skills._sandbox_entry` with restricted env, temp cwd; stdio JSON-line RPC: {cap, args} → registry.dispatch result; CREATE core/allice_core/skills/_sandbox_entry.py
### 2.2. Runner + gate integration  [ ]  owner: builder
- accept: run flow honors trust ladder (draft asks, reviewed/trusted silent when allowTrustedSilent, destructive always via gate); first-run shows a review card in chat; success/failure updates memory counters + audit
- how: CREATE core/allice_core/skills/runner.py — MIRROR gate usage from control/planner.py; run in asyncio task; publish task.* events

## 3. Skill invocation + matching  [ ]  owner: builder
### 3.1. Description matching  [ ]  owner: builder
- accept: "take a screenshot and say what's on it" resolves to a fixture skill via embedding similarity ≥ threshold; no match → normal agent turn
- how: CREATE core/allice_core/skills/matcher.py — embedder.embed(skill.description) cached at boot; query cosine; MODIFY agent.py — intercept user turns through matcher before plain chat

## 4. Skill proposal loop (Voyager-lite)  [ ]  owner: builder
### 4.1. Proposal generation + lint  [ ]  owner: builder
- accept: after a successful task run, proposer emits skills/<name>/SKILL.md draft + minimal script; lint rejects secrets/destructive/escape patterns (fixture cases); pytest
- how: CREATE core/allice_core/skills/proposer.py — utility-model structured generation from the task transcript; lint.py regex rules; dry-run = execute in sandbox with dry_run=True (no side effects)
### 4.2. Review dialog + git versioning  [ ]  owner: builder
- accept: review card shows summary + diff; Accept → trust=reviewed + git commit with generated message; auto-commit on every skill edit; pytest asserts a commit exists after accept
- how: MODIFY proposer.py — review flow via SSE + chat card; CREATE skills git helper in proposer.py (subprocess git commit with fallback identity)

## 5. Webcam vision  [ ]  owner: builder
### 5.1. Capture service  [ ]  owner: builder
- accept: still capture returns base64 JPEG in <1 s (DSHOW); 5 s clip mode and 1–2 fps periodic mode work; service releases camera between captures; hard-off toggle stops everything instantly
- how: CREATE core/allice_core/vision/webcam.py — cv2.VideoCapture(CAP_DSHOW); modes: on-demand still, clip, periodic; gated by permissions.webcam; tray badge event camera.state
### 5.2. Vision turn integration  [ ]  owner: builder
- accept: "what do you see?" captures a frame and the vision-modality model describes it in chat; frames never persisted unless memory extraction adds a fact
- how: MODIFY agent.py — vision intent path: webcam.capture → resolve vision model → image + prompt turn; reuse resolver.for_modality("vision")

## 6. Skills + vision validation  [ ]  owner: builder
### 6.1. Test suite  [ ]  owner: tester
- accept: pytest suites green: loader, trust transitions, sandbox escapes, proposer lint, webcam mocked-capture path
- how: CREATE core/tests/skills/* (listed above) + core/tests/vision/test_webcam.py (cv2 mocked)
### 6.2. Live exit check (Phase 5 exit criterion)  [ ]  owner: tester
- accept: auto-created skill survives restart at trust=reviewed and runs silently; destructive op inside a skill confirms via tray even at trusted
- how: manual: run a task → accept proposed skill → restart app → invoke skill; then modify skill to delete a file → observe confirm; record results

## Implementation Blueprint

### Data Models
```yaml
# skills/<name>/SKILL.md frontmatter (canonical)
name: save-notepad-note          # MUST equal folder name
description: Save text into a Notepad window and store it on disk. Use when the user asks to write/save notes.
version: 1.0.0
trust: draft                     # draft | reviewed | trusted | quarantined
capabilities: [uia.read, uia.click, fs.write]
allowed_paths: ["%USERPROFILE%\\Documents\\Allice"]
```

### Pseudocode (with CRITICAL details)
```python
# core/allice_core/skills/sandbox.py — capability RPC (condensed)
async def run_skill(skill: Skill, entry: str, args: dict) -> SkillResult:
    ws = temp_workspace()                                    # fresh temp dir; cleaned after
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "allice_core.skills._sandbox_entry",
        cwd=ws, stdin=PIPE, stdout=PIPE, stderr=PIPE,
        env=sanitized_env())                                  # no ALICE_* secrets, no user PATH extras
    async with asyncio.timeout(skill.timeout_s or 60):
        await send(proc, {"cmd": "run", "entry": entry, "args": args})
        while (msg := await recv(proc)) and msg["type"] == "cap":
            # CRITICAL: every capability call re-enters registry + gate — trust/destructive rules apply INSIDE skills too
            out = await registry.dispatch(msg["cap"], msg["args"], via="skill", skill=skill.name)
            await send(proc, {"type": "result", "data": out})
    ...
# _sandbox_entry.py (runs in child): the child imports NOTHING but stdlib; a tiny RPC shim maps its requests
# to the parent over stdio — os.remove/socket/subprocess use is possible in theory, so the shim's module
# import hook strips os.remove/os.system/subprocess/socket from the child's namespace (defense in depth), and
# the parent kills the job on timeout or protocol violation (quarantine trigger).
```

## Validation Loop
L1: `uv run ruff check . && uv run mypy .` (in core/) · `pnpm biome check . && pnpm exec tsc --noEmit` (root)
L2: `uv run pytest -q` (core/) — incl. sandbox escape fixtures and proposer lint cases
L3 (manual): full proposal → review → restart → silent-run protocol; webcam "what do you see?" check with camera badge visible

## Anti-Patterns
- ❌ Don't run skill scripts with raw shell/exec passthrough — capability RPC only.
- ❌ Don't auto-trust generated skills — proposals enter as `draft`; only user review promotes to `reviewed` (approved decision 7).
- ❌ Don't keep the webcam open between captures; don't capture when permissions.webcam is off.
- ❌ Don't concatenate every SKILL.md body into the agent prompt — progressive disclosure (description-only at routing time).
- ❌ Don't write skill metadata in a parallel JSON store — procedural_skills table is the state of record.

## Assumptions
- OpenCV (opencv-python) installs cleanly on this machine (common; if not, fallback to ffmpeg-based capture noted as risk).
- The user accepts that skills/ is a git repo nested inside the project repo.

## Risks
- Python sandboxing is inherently leaky — defense in depth (import stripping + restricted env + temp cwd + job-kill + gate) is honest about this; high-trust destructive operations always confirm regardless.
- cv2/MSMF quirks on some cameras — CAP_DSHOW default with CAP_MSMF fallback flag in settings.
- Generated-skill lint can't catch everything — human review step is mandatory by design.

## Implementation Notes
- Skill execution results feed the audit trail (control/audit.py) with `via: "skill"` provenance.
- Skill bodies may request screenshots — those calls count against permissions.screenCapture like any other.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:26] Sub-plan created — by: planner — basis: options-report.md §2f + approved decisions 7 & 3 · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:26] Ruling: sandbox is a subprocess with stdio capability-RPC + import-surface stripping + job-kill, not an in-process restriction — in-process Python sandboxing is not credible — by: planner — supersedes: none · approved-by: n/a

CONFIDENCE: 7/10 — trust/gate/loader design is solid and grounded in the approved decisions; sandbox depth and generated-skill lint completeness are the honest uncertainty, mitigated by defense in depth and mandatory review.
