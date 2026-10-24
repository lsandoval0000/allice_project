# Sub-Plan: Allice Computer Control — Planner–Executor, UIA, SendInput & Vision Grounding
> Slug: allice-computer-control · Parent index: .aiw/global-plan.md · Status: Draft · Created 2026-10-23

## Why
Phase 4: Allice acts on the machine. Delivers the approved hybrid API+GUI control stack — a homegrown planner–executor loop over Windows primitives (Win32 UIA via pywinauto first, PowerShell/COM where programmatic, SendInput GUI fallback, OmniParser V2-style vision grounding only when UIA fails), gated by a confirm-first permission system with tray-based destructive-op confirmation (approved decision 2).

## Success Criteria
- [ ] A natural-language task ("open Notepad, write 'hola', save it") executes across ≥3 windows/apps using UIA-first actions with SendInput fallback, audited step-by-step in a visible task panel.
- [ ] Permission gate: destructive actions (delete, overwrite file, send email/message, process kill, registry) ALWAYS require tray confirmation; non-destructive actions run when `permissions.computerControl` is enabled.
- [ ] UIA tree inspection works on standard apps (Notepad, Explorer, Chrome-style) and degrades gracefully to the vision fallback on custom-drawn apps.
- [ ] OmniParser-style grounding service loads on demand (not resident), stays within VRAM budget alongside the audio stack (~7 GB headroom per options-report §1), and is OFF by default in settings.
- [ ] Every action is written to an audit log (SQLite table or JSONL) with timestamp, tool, target, args, and outcome.
- [ ] `uv run pytest -q`, `uv run ruff check .`, `uv run mypy .` pass; Notepad integration test passes locally (marked `@pytest.mark.notepad`, skipped by default).

## What
- `control/registry.py`: capability-scoped tool registry — every tool declares `capabilities` (e.g. `proc.run`, `fs.write`, `ui.click`, `screen.capture`) checked against the permission gate before dispatch.
- `control/uia.py`: pywinauto `Desktop(backend="uia")` — enumerate windows, dump compact control trees (text representation for the LLM), click/set_text/focus by control identity.
- `control/shell.py`: PowerShell runner (subprocess `powershell -NoProfile -Command`) with cmdlet allowlist parsing + timeout + output capture.
- `control/input.py`: SendInput layer (pyautogui/pynput): move, click, double-click, right-click, type text, hotkey combos, scroll.
- `control/screen.py`: mss screenshot of full screen or window rect → base64 PNG; optional window-targeted capture.
- `control/grounding.py`: OmniParser V2 ONNX detector (+ optionally its captioner) run on demand to produce interactable-element bboxes from a screenshot; maps LLM-chosen element index → screen click target. Only activated when UIA returns an unusable tree, and when `permissions.grounding` enabled.
- `control/planner.py`: PydanticAI agent loop — plan steps (structured), execute step-by-step with observation feedback (UIA tree/screenshot/result text), max-step abort, user cancellation.
- UI: task panel in the chat window (steps + outcomes), tray notification + confirm/cancel for gated actions.

## Context & References

### Documentation & References
```yaml
- url: https://pywinauto.readthedocs.io/en/latest/
  why: backend="uia" API — Desktop(backend="uia"), WindowSpecification, .windows(), control identifiers (title, auto_id, control_type), .click_input(), .set_text(); print_control_identifiers() for tree dumps
- url: https://github.com/microsoft/OmniParser
  why: OmniParser V2 — detector (icon/button bbox) + captioner models from HuggingFace microsoft/OmniParser-v2.0; ~0.6 s/frame on A100, ~1 s on 3060; use as grounding layer only (research verdict)
- url: https://arxiv.org/html/2504.14603v2 (UFO 2)
  why: reference pattern for hybrid UIA+vision control detection — use as design reference, NOT a dependency
- url: https://pyautogui.readthedocs.io/
  why: SendInput-level input primitives (moveTo, click, typewrite, hotkey) — pyautogui wraps SendInput on Windows; pynput as the listener-safe alternative
- url: https://python-mss.readthedocs.io/
  why: fast multi-monitor screenshot capture (mss) — per-monitor indexing for multi-display correctness
- file: .aiw/plans/allice-core-chat.md
  why: agent/event bus patterns; task actions reuse the vision modality picker for screenshot understanding
- file: .aiw/plans/allice-memory.md
  why: procedural_skills table exists; audit log table may be added via the same migration mechanism (append-only ruling)
- file: .aiw/research/options-report.md
  why: §2a primitive priority list (UIA → GUI fallback → vision grounding) and §2a safety notes
```

