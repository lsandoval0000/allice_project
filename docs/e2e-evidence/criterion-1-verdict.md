# SP-6 criterion 1 — the measured verdict

Purpose: let a reader decide whether SP-6's criterion 1 is closed without opening the raw captures.
The page quotes the criterion, reports the numbers one live attempt produced, and states what those
numbers do not prove. The captures it summarises are in `docs/e2e-evidence/raw/` (git-ignored, so
they exist only on the machine that ran it).

## The criterion (quoted)

From `.aiw/plans/allice-computer-control.md:8`:

> - [ ] A natural-language task ("open Notepad, write 'hola', save it") executes across ≥3 windows/apps using UIA-first actions with SendInput fallback, audited step-by-step in a visible task panel.

Quoted verbatim, including its unticked box: this page records the measurement. Ticking SP-6's box
is SP-6's owner's edit, not this page's.

## Verdict: criterion 1 CLOSED

One attempt, 2026-10-29, on the live dev build, driven from the chat composer's **Run as task**.

- Task **`261d3d3ed8584167a23e962058bb7361`**; sidecar interpreter **1988** on port **58849**.
- Audit rows `2026-10-29T21:16:03.654Z` → `2026-10-29T21:20:42.454Z` = **278.8 s**.
- **Three applications reached**, each with the pid its audit row records (below).
- **Terminal event:** `task.done {"ok":true,"steps":71}` — it ended, and it did not stop early.
- **Arithmetic:** 71 calls / 6 charged / 65 free, measured by the shipped predicate; fits in
  `MAX_TASK_STEPS = 12` with 6 actions of headroom, so the ceiling lever was not needed and
  `MAX_TASK_STEPS` stays **12**.

### The three applications

- **Notepad — pid 21732.** Step 1 `app.launch {"name":"bloc de notas"}` → `started notepad.exe
  (pid 21732)`; step 5 wrote **17 characters** into `Text Editor` (`set_edit_text`), step 6 read
  **17 characters** back. Window `Untitled - Notepad`.
- **File Explorer — pid 5184** (the launcher; the window it opened was hwnd **2492606**, hosted by
  the shell `explorer.exe` **8868**). Step 7 launched it, step 9 read a **199-line** UIA tree,
  step 10 clicked `Documents`, step 23 clicked `Address`. Read limit 1 before trusting this row.
- **Calculator — pid 19016** (the launcher; the UWP app it starts is `CalculatorApp.exe` **20752**,
  window **`Calculator`** on `ApplicationFrameHost.exe` 16096).

### The terminal event and the panel

```
event: task.done
data: {"event":"task.done","taskId":"261d3d3ed8584167a23e962058bb7361","ok":true,"steps":71}
```

`docs/e2e-evidence/raw/sp8-2.2-events.log:230-231`. The panel, read from the DOM: `data-state="done"`,
`data-task-port="58849"`, **71 step rows**, footer **`Done — 71 steps`**, `data-tone="done"`. The last
call is step 71 `app.launch {"name":"calculator"}` → `ok`, so there is no stopping call to quote.

### The arithmetic (shipped harness, exit 0)

```
$ uv run --project core python scripts/measure-task.py 261d3d3ed8584167a23e962058bb7361 \
    --sse docs/e2e-evidence/raw/sp8-2.2-events.log
calls     71
charged   6
free      65   (read-only 61, denied 3, error 1)
terminal  task.done {"event": "task.done", "ok": true, "steps": 71, "taskId": "261d3d3ed8584167a23e962058bb7361"}  (docs\e2e-evidence\raw\sp8-2.2-events.log:230)
verdict   fits at MAX_TASK_STEPS = 12 (6 charged, 6 actions of headroom); the last charge is step 71 (app.launch)
```

`scripts/measure-task.py` calls the shipped `planner._spent` for every call; it holds no copy of the
rule. The 3 denials and 1 error are free because nothing ran, and they were not needed to fit.

### Why this closes the criterion

The criterion asks for a natural-language task that executes across ≥3 windows/apps, audited
step-by-step in a visible task panel. This attempt has three application processes launched and
observed with their pids, 71 audited calls, a 71-row visible panel, and a terminal `task.done` with
`ok:true`. SP-8's own anti-pattern names the two shapes that may not be called closed — a run that
reached two apps, or one that produced no terminal event — and this attempt is neither.

The criterion's example words ("open Notepad, write 'hola', save it") are an example, not an extra
requirement; still, be precise about them: this task **wrote but did not save**. The prompt was
pre-registered at 16:40 without a Save As step, on purpose, so the run would not re-enter the call
that lost the sidecar in GR-032. The Save As path is exercised by the six `-m notepad` tests, not by
this task.

### Method

