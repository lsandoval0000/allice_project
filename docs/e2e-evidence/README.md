# E2E evidence

Raw artefacts from a live run, kept so a number in a plan or a worklog can be re-measured instead
of re-remembered. Nothing here is a test input for the product; it is what `scripts/measure-task.py`
and the E2E runbook read.

## Layout

| Path           | Committed?           | What it is                                                                                                                                                                                               |
| -------------- | -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `*.rows.jsonl` | yes                  | **Trimmed excerpts** of `audit.jsonl`: only the rows of the task under discussion, verbatim, so the arithmetic can be re-run on a machine whose `%APPDATA%\Allice\audit.jsonl` has since grown or moved. |
| `*.sse.log`    | yes                  | A **trimmed** `GET /events` capture (the terminal event never reaches the audit trail). If it was reconstructed from a quote rather than saved from the run, its first lines say so as SSE comments.     |
| `raw/`         | **no** — git-ignored | The full, untouched captures of a live run: the whole `audit.jsonl` slice, the complete SSE stream, sidecar logs, screenshots. Big, machine-specific, and never quoted in full.                          |

A file at this level must be trimmed to the rows (or frames) that matter and must say where it came
from. A file under `raw/` is evidence of last resort: quote from it into the worklog or the plan,
do not link to it as if it were in the repository.

## The one reproduction this directory exists for

SP-8 node 2.1: the budget arithmetic of GR-032's scenario (b) — the Explorer create-and-rename task
that closed SP-6 criterion 3's Explorer half — must come out at **23 calls / 11 charged / 12 free**,
computed by the shipped `planner._spent`, not by a re-implementation.

```bash
uv run --project core python scripts/measure-task.py c47a6f7a8c3b4bd0a4c58e83426f479e \
    --audit docs/e2e-evidence/gr-032-b.rows.jsonl \
    --sse   docs/e2e-evidence/gr-032-b.terminal.sse.log
```

Expected, and the reason the two files are here:

```
calls     23
charged   11
free      12   (read-only 9, error 2, denied 1)

terminal  task.done {"ok": true, "steps": 23, "taskId": "c47a6f7a8c3b4bd0a4c58e83426f479e"}  (docs\e2e-evidence\gr-032-b.terminal.sse.log:5)

verdict   fits at MAX_TASK_STEPS = 12 (11 charged, 1 action of headroom); the last charge is step 21 (input.hotkey)
```

That is GR-032's own arithmetic, with the rename's `enter` landing as the 11th charge — produced by
`planner._spent`, not by a second implementation of the rule.

`gr-032-b.rows.jsonl` is the 46 real rows of that run (two per call: the gate's decision row and the
call's result row), copied verbatim out of the machine's audit trail. `gr-032-b.terminal.sse.log` is
**reconstructed**: the raw capture was not saved, and GR-032 quotes the payload, so the frame carries
that quote and the run's taskId. Neither file has been edited to make the arithmetic come out — if
they had, the script would be measuring the fixture instead of the rule.

## What does not belong here

- A number without its rows: paste the script's output into the worklog instead.
- Credentials, tokens or anything the audit trail already masks. The audit stores arguments redacted
  and clips strings at 200 characters; keep it that way when trimming.
- Screenshots of the whole desktop for a defect that a DOM read or an audit row settles.