### Current Codebase Structure
```bash
core/allice_core/{app.py, agent.py, config.py, memory/}   # app, chat agent (run_turn), settings, memory db/migrations
src/pages/chat/chat.ts                                     # message renderer — task panel attaches here
src/pages/settings/tabs/placeholder.ts                     # Permissions tab placeholder to replace
```

### Desired Structure (files to add/modify)
```bash
core/allice_core/control/
├── __init__.py
├── registry.py      # Tool protocol, capability metadata, dispatch + gate
├── gate.py          # permission checks, tray confirm flow (SSE request + wait)
├── uia.py           # pywinauto UIA layer
├── shell.py         # PowerShell runner + allowlist
├── input.py         # SendInput primitives
├── screen.py        # mss capture → PNG base64
├── grounding.py     # OmniParser-style detector service (lazy)
├── planner.py       # plan → execute → observe loop
└── api.py           # /control/* endpoints (start task, cancel, approve/deny)
core/tests/control/{test_registry_gate.py, test_planner.py, test_uia_notepad.py}
src/pages/chat/taskPanel.ts        # step log UI
src/pages/settings/tabs/permissions.ts
```

### Known Gotchas & Library Quirks
```text
# GOTCHA (pywinauto): backend="uia" is REQUIRED for modern apps (win32 backend fails on UWP/Chromium); UIA calls can hang on unresponsive windows — always set timeouts and wrap calls with asyncio.to_thread; pywinauto is NOT async.
# GOTCHA (pywinauto + threading): UIA COM requires CoInitialize per thread — pywinauto handles its own, but calling it from multiple threads concurrently can deadlock; serialize UIA calls through one worker thread/queue.
# GOTCHA (pyautogui): failsafe corners (moving mouse to a screen corner raises an exception) — keep default ON as an emergency stop and document it in the UI; typewrite with non-ASCII needs clipboard paste (use pyperclip + ctrl-v for unicode).
# GOTCHA (mss): monitor indexes — mss uses 0 = all monitors combined, 1..n per monitor; map to Tauri monitor ordering when capturing for grounding.
# GOTCHA (OmniParser): model weights are large (GB-scale HF download) and mixed-license (CC-BY-4.0 components) — download to %APPDATA%\Allice\models\omniparser only when the user enables grounding; keep OFF by default (approved: fallback only).
# GOTCHA (PowerShell): -NoProfile -ExecutionPolicy Bypass; always set a timeout and capture stdout/stderr; never pass unescaped user text — prefer base64-encoded -EncodedCommand for safety.
# GOTCHA (screen coordinates + DPI): UIA/pyautogui coordinates are physical pixels but processes with DPI awareness differ — normalize via ctypes windll.user32.SetProcessDpiAwarenessContext or query GetDpiForWindow; test on this machine's mixed-DPI setup.
# PATTERN (safety): every destructive tool call must go through gate.confirm() — SSE event permission.request to the tray with a pending state; the executor awaits resolution with timeout → auto-deny.
```

## Task Tree
## 1. Tool registry + permission gate  [ ]  owner: builder
### 1.1. Tool registry  [ ]  owner: builder
- accept: each tool exposes name, capability list, arg schema, dry-run flag; dispatch rejects tools lacking enabled capabilities; pytest table-driven
- how: CREATE core/allice_core/control/registry.py — Tool protocol + @tool decorator; capability enum: uia.read, uia.click, input.send, shell.run, screen.capture, fs.path, proc.run
### 1.2. Permission gate + tray confirm  [ ]  owner: builder
- accept: destructive ops emit permission.request on SSE and block until approve/deny/timeout (30 s → deny); non-destructive pass when permissions.computerControl is on; pytest with fake bus
- how: CREATE core/allice_core/control/gate.py — request(scope, summary) → await bus reply; MODIFY src-tauri/src/tray.rs — notification + accept/deny menu injection on permission.request
### 1.3. Permissions tab  [ ]  owner: builder
- accept: toggles for computerControl, screenCapture, webcam, grounding (off by default), destructiveAlwaysConfirm; persisted; effective immediately
- how: REPLACE src/pages/settings/tabs/placeholder.ts (permissions section) — CREATE tabs/permissions.ts

