#!/usr/bin/env python
"""One control task's budget arithmetic, measured with the shipped charge predicate.

``scripts/measure-task.py <taskId>`` answers one question per task: **which calls spent one of the
task's** ``MAX_TASK_STEPS`` **actions, and why** - by asking the shipped rule, never a copy of it.

Two inputs:

* ``audit.jsonl`` (``<data home>/audit.jsonl``, overridable with ``--audit``) - one row per gate
  decision and one per dispatched call, written by :mod:`allice_core.control.gate` and
  :mod:`allice_core.control.planner`. Rows are grouped into *calls* by ``step``: the gate's row
  first, the call's result row second.
* a saved ``GET /events`` capture (``--sse``) - the terminal event (``task.done`` / ``task.error``)
  never reaches the audit trail, so it is read from a capture. ``event:``/``data:`` frames are
  accepted, SSE comments (``:``) are skipped, a JSONL envelope works too, and events are filtered by
  task id, so a log holding several tasks is fine.

The arithmetic is the shipped predicate, imported and called::

    from allice_core.control import planner
    planner._spent(spec, args, observation)      # the one place a charge is decided

``spec`` is the real :class:`~allice_core.control.registry.ToolSpec` from
``planner.default_registry()`` - so ``shell.run``'s allowlist check and
:data:`~allice_core.control.planner.BUDGETED_CAPABILITIES` are the shipped ones - ``args`` are the
row's own arguments, and ``observation`` is rebuilt from the row's ``outcome``, the only field of
:class:`~allice_core.control.registry.Observation` the predicate reads. ``MAX_TASK_STEPS`` is read
from the shipped module as well, so raising the ceiling changes the verdict without editing this
script.

Three things are reported rather than guessed:

* **A row that cannot be rebuilt is not free.** A call whose gate row has no result row (the
  sidecar died mid-call) is ``not run`` - it is neither charged nor free, and the verdict says the
  charge count is a lower bound.
* **A gate refusal has no observation.** The gate writes one row and never dispatches, so
  ``_spent`` is not applicable: the call is ``refused`` (free, GR-023) and said to be so.
* **A tool with no spec in the shipped registry** (``fs.write`` inside a skill run, a grounded
  task's ``click_target``) cannot be measured at all: the report marks it and the exit code says
  the arithmetic is incomplete.

The audit stores arguments **redacted** - credential keys masked, strings clipped at
``redact.MAX_ARG_CHARS`` (200). A clipped ``shell.run`` cmdlet is measured from its prefix, so the
script warns when a string sits exactly on that bound.

Exit codes::

    0  the report was produced and every call was measured
    2  bad command line (argparse)
    3  the task id has no rows in the audit file
    4  the SSE log could not be read (not UTF-8, no frames, a truncated frame, bad JSON)
    5  the arithmetic is incomplete: an unreadable audit line, or a call the shipped rule cannot
       classify (unknown tool, unexpected row shape)

Usage::

    uv run --project core python scripts/measure-task.py <taskId> --sse docs/e2e-evidence/raw/x.log
    cd core && uv run python ../scripts/measure-task.py <taskId>

Stdlib only. The one import that is not stdlib is the sidecar package itself, which is the point.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

EXIT_OK: Final = 0
EXIT_BAD_COMMAND_LINE: Final = 2
EXIT_UNKNOWN_TASK: Final = 3
EXIT_BAD_LOG: Final = 4
EXIT_INCOMPLETE: Final = 5

#: A frame the capture may hold. Only the ``task.*`` family is read; anything else is skipped.
_TASK_EVENTS: Final = frozenset({"task.started", "task.step", "task.done", "task.error"})

#: The two names that end a task. ``task.started``/``task.step`` as the *last* event mean the task
#: never reported an end - the honest answer for a run whose sidecar was lost (GR-032's (g)).
_TERMINAL_EVENTS: Final = frozenset({"task.done", "task.error"})


def _ensure_core_importable() -> None:
    """Fallback path for a bare interpreter that does not have the sidecar package installed.

    ``uv run --project core python scripts/measure-task.py`` needs nothing from this. It keeps
    ``python scripts/measure-task.py`` working from a checkout, by adding ``<repo>/core`` - the
    package root - when ``allice_core`` cannot be found at all.
    """
    if importlib.util.find_spec("allice_core") is not None:
        return
    core = Path(__file__).resolve().parents[1] / "core"
    if (core / "allice_core").is_dir():
        sys.path.insert(0, str(core))


_ensure_core_importable()

from allice_core.control import planner  # noqa: E402 - the path bootstrap above must run first
from allice_core.control.audit import audit_path  # noqa: E402
from allice_core.control.redact import MAX_ARG_CHARS  # noqa: E402
from allice_core.control.registry import Observation, ToolSpec  # noqa: E402

# --------------------------------------------------------------------------- the audit trail


@dataclass(frozen=True, slots=True)
class Row:
    """One line of ``audit.jsonl``, in the shape this script reads.

    The fields are the ones the accounting needs; everything else in the row (``capabilities``,
    ``durationMs``, ``via``, ``skill``) is left on disk. ``line`` is kept so a problem can name the
    exact line a person should open.
    """

    line: int
    ts: str
    task_id: str
    step: int
    tool: str
    decision: str
    outcome: str
    args: Mapping[str, Any]
    detail: str


def _row_from(payload: Mapping[str, Any], line: int) -> Row | None:
    """A :class:`Row` from one JSON object, or ``None`` when a required field is missing."""
    task_id = payload.get("taskId")
    tool = payload.get("tool")
    step = payload.get("step")
    decision = payload.get("decision")
    outcome = payload.get("outcome")
    if not isinstance(task_id, str) or not task_id:
        return None
    if not isinstance(tool, str) or not tool:
        return None
    if not isinstance(step, int) or isinstance(step, bool):
        return None
    if not isinstance(decision, str) or not isinstance(outcome, str):
        return None
    args = payload.get("args")
    return Row(
        line=line,
        ts=payload.get("ts") if isinstance(payload.get("ts"), str) else "",
        task_id=task_id,
        step=step,
        tool=tool,
        decision=decision,
        outcome=outcome,
        args=args if isinstance(args, Mapping) else {},
        detail=payload.get("detail") if isinstance(payload.get("detail"), str) else "",
    )


def _read_audit(path: Path) -> tuple[list[Row], list[str]]:
    """Every parseable row in ``path``, plus one message per line that was not.

    A failure here is never silent: the caller prints the messages and refuses to present an
    arithmetic it could not read in full (exit 5), because a row it skipped might be a call.
    """
    problems: list[str] = []
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        problems.append(f"not valid UTF-8 at byte {exc.start} ({exc.reason}); decoded leniently")
        text = raw.decode("utf-8", errors="replace")

    rows: list[Row] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            problems.append(f"line {number}: not JSON ({exc.msg} at column {exc.colno})")
            continue
        if not isinstance(payload, Mapping):
            problems.append(f"line {number}: not a JSON object")
            continue
        row = _row_from(payload, number)
        if row is None:
            problems.append(f"line {number}: no usable taskId/tool/step/decision/outcome")
            continue
        rows.append(row)
    return rows, problems


# --------------------------------------------------------------------------- one task's calls


@dataclass(frozen=True, slots=True)
class Call:
    """One tool call: its gate row and, when the call returned, its result row.

    ``result`` is the observation status (``ok``/``denied``/``timeout``/``aborted``/``error``/
    ``unavailable``) or ``None`` when the call never returned one. ``decision`` is the gate's own
    word for the row it wrote first - ``allow``/``approved`` for a dispatched call, ``denied``/
    ``timeout``/``cancelled`` for a refusal, ``budget`` for the pre-gate stop.
    """

    step: int
    tool: str
    decision: str
    gate_outcome: str
    args: Mapping[str, Any]
    result: str | None
    detail: str
    lines: tuple[int, ...]


def _calls(rows: Sequence[Row]) -> tuple[list[Call], list[str]]:
    """Group a task's rows into calls by ``step``, in step order.

    The shape is structural, not inferred: the gate writes its decision row **before** dispatch, so
    the first row of a step is always the gate's, and a second row for the same step is always the
    call's result. A single ``denied``/``timeout``/``cancelled`` row is therefore a gate refusal
    (nothing was dispatched, so no result row can exist), a single ``budget`` row is the pre-gate
    stop, and a single ``allow``/``approved`` row is a call that was dispatched and never returned.
    """
    grouped: dict[int, list[Row]] = {}
    for row in rows:
        grouped.setdefault(row.step, []).append(row)

    calls: list[Call] = []
    problems: list[str] = []
    for step in sorted(grouped):
        group = grouped[step]
        if len(group) > 2:
            problems.append(
                f"step {step}: {len(group)} rows (lines "
                f"{', '.join(str(row.line) for row in group)}) - a step has a gate row and at "
                "most one result row, so this call cannot be reconstructed"
            )
            continue
        gate = group[0]
        # Only a dispatched call has a result row; the single-row shapes (refusal, budget stop,
        # a call that never returned) are told apart in ``_measure`` by the gate's own word.
        result: str | None = group[1].outcome if len(group) > 1 else None
        calls.append(
            Call(
                step=step,
                tool=gate.tool,
                decision=gate.decision,
                gate_outcome=gate.outcome,
                args=gate.args,
                result=result,
                detail=(group[1].detail if len(group) > 1 else gate.detail),
                lines=tuple(row.line for row in group),
            )
        )
    return calls, problems


@dataclass(frozen=True, slots=True)
class Measured:
    """What the shipped rule says about one call, in printable terms."""

    call: Call
    #: ``True`` charged, ``False`` free, ``None`` not measured at all (nothing ran, or no rule).
    charged: bool | None
    #: The bucket the totals count it in: ``mutating``/``read-only``/``denied``/``error``/
    #: ``refused``/``not-run``/``unmeasured``.
    bucket: str
    #: The one-line explanation printed beside the call.
    why: str


def _measure(call: Call, registry_specs: Mapping[str, ToolSpec]) -> Measured:
    """Charge one call by asking ``planner._spent`` - never by re-deriving the rule here.

    The only thing this function decides is *whether there is an observation to give the
    predicate*. When there is, the predicate alone answers; when there is not, the call is reported
    with its structural reason: a gate refusal spent nothing (GR-023) and is free, while a budget
    stop and a call that never returned are **not** free - they did not happen, and counting them
    as free would understate the task's cost.
    """
    if call.result is None:
        if call.decision == "budget":
            return Measured(
                call, None, "not-run", "not run: the step budget was already spent (budget row)"
            )
        if call.decision in {"denied", "timeout", "cancelled"}:
            return Measured(
                call,
                False,
                "refused",
                f"refused by the gate before dispatch ({call.decision}): nothing ran, so it "
                "spent nothing (no observation exists to give the predicate)",
            )
        return Measured(
            call,
            None,
            "not-run",
            "gate row only, no result row: the call never returned an observation, so nothing "
            "is assumed either way",
        )

    spec = registry_specs.get(call.tool)
    if spec is None:
        return Measured(
            call,
            None,
            "unmeasured",
            f"no spec for {call.tool!r} in the shipped default registry: this call cannot be "
            "measured",
        )

    observation = Observation(
        status=call.result,  # type: ignore[arg-type]  # the audit writes one of the six statuses
        summary=f"{call.tool} {call.result}",
        detail=call.detail,
    )
    spent = planner._spent(spec, call.args, observation)
    clipped = _clipped(call.args)
    note = f" [arg clipped at the audit's {MAX_ARG_CHARS}-char bound]" if clipped else ""

    if spent:
        capabilities = ", ".join(sorted(spec.capabilities & planner.BUDGETED_CAPABILITIES))
        why = f"mutating ({capabilities})"
        if spec.irreversible:
            why += "; irreversible"
        return Measured(call, True, "mutating", why + note)

    # ``_spent`` is ``_charged and status not in _FREE_OUTCOMES``, so a free call is free for
    # exactly one of these two reasons. The outcome is named first, which is how GR-032's own
    # breakdown reads (its two ``error`` rows are counted as errors even when the tool was a read).
    if call.result in planner._FREE_OUTCOMES:
        return Measured(
            call, False, call.result, f"{call.result} (nothing ran, so it spent nothing)" + note
        )
    if not planner._budgeted(spec):
        capabilities = ", ".join(sorted(spec.capabilities))
        return Measured(call, False, "read-only", f"read-only ({capabilities})" + note)
    if spec.name == planner.READ_ONLY_SHELL_TOOL:
        return Measured(
            call,
            False,
            "read-only",
            f"read-only (allowlisted {planner.READ_ONLY_SHELL_TOOL})" + note,
        )
    # Unreachable by construction (see ``_spent``), kept so a future widening of the rule fails
    # loudly here instead of being reported as a free call.
    return Measured(
        call,
        None,
        "unmeasured",
        f"{call.tool!r} returned {call.result!r} and is neither charged nor one of the shipped "
        "free reasons: the harness does not know this case",
    )


def _clipped(args: Mapping[str, Any]) -> bool:
    """Whether any string argument sits exactly on the audit's clip bound.

    The audit stores the redacted form, so a string that is exactly ``MAX_ARG_CHARS`` long may be a
    prefix of a longer one. Only a warning: the charge is still computed from what was stored.
    """

    def walk(value: object) -> bool:
        if isinstance(value, str):
            return len(value) == MAX_ARG_CHARS
        if isinstance(value, Mapping):
            return any(walk(item) for item in value.values())
        if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
            return any(walk(item) for item in value)
        return False

    return walk(dict(args))


# --------------------------------------------------------------------------- the SSE capture


@dataclass(frozen=True, slots=True)
class Event:
    """One parsed frame: its name, its JSON payload and the line it started on."""

    name: str
    data: Mapping[str, Any]
    line: int


def _read_sse(path: Path) -> tuple[list[Event], list[str]]:
    """Every event frame in ``path``, plus one message per frame that could not be read.

    Accepts the capture shapes a person actually saves: ``event:``/``data:`` frames separated by a
    blank line, and JSONL envelopes (``{"event": ..., "data": {...}}``). SSE comments and
    ``id:``/``retry:`` lines are skipped. A frame with an event name and no data, or with data that
    is not JSON, is a *problem* - that is what a truncated capture looks like, and it must not be
    mistaken for "the task had no terminal event".
    """
    problems: list[str] = []
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        problems.append(f"not valid UTF-8 at byte {exc.start} ({exc.reason}); decoded leniently")
        text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        # A capture saved by PowerShell/Notepad on this machine starts with a BOM; it is encoding,
        # not content, and leaving it in would make every `event:` line unrecognisable.
        text = text[1:]

    events: list[Event] = []
    name: str | None = None
    payload: list[str] = []
    start = 0

    def flush() -> None:
        nonlocal name, payload, start
        if name is not None:
            if not payload:
                problems.append(
                    f"line {start}: frame {name!r} has no data line (truncated capture?)"
                )
            else:
                body = "\n".join(payload)
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError as exc:
                    problems.append(
                        f"line {start}: frame {name!r} carries data that is not JSON "
                        f"({exc.msg} at column {exc.colno})"
                    )
                else:
                    if isinstance(parsed, Mapping):
                        events.append(Event(name=name, data=parsed, line=start))
                    else:
                        problems.append(f"line {start}: frame {name!r} data is not a JSON object")
        elif payload:
            problems.append(
                f"line {start}: a data line with no event name (the frame has no name to filter by)"
            )
        name, payload, start = None, [], 0

    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            flush()
            continue
        if line.startswith(":"):
            continue  # an SSE comment; the fixtures use one to say where they came from
        if line.startswith("event:"):
            flush()  # a new frame without a blank line before it: close the previous one
            name = line[len("event:") :].strip()
            start = number
            continue
        if line.startswith("data:"):
            if start == 0:
                start = number  # a frame whose first line is data: name the line a reader opens
            payload.append(line[len("data:") :].lstrip())
            continue
        if line.startswith(("id:", "retry:")):
            continue
        stripped = line.lstrip()
        if stripped.startswith("{"):
            # A JSONL envelope: one whole event per line, as a proxy log or a hand-trimmed capture
            # writes it. It cannot start a frame, so it is read on its own.
            flush()
            try:
                envelope = json.loads(stripped)
            except json.JSONDecodeError as exc:
                problems.append(f"line {number}: not JSON ({exc.msg} at column {exc.colno})")
                continue
            if not isinstance(envelope, Mapping):
                problems.append(f"line {number}: not a JSON object")
                continue
            event_name = envelope.get("event") or envelope.get("name")
            data = envelope.get("data", envelope.get("payload"))
            if isinstance(event_name, str) and isinstance(data, Mapping):
                events.append(Event(name=event_name, data=data, line=number))
            else:
                problems.append(
                    f"line {number}: JSON object without an event name and a data object"
                )
            continue
        problems.append(f"line {number}: unrecognised line ({line[:60]!r})")
    flush()
    return events, problems


@dataclass(frozen=True, slots=True)
class Terminal:
    """What the log says about this task's ending."""

    found: bool
    event: Event | None
    #: The last ``task.*`` event for the task when no terminal event exists, for the honest line.
    last: Event | None
    total: int