- **One attempt.** The prompt, the three apps, the capture path and the audit offset were written
  into the worklog at 16:40, before the run. Nothing was changed after the click; there is one
  `task.started` and one `task.done` for one task id.
- **Driven from the chat composer's Run as task**, so the panel is part of the evidence rather than
  a side observation.
- **Measured by the shipped harness** against the audit trail plus the saved `GET /events` capture.
- **Build:** `pnpm tauri dev` — a dev build, not the packaged installer. The installed build is
  SP-8 3.3's job.

## Limits of this evidence

### 1. Explorer was reached, but it was not used to answer

Step 24 read the address bar as **12 characters** — `Quick access`, exactly 12 — and the window was
still on `Quick access` afterwards. The `Documents` click at step 10 returned `ok` (`clicked
"Documents" in "File Explorer"`) **without changing the pane**. The listing the answer relied on came
from `shell.run`, not from the Explorer window: step 13 `Get-ChildItem -Path "Documents"` (exit 0,
417 characters) and step 32 `… -File -Force -Name` (exit 0, 248 characters).

So the app was touched, and its tree was read, but the app was not "used to answer the question".
Under the criterion's "≥3 windows/apps" this is a reached application; it is not a demonstration that
Explorer can be driven to a folder.

### 2. Most of the run was free, and free calls are unmetered

65 of the 71 calls were free. Step 32 had already listed the files (248 characters), and the model
then kept asking the same folder for per-letter listings — `-Filter a*`, `b*`, … `z*`, `0*` … `9*`:
**36 calls in steps 35–70**, plus two earlier ones (steps 26 and 33), so **38 of the 71 calls** carry
`-Filter` in the audit slice.

`run_task` bounds charges (`MAX_TASK_STEPS = 12`), refusals (`MAX_TASK_REFUSALS = 6`) and failures
(`MAX_TASK_ERRORS = 6`), but it has **no total-call or wall-clock bound**, so a model that keeps
reading spends nothing and can keep going. **"71 steps" is not "71 actions"**: 6 of the 71 changed
anything.

One correction to the record, visible rather than smoothed: the 16:45 worklog entry says those loop
calls returned "`0 chars`", but the raw slice shows **7 of the 36 result rows in steps 35–70
returned non-zero stdout** (13–52 characters). The loop added nothing to the answer — step 32 had
already listed the files — but "every call returned nothing" is not literally true of the rows on
disk.

### 3. The post-task proposal overclaims what happened

The SP-7 post-task hook fired **40 s** after `task.done` (proposal `059cc6ac…`) and its
`taskSummary` claims "Explorador en Documentos (D:\Users\Luis\Documents) listando 10 carpetas y 10
archivos" — a claim the audit does not support, because the listing came from `shell.run` and the
Explorer pane never left `Quick access` (limit 1). The proposal was quoted, then removed;
`%APPDATA%\Allice\proposals` did not exist before the run and does not exist now.

### 4. The SendInput fallback was not exercised in this attempt

No `input.*` call appears among the 71 — the measured table lists `app.launch`, `uia.*` and
`shell.run` only. The criterion names "UIA-first actions with SendInput fallback"; this attempt
needed no fallback, so the fallback half is not evidenced here. GR-032 records it exercised in the
Explorer create-and-rename run (`ctrl+shift+n`, `type_text`, `f2`, `enter`).

## What this page does not decide

- **The ceiling for a fuller three-app task.** This attempt used 6 of 12 charges, so it says nothing
  about GR-024's 13-action estimate for a task that also saves a file. GR-032, verbatim: "the
  ceiling arithmetic for (g) is still unmeasured". The ceiling was not tested and not raised.
- **The packaged build.** This is a dev build (see Method).
- **Whether the loop in limit 2 should be fixed.** That is the planner's call, not a fact of this
  evidence. It is the named next lever if the loop is judged a defect.

## Where the evidence is

- `docs/e2e-evidence/raw/sp8-2.2-events.log` — 20 886 B; the `GET /events` capture: 1
  `backend.status`, 1 `task.started`, 71 `task.step`, 1 `task.done`, 1 `skill.proposal`.
- `docs/e2e-evidence/raw/sp8-2.2-audit.jsonl` — 49 432 B; this task's **142 rows** (71 calls × 2:
  the gate's decision row, then the result row); the BOM-free rewrite recorded at 16:52.
- `docs/e2e-evidence/raw/sp8-2.2-panel.json` — 18 916 B; the DOM read of the panel (state, port,
  71 rows, footer, tone).

All three are git-ignored (`.gitignore:39`), so they are not in the repository; the numbers above are
quoted from them and from the worklog entry of 2026-10-29 16:45
(`.aiw/worklogs/allice-integration-polish.md`).