## 2. Windows primitive layers  [ ]  owner: builder
### 2.1. UIA layer  [ ]  owner: builder
- accept: lists top-level windows w/ titles/PIDs; dumps a compact control tree (≤200 lines) for a target window; click + set_text by control path works on Notepad (marked test)
- how: CREATE core/allice_core/control/uia.py — Desktop(backend="uia"), tree compaction (control_type + name + automation id, truncate values), asyncio.to_thread wrapper + single-worker serialization queue
### 2.2. Input layer  [ ]  owner: builder
- accept: move/click/type/hotkey/scroll primitives; unicode typing via clipboard fallback; pytest covers arg validation + failsafe documentation string
- how: CREATE core/allice_core/control/input.py — pyautogui (SendInput underneath) + pyperclip paste path for unicode
### 2.3. Shell layer  [ ]  owner: builder
- accept: runs allowlisted cmdlets with timeout + captured output; non-allowlisted → gate.confirm always; injection-safe via -EncodedCommand
- how: CREATE core/allice_core/control/shell.py — allowlist constant (Get-*, Set-Item within workspace, etc.), EncodedCommand transport
### 2.4. Screen capture  [ ]  owner: builder
- accept: full-screen and per-monitor captures as base64 PNG; coordinates mapped per mss monitor index
- how: CREATE core/allice_core/control/screen.py — mss.grab; gated by permissions.screenCapture

## 3. Planner–executor loop  [ ]  owner: builder
### 3.1. Planning + step execution  [ ]  owner: builder
- accept: pytest with scripted fake tools: multi-step plan executes in order; observation feeds next step; max_steps (default 15) aborts; cancel event stops mid-run
- how: CREATE core/allice_core/control/planner.py — PydanticAI agent (chat or utility model per settings.control.plannerModel default chat) with registered control tools; step log events task.step {idx, tool, args, result, status}
### 3.2. Vision-aware observation  [ ]  owner: builder
- accept: when UIA tree is unusable (empty/tiny) or user enables grounding, a screenshot + bbox list is offered to the model; clicking a listed element dispatches input.click at bbox center
- how: MODIFY planner.py — observation policy: uia tree first; on failure → grounding.describe(screenshot) producing ActionTargets; then SendInput
### 3.3. Task panel UI  [ ]  owner: builder
- accept: steps stream into a collapsible panel in the chat window with tool, target, and outcome; cancel button aborts
- how: CREATE src/pages/chat/taskPanel.ts — subscribe task.* SSE events

## 4. Vision grounding service (OmniParser-style)  [ ]  owner: builder
### 4.1. Lazy detector service  [ ]  owner: builder
- accept: loads detector ONNX only on first grounding request; unloads after idle 2 min; VRAM delta <3.5 GB while loaded; disabled without explicit settings opt-in
- how: CREATE core/allice_core/control/grounding.py — HF microsoft/OmniParser-v2.0 weights → onnxruntime-gpu detector; bboxes → normalized ActionTarget list; model download gated + status events

## 5. Control validation  [ ]  owner: builder
### 5.1. Audit trail  [ ]  owner: builder
- accept: every dispatched action appends to %APPDATA%\Allice\audit.jsonl (ts, tool, capabilities, args, outcome); pytest
- how: CREATE core/allice_core/control/audit.py — JSONL append with lock; wire into registry dispatch
### 5.2. Test suite  [ ]  owner: tester
- accept: pytest suites green (non-GPU); Notepad integration test passes when run locally with -m notepad
- how: CREATE core/tests/control/{test_registry_gate.py, test_planner.py, test_input_validation.py, test_uia_notepad.py}
### 5.3. Live exit check (Phase 4 exit criterion)  [ ]  owner: tester
- accept: multi-app task (>3 windows) completes UIA-first with a GUI fallback step visible; destructive op shows tray confirm and honors deny
- how: manual scripted scenarios: (1) Notepad write+save; (2) Explorer create folder + rename; (3) attempt file deletion → deny → verify untouched; record results