def _terminal(events: Sequence[Event], task_id: str) -> Terminal:
    """The last ``task.*`` event for ``task_id``, and whether it ends the task."""
    mine = [
        event
        for event in events
        if event.name in _TASK_EVENTS and event.data.get("taskId") == task_id
    ]
    if not mine:
        return Terminal(found=False, event=None, last=None, total=0)
    last = mine[-1]
    if last.name in _TERMINAL_EVENTS:
        return Terminal(found=True, event=last, last=last, total=len(mine))
    return Terminal(found=False, event=None, last=last, total=len(mine))


# --------------------------------------------------------------------------- the report


@dataclass(frozen=True, slots=True)
class Report:
    task_id: str
    audit_file: Path
    scanned: int
    calls: list[Measured]
    first_ts: str
    last_ts: str
    terminal: Terminal | None
    sse_file: Path | None
    problems: list[str] = field(default_factory=list)


def _plural(count: int, noun: str) -> str:
    """``1 call`` / ``2 calls`` - the report is read by a person, not a ``call(s)``."""
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _totals(calls: Sequence[Measured]) -> dict[str, int]:
    """Counts per bucket, in the order the summary prints them."""
    totals = {"calls": len(calls), "charged": 0, "free": 0, "not run": 0, "unmeasured": 0}
    for measured in calls:
        if measured.charged is True:
            totals["charged"] += 1
        elif measured.charged is False:
            totals["free"] += 1
        elif measured.bucket == "not-run":
            totals["not run"] += 1
        else:
            totals["unmeasured"] += 1
    return totals