## Implementation Blueprint

### Pseudocode (with CRITICAL details)
```python
# core/allice_core/control/planner.py — condensed executor loop
async def execute_task(task_text: str, cancel: asyncio.Event):
    plan = await plan_agent.run(task_text, output_type=TaskPlan)          # steps: [{tool, args, why}]
    for i, step in enumerate(plan.steps):
        if cancel.is_set(): return TaskResult(aborted=True)
        tool = registry.get(step.tool)
        if not await gate.allow(tool, step):                              # CRITICAL: destructive → tray confirm
            await bus.publish("task.step", {"idx": i, "status": "denied"}); continue
        obs = await registry.dispatch(tool, step.args)                    # to_thread for blocking pywinauto/pyautogui
        await bus.publish("task.step", {"idx": i, "tool": step.tool, "args": redact(step.args), "result": obs.summary})
        if obs.tree_unusable and settings.permissions.grounding:
            targets = await grounding.targets(await screen.capture())
            obs = obs.with_targets(targets)                               # LLM clicks by element id → input.click(center)
    await bus.publish("task.done", {"ok": True})
```

## Validation Loop
L1: `uv run ruff check . && uv run mypy .` (in core/) · `pnpm biome check . && pnpm exec tsc --noEmit` (root)
L2: `uv run pytest -q` (core/) — includes fake-tool planner tests, gate tests, audit tests
L2 (local hardware): `uv run pytest -q -m notepad` (in core/) — real Notepad UIA round-trip
L3 (manual): the three scripted scenarios above; audit.jsonl reviewed; VRAM checked during a grounding run

## Anti-Patterns
- ❌ No vendor computer-use APIs wired as the default executor (approved decision 2: optional pluggable executors only, later; UIA-first homegrown loop is THE path).
- ❌ Never run raw shell passthrough from skill/LLM strings without the allowlist/gate.
- ❌ Don't keep OmniParser resident 24/7 — on-demand only, off by default.
- ❌ Don't call pywinauto directly from async handlers — always to_thread/serialized.
- ❌ Don't log raw user file paths/secrets in the visible task panel — redact args (audit keeps full detail locally).

## Assumptions
- Testing apps (Notepad, Explorer) are present on Windows 10 target machine.
- pywinauto's UIA backend handles the machine's common apps; exotic custom-toolkit apps are the documented vision-fallback case.
- The 23-model catalog includes at least one model capable of reliable screenshot reasoning via the vision modality (e.g. gemini-4-argon-contributor default).

## Risks
- UIA tree flakiness across app updates — mitigated by the layered fallback design + tests marked for real apps.
- OmniParser download size/license acceptance — opt-in setting + license note in the Grounding settings section.
- Mixed-DPI coordinate errors causing misclicks — dedicated normalization function + multi-monitor test step.

## Implementation Notes
- Planner model choice is a settings field (`control.plannerModel`) defaulting to the chat modality — the approved per-modality picker philosophy extended to routing.
- The executor plugin interface (pluggable provider computer-use executors) is intentionally NOT built here — a narrow `ExecutorBackend` protocol stub is acceptable groundwork, activated in a later decision.

## Plan Rulings (append-only — never edit or delete a ruling)

- R-001 [2026-10-23 15:22] Sub-plan created — by: planner — basis: options-report.md §2a + approved decision 2 (hybrid stack, OmniParser fallback, SendInput layer) · supersedes: none · approved-by: n/a
- R-002 [2026-10-23 15:22] Ruling: audit log is JSONL at %APPDATA%\Allice\audit.jsonl (append-only, local) rather than a SQLite table — keeps the memory DB schema stable for its own sub-plan; revisit if querying becomes a need — by: planner — supersedes: none · approved-by: n/a

CONFIDENCE: 7/10 — the loop design is clear and layered, but real-world UIA reliability on arbitrary apps and OmniParser Windows ONNX behavior carry genuine uncertainty; mitigations are built into the tree (fallbacks, tests on real apps).