def _free_breakdown(calls: Sequence[Measured]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for measured in calls:
        if measured.charged is False:
            counts[measured.bucket] = counts.get(measured.bucket, 0) + 1
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def _render(report: Report) -> str:
    lines: list[str] = []
    calls = report.calls
    totals = _totals(calls)
    limit = planner.MAX_TASK_STEPS

    width = max((len(measured.call.tool) for measured in calls), default=4)
    width = max(width, len("tool"))

    lines.append(f"task   {report.task_id}")
    span = f"{report.first_ts} .. {report.last_ts}" if report.first_ts else "no timestamps"
    lines.append(
        f"audit  {report.audit_file}  ({report.scanned} rows scanned, "
        f"{len(calls)} calls for this task, {span})"
    )
    lines.append("")
    lines.append(f"{'step':>4}  {'tool':<{width}}  {'outcome':<11}  {'charged':<7}  why")
    for measured in calls:
        call = measured.call
        outcome = call.result if call.result is not None else call.gate_outcome
        if measured.charged is True:
            charged = "yes"
        elif measured.charged is False:
            charged = "no"
        else:
            charged = "n/a"
        lines.append(
            f"{call.step:>4}  {call.tool:<{width}}  {outcome:<11}  {charged:<7}  {measured.why}"
        )

    lines.append("")
    lines.append(f"calls     {totals['calls']}")
    lines.append(f"charged   {totals['charged']}")
    free = _free_breakdown(calls)
    detail = ", ".join(f"{name} {count}" for name, count in free) or "none"
    lines.append(f"free      {totals['free']}   ({detail})")
    if totals["not run"]:
        lines.append(f"not run   {totals['not run']}   (no observation: nothing charged or freed)")
    if totals["unmeasured"]:
        lines.append(f"UNMEASURED {totals['unmeasured']}   (the shipped rule could not be applied)")

    lines.append("")
    lines.extend(_terminal_lines(report))
    lines.append("")
    lines.extend(_verdict_lines(calls, totals, limit))

    if report.problems:
        lines.append("")
        lines.append("PROBLEMS")
        lines.extend(f"  - {problem}" for problem in report.problems)
    return "\n".join(lines)


def _terminal_lines(report: Report) -> list[str]:
    if report.terminal is None:
        return [
            "terminal  not read - no --sse log was given (the audit trail holds no task.* event)"
        ]
    terminal = report.terminal
    where = str(report.sse_file)
    if terminal.found and terminal.event is not None:
        payload = json.dumps(terminal.event.data, ensure_ascii=False, sort_keys=True)
        return [f"terminal  {terminal.event.name} {payload}  ({where}:{terminal.event.line})"]
    if terminal.last is not None:
        return [
            f"terminal  none - the log's last event for this task is {terminal.last.name} "
            f"({where}:{terminal.last.line}); the task never reported an end "
            f"({_plural(terminal.total, 'task.* event')} for it)"
        ]
    return [f"terminal  none - {where} holds no task.* event for this task"]


def _verdict_lines(calls: Sequence[Measured], totals: Mapping[str, int], limit: int) -> list[str]:
    charged_calls = [measured for measured in calls if measured.charged is True]
    if totals["charged"] > limit:
        over = totals["charged"] - limit
        first_over = charged_calls[limit]
        verdict = (
            f"verdict   over by {over} at MAX_TASK_STEPS = {limit} "
            f"({totals['charged']} charged); the {limit + 1}th charge is step "
            f"{first_over.call.step} ({first_over.call.tool})"
        )
    else:
        headroom = limit - totals["charged"]
        verdict = (
            f"verdict   fits at MAX_TASK_STEPS = {limit} ({totals['charged']} charged, "
            f"{_plural(headroom, 'action')} of headroom)"
        )
        if charged_calls:
            last = charged_calls[-1]
            verdict += f"; the last charge is step {last.call.step} ({last.call.tool})"

    caveats: list[str] = []
    if totals["not run"]:
        caveats.append(
            f"{_plural(totals['not run'], 'call')} did not run (no observation), so the charge "
            "count is a lower bound"
        )
    if totals["unmeasured"]:
        caveats.append(f"{_plural(totals['unmeasured'], 'call')} could not be measured")
    if caveats:
        verdict += " - but " + "; ".join(caveats)
    return [verdict]


# --------------------------------------------------------------------------- entry point


def _fail(code: int, message: str) -> int:
    print(f"measure-task: {message}", file=sys.stderr)
    return code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="measure-task.py",
        description=(
            "Print one control task's budget arithmetic, charged with the shipped "
            "allice_core.control.planner._spent."
        ),
    )
    parser.add_argument("task_id", metavar="taskId", help="the taskId whose rows to measure")
    parser.add_argument(
        "--audit",
        type=Path,
        default=None,
        metavar="PATH",
        help="audit.jsonl to read (default: <data home>/audit.jsonl)",
    )
    parser.add_argument(
        "--sse",
        type=Path,
        default=None,
        metavar="PATH",
        help="a saved GET /events capture, for the terminal event",
    )
    args = parser.parse_args(argv)

    task_id = args.task_id.strip()
    if not task_id:
        return _fail(EXIT_BAD_COMMAND_LINE, "the task id is empty")

    audit_file: Path = args.audit or audit_path()
    if not audit_file.is_file():
        return _fail(EXIT_UNKNOWN_TASK, f"no audit file at {audit_file}")

    rows, problems = _read_audit(audit_file)
    mine = [row for row in rows if row.task_id == task_id]
    if not mine:
        known = len({row.task_id for row in rows})
        return _fail(
            EXIT_UNKNOWN_TASK,
            f"no audit rows for taskId {task_id!r} in {audit_file} "
            f"({len(rows)} rows scanned, {known} task(s); {len(problems)} unreadable line(s))",
        )

    calls, call_problems = _calls(mine)
    problems.extend(call_problems)
    if not calls:
        return _fail(
            EXIT_INCOMPLETE,
            f"{len(mine)} row(s) for {task_id!r} could not be grouped into a single call",
        )

    registry_specs = {spec.name: spec for spec in planner.default_registry().specs()}
    measured = [_measure(call, registry_specs) for call in calls]

    terminal: Terminal | None = None
    sse_file: Path | None = None
    if args.sse is not None:
        sse_file = args.sse
        if not sse_file.is_file():
            return _fail(EXIT_BAD_LOG, f"no SSE log at {sse_file}")
        events, log_problems = _read_sse(sse_file)
        if log_problems:
            print(f"measure-task: {sse_file} could not be read in full:", file=sys.stderr)
            for problem in log_problems:
                print(f"  - {problem}", file=sys.stderr)
            print(
                "measure-task: the terminal event cannot be established from a corrupt capture; "
                "fix or re-save the log, or drop --sse",
                file=sys.stderr,
            )
            return EXIT_BAD_LOG
        if not events:
            return _fail(
                EXIT_BAD_LOG,
                f"{sse_file} holds no event frames (an empty file or not an SSE capture)",
            )
        terminal = _terminal(events, task_id)

    report = Report(
        task_id=task_id,
        audit_file=audit_file,
        scanned=len(rows),
        calls=measured,
        first_ts=min(row.ts for row in mine),
        last_ts=max(row.ts for row in mine),
        terminal=terminal,
        sse_file=sse_file,
        problems=problems,
    )
    print(_render(report))

    if problems or any(item.bucket == "unmeasured" for item in measured):
        return EXIT_INCOMPLETE
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
