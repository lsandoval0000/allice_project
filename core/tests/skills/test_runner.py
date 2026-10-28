"""Node 2.2 — the runner: the ladder decides, the gate gates, the audit remembers, the panel sees.

Every acceptance line of the node is measured here against the runner's own seams, and **nothing
real is allowed to run**: the sandbox is a fake that answers the injected dispatcher (no process, no
capability tool), the confirmation window is never opened (the gate records instead of asking), and
the audit trail is a real file in the test's own data home, read back line by line.

The five properties worth naming:

* **The ladder is the run-level decision.** ``draft`` asks once, ``reviewed`` asks while the person
  has not opted in, ``trusted`` proceeds, ``quarantined`` refuses — with a detail that names the way
  back, because a refusal with no route out is a dead end.
* **The order is ``gate → dispatch → audit → event``** per call, exactly as the planner does it. A
  denied call never reaches ``dispatch`` and writes **no outcome row** — the gate's own decision row
  is the record of a call that never happened.
* **Provenance is additive (D3).** A skill's outcome row carries ``via``/``skill``; the gate's
  decision row stays untagged and correlates through the shared ``taskId``; an ordinary record's
  wire form still has exactly the ten keys (asserted in ``tests/control/test_audit.py``).
* **Bounded, honestly.** The call ceiling stops a script loop inside the wall clock, and a second
  run of the same skill is refused at the door — a person double-clicking Run Now is normal.
* **A swallowed refusal is not a clean run.** The child's refusal counter reaches both an audit row
  and the optional ``task.done.refusals`` key, so "ran clean" and "tried to escape and was refused"
  are distinguishable without any new event.
* **What is recorded and what is returned are two different jobs.** The audit row masks the ``text``
  argument (typed input can be a password); the reply carries ``data["text"]`` as the file or
  control content the tool read. The reply is bounded as a *frame*, never credential-masked as an
  argument.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest

from allice_core.config import Settings
from allice_core.control.audit import PROVENANCE_VIA_SKILL, AuditLog, AuditRecord
from allice_core.control.capabilities import Capability
from allice_core.control.gate import AutoDeny, Gate
from allice_core.control.registry import Observation, ObservationStatus, Registry, ToolSpec
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TASK_DONE, TASK_ERROR, TASK_STARTED, TASK_STEP
from allice_core.memory.db import MemoryStore
from allice_core.skills.library import SkillLibrary
from allice_core.skills.loader import SKILL_FILE_NAME, Skill
from allice_core.skills.runner import (
    MAX_DATA_CHARS,
    MAX_DATA_TOTAL_CHARS,
    MAX_SKILL_CALLS,
    RUN_TOOL_NAME,
    SkillRunner,
)
from allice_core.skills.sandbox import CapReply, Dispatcher, SandboxResult, SandboxStatus
from allice_core.skills.trust import TrustRecord, TrustStore

#: The id shape the panel keys on and a reader greps for.
TASK_ID = re.compile(r"^skill-(?P<name>[a-z0-9-]+)-(?P<hex>[0-9a-f]{8})$")

#: The ten keys every ordinary audit row carries (SP-7 D3 keeps that number exactly).
BASE_AUDIT_KEYS = {
    "ts",
    "taskId",
    "step",
    "tool",
    "capabilities",
    "decision",
    "args",
    "outcome",
    "detail",
    "durationMs",
}

#: The flag that turns a reviewed run silent.
PERMISSIVE = Settings(skills={"allowTrustedSilent": True})


# --------------------------------------------------------------------- the harness's seams


class RecordingBus(EventBus):
    """The real bus, plus the order every publish happened in (and the payloads, for shapes)."""

    def __init__(self, marks: list[str]) -> None:
        super().__init__()
        self.published: list[tuple[str, Mapping[str, object]]] = []
        self._marks = marks

    async def publish(self, name: str, payload: Mapping[str, object]) -> None:
        self.published.append((name, dict(payload)))
        self._marks.append(f"event:{name}")
        await super().publish(name, payload)

    def names(self) -> list[str]:
        """Every published name, in order."""
        return [name for name, _ in self.published]

    def payloads(self, name: str) -> list[Mapping[str, object]]:
        """Every payload published under ``name``, in order."""
        return [payload for published, payload in self.published if published == name]


class RecordingGate(Gate):
    """The gate's signature, none of its waiting: records the question and answers immediately.

    Subclassing :class:`Gate` (rather than duck-typing) keeps the production type on the runner's
    argument and makes an accidental signature drift a mypy error. The inherited machinery is never
    used: both public entry points are replaced, so no pending request and no confirm window exists.
    """

    def __init__(
        self,
        *,
        marks: list[str] | None = None,
        decisions: Mapping[str, bool] | None = None,
        approve_run: bool = True,
    ) -> None:
        super().__init__(lambda: Settings())
        self.calls: list[dict[str, object]] = []
        self.requests: list[dict[str, object]] = []
        self._marks = marks if marks is not None else []
        self._decisions = dict(decisions or {})
        self._approve_run = approve_run

    async def allow(
        self,
        spec: ToolSpec,
        *,
        task_id: str,
        summary: str | None = None,
        args: Mapping[str, object] | None = None,
        step: int = 0,
    ) -> bool:
        self.calls.append(
            {
                "tool": spec.name,
                "task_id": task_id,
                "summary": summary,
                "args": dict(args or {}),
                "step": step,
                "capabilities": tuple(sorted(spec.capabilities)),
            }
        )
        self._marks.append(f"gate:{spec.name}")
        return self._decisions.get(spec.name, True)

    async def request(
        self,
        spec: ToolSpec,
        *,
        task_id: str,
        summary: str | None = None,
        args: Mapping[str, object] | None = None,
        step: int = 0,
    ) -> bool:
        self.requests.append(
            {
                "tool": spec.name,
                "task_id": task_id,
                "summary": summary,
                "args": dict(args or {}),
                "step": step,
                "capabilities": tuple(sorted(spec.capabilities)),
            }
        )
        self._marks.append(f"gate:{spec.name}")
        return self._approve_run


class RecordingAudit(AuditLog):
    """The real JSONL trail, plus one mark per append so the call order is assertable."""

    def __init__(self, path: Path, marks: list[str]) -> None:
        super().__init__(path)
        self._marks = marks

    def append(self, record: AuditRecord | Mapping[str, object]) -> bool:
        self._marks.append(f"audit:{record.tool if isinstance(record, AuditRecord) else '*'}")
        return super().append(record)


class FakeSandbox:
    """The sandbox seam without a process: replays a script through the injected dispatcher.

    It deliberately catches nothing: the runner's call ceiling raises a ``BaseException`` through
    :class:`~allice_core.skills.sandbox.Dispatcher` precisely so a script cannot swallow it, and
    this fake has to let it through the way the real sandbox does.
    """

    def __init__(
        self,
        script: Sequence[tuple[str, Mapping[str, object]]] = (),
        *,
        status: SandboxStatus = "ok",
        reason: str = "",
        refusals: int = 0,
        quarantine: bool = False,
        block: asyncio.Event | None = None,
    ) -> None:
        self.script = tuple(script)
        self.status = status
        self.reason = reason
        self.refusals = refusals
        self.quarantine = quarantine
        self.block = block
        self.skill: Skill | None = None
        self.allowed_tools: tuple[str, ...] = ()
        self.allowed_paths: tuple[Path, ...] = ()
        self.timeout_s: float | None = None
        self.workspace: Path | None = None
        self.replies: list[CapReply] = []
        self.started = False

    async def run(
        self,
        skill: Skill,
        *,
        allowed_tools: Collection[str],
        dispatch: Dispatcher,
        timeout_s: float | None = None,
        workspace: Path | None = None,
        allowed_paths: Collection[Path] = (),
    ) -> SandboxResult:
        self.skill = skill
        self.allowed_tools = tuple(allowed_tools)
        self.allowed_paths = tuple(allowed_paths)
        self.timeout_s = timeout_s
        self.workspace = workspace
        self.started = True
        if self.block is not None:
            await self.block.wait()
        for tool, args in self.script:
            self.replies.append(await dispatch(tool, args))
        return SandboxResult(
            status=self.status,
            reason=self.reason,
            exit_code=0,
            pid=4242,
            executable="C:\\Python\\python.exe",
            interpreter_pid=4242,
            timed_out=self.status == "timeout",
            quarantine_recommended=self.quarantine,
            tree_kill=True,
            duration_ms=1.0,
            calls=(),
            stderr_tail="",
            refusals=self.refusals,
        )


@dataclass
class Harness:
    """One wired runner plus the objects a test reads back."""

    runner: SkillRunner
    trust: TrustStore
    library: SkillLibrary
    bus: RecordingBus
    gate: Gate
    sandbox: FakeSandbox
    root: Path
    audit_path: Path
    marks: list[str]

    async def run(self, name: str) -> None:
        """Start ``name`` and wait for its run to finish."""
        handle = await self.runner.start(name)
        assert handle.available, handle.detail
        await self.runner.wait()

    def rows(self) -> list[dict[str, object]]:
        """The audit trail as parsed rows (empty when nothing was written)."""
        if not self.audit_path.exists():
            return []
        return [
            cast(dict[str, object], json.loads(line))
            for line in self.audit_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def task_id(self) -> str:
        """The one ``taskId`` the run announced (the event tests assert it is the only one)."""
        started = self.bus.payloads(TASK_STARTED)
        assert len(started) == 1, self.bus.names()
        return cast(str, started[0]["taskId"])


def _tool(
    name: str,
    capability: Capability,
    *,
    status: ObservationStatus = "ok",
    detail: str = "",
    data: Mapping[str, object] | None = None,
    irreversible: bool = False,
    destructive: bool = False,
    marks: list[str] | None = None,
) -> ToolSpec:
    """A fake tool: records that dispatch happened, never touches the machine."""

    def call(**kwargs: object) -> Observation:
        if marks is not None:
            marks.append(f"dispatch:{name}")
        if status == "ok":
            return Observation(
                status="ok", summary=f"{name} finished", data=dict(data or {"seen": kwargs})
            )
        return Observation(status=status, summary=f"{name} did not finish", detail=detail)

    return ToolSpec(
        name=name,
        description=f"Fake tool {name}.",
        capabilities=frozenset({capability}),
        callable=call,
        irreversible=irreversible,
        destructive=destructive,
    )


def _write_skill(
    root: Path,
    name: str,
    *,
    trust: str = "draft",
    capabilities: str = "",
    allowed_paths: Path | None = None,
    entry: bool = True,
) -> Path:
    """Write one skill folder the loader accepts, with an entry script that never really runs."""
    folder = root / name
    (folder / "scripts").mkdir(parents=True, exist_ok=True)
    lines = [f"name: {name}", f"description: {name} saves a note.", f"trust: {trust}"]
    if capabilities:
        lines.append(f"capabilities: [{capabilities}]")
    if allowed_paths is not None:
        # Forward slashes: a YAML double-quoted Windows path would read ``\n`` as an escape.
        lines.append(f'allowed_paths: ["{allowed_paths.as_posix()}"]')
    if entry:
        lines.append("entry: scripts/main.py")
        (folder / "scripts" / "main.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    (folder / SKILL_FILE_NAME).write_text(
        "---\n" + "\n".join(lines) + "\n---\nSave the note.\n",
        encoding="utf-8",
    )
    return folder


def _harness(
    tmp_path: Path,
    store: MemoryStore,
    *,
    tools: Sequence[ToolSpec] = (),
    script: Sequence[tuple[str, Mapping[str, object]]] = (),
    settings: Settings | None = None,
    gate: Gate | None = None,
    sandbox: FakeSandbox | None = None,
    trust: TrustStore | None = None,
    marks: list[str] | None = None,
    name: str = "note-writer",
    skill_trust: str = "trusted",
    capabilities: str = "uia.read",
    allowed_paths: Path | None = None,
) -> Harness:
    """Build one runner over a real trust table, a real audit file and faked gate/sandbox seams."""
    document = settings if settings is not None else Settings()
    order = marks if marks is not None else []
    root = tmp_path / "skills"
    root.mkdir(parents=True, exist_ok=True)
    _write_skill(
        root,
        name,
        trust=skill_trust,
        capabilities=capabilities,
        allowed_paths=allowed_paths,
    )
    ladder = trust if trust is not None else TrustStore(store)
    registry = Registry()
    for spec in tools:
        registry.register(spec)
    used_gate: Gate = gate if gate is not None else RecordingGate(marks=order)
    used_sandbox = sandbox if sandbox is not None else FakeSandbox(script)
    library = SkillLibrary(root, ladder)
    audit_path = tmp_path / "audit.jsonl"
    bus = RecordingBus(order)
    runner = SkillRunner(
        library,
        ladder,
        used_gate,
        registry,
        RecordingAudit(audit_path, order),
        bus,
        lambda: document,
        sandbox=used_sandbox,
    )
    return Harness(
        runner=runner,
        trust=ladder,
        library=library,
        bus=bus,
        gate=used_gate,
        sandbox=used_sandbox,
        root=root,
        audit_path=audit_path,
        marks=order,
    )


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[MemoryStore]:
    """The trust table in this test's own data home (``ALLICE_DATA_DIR`` is isolated autouse)."""
    opened = MemoryStore.open(tmp_path / "allice.db")
    try:
        yield opened
    finally:
        opened.close()


# --------------------------------------------------------------------- (a) the silent matrix


@pytest.mark.parametrize(
    ("level", "document", "asked"),
    [
        ("draft", None, 1),
        ("reviewed", None, 1),
        ("reviewed", PERMISSIVE, 0),
        ("trusted", None, 0),
    ],
)
async def test_the_run_level_matrix_asks_exactly_when_the_ladder_says_so(
    store: MemoryStore,
    tmp_path: Path,
    level: str,
    document: Settings | None,
    asked: int,
) -> None:
    """One confirmation for a draft, one for a reviewed skill while the flag is off, none after.

    The flag is what separates the two ``reviewed`` rows: same level, same skill, a different
    document, and the run-level decision follows it — which is the whole point of the matrix.
    """
    gate = RecordingGate()
    harness = _harness(
        tmp_path,
        store,
        settings=document,
        gate=gate,
        skill_trust=level,
        script=[("uia.read", {"window": "Notes"})],
        tools=[_tool("uia.read", "uia.read")],
    )

    await harness.run("note-writer")

    assert len(gate.requests) == asked
    assert [step["tool"] for step in harness.bus.payloads(TASK_STEP)] == ["uia.read"]
    assert harness.sandbox.started is True
    assert harness.bus.names()[-1] == TASK_DONE


async def test_the_run_level_confirmation_names_the_skill_its_capabilities_and_its_folders(
    store: MemoryStore,
    tmp_path: Path,
) -> None:
    """What the person is asked to approve: the three facts a trust decision needs."""
    notes = tmp_path / "notes"
    notes.mkdir()
    gate = RecordingGate()
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        skill_trust="draft",
        capabilities="uia.read, fs.write",
        allowed_paths=notes,
        tools=[_tool("uia.read", "uia.read")],
    )

    await harness.run("note-writer")

    assert len(gate.requests) == 1
    request = gate.requests[0]
    assert request["tool"] == RUN_TOOL_NAME
    assert request["step"] == 0
    assert set(cast(tuple[str, ...], request["capabilities"])) == {"uia.read", "fs.write"}
    summary = cast(str, request["summary"])
    assert "note-writer" in summary
    assert "uia.read" in summary and "fs.write" in summary
    assert str(notes) in summary


async def test_a_draft_run_is_still_asked_once_when_the_flag_is_on(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The opt-in is about ``reviewed`` only: a draft asks every time (it is the safe end)."""
    gate = RecordingGate()
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        settings=PERMISSIVE,
        skill_trust="draft",
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    assert len(gate.requests) == 1


async def test_a_quarantined_skill_refuses_before_anything_starts(
    store: MemoryStore, tmp_path: Path
) -> None:
    """``refuse`` ends the run with a detail that names the way back (GR-028)."""
    gate = RecordingGate()
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        skill_trust="quarantined",
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    assert harness.sandbox.started is False
    assert gate.calls == []
    assert gate.requests == []
    error = harness.bus.payloads(TASK_ERROR)
    assert len(error) == 1
    detail = cast(str, error[0]["detail"])
    assert "quarantined" in detail
    assert "re-arm" in detail  # the route out, not a dead end
    assert harness.bus.payloads(TASK_DONE) == []
    # A refused run is still counted once, and as a failure.
    record = harness.trust.get("note-writer")
    assert record is not None
    assert (record.success_count, record.fail_count) == (0, 1)


async def test_a_refused_run_level_confirmation_starts_nothing(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The person's "no" on the run itself is the end of the run, not a first step."""
    gate = RecordingGate(approve_run=False)
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        skill_trust="draft",
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    assert len(gate.requests) == 1
    assert gate.calls == []
    assert harness.sandbox.started is False
    detail = cast(str, harness.bus.payloads(TASK_ERROR)[0]["detail"])
    assert "not approved" in detail


# --------------------------------------------------------------------- (b) gate before dispatch


async def test_every_call_goes_gate_then_dispatch_then_audit_then_event(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The planner's order, reproduced once per call — the reason this module exists."""
    marks: list[str] = []
    harness = _harness(
        tmp_path,
        store,
        marks=marks,
        tools=[_tool("uia.read", "uia.read", marks=marks)],
        script=[("uia.read", {"window": "Notes"}), ("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    assert harness.marks == [
        "event:task.started",
        "gate:uia.read",
        "dispatch:uia.read",
        "audit:uia.read",
        "event:task.step",
        "gate:uia.read",
        "dispatch:uia.read",
        "audit:uia.read",
        "event:task.step",
        "event:task.done",
    ]
    gate = cast(RecordingGate, harness.gate)
    assert [call["step"] for call in gate.calls] == [1, 2]
    assert gate.calls[0]["task_id"] == harness.task_id()


async def test_a_denied_call_reaches_the_script_and_writes_no_outcome_row(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The real gate, answering no through its own resolver: one decision row, no outcome row.

    An irreversible tool always confirms (SP-6 R-011), so a ``trusted`` run still asks per call —
    and :class:`AutoDeny` answers without a window. What the script receives is the denied reply;
    what the trail keeps is the gate's decision row, untagged, correlated by ``taskId``.
    """
    document = Settings(permissions={"computerControl": True})
    audit_path = tmp_path / "audit.jsonl"
    gate = Gate(
        lambda: document,
        audit=AuditLog(audit_path),
        resolver=AutoDeny(),
        timeout=1.0,
    )
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        settings=document,
        capabilities="uia.act",
        tools=[_tool("uia.click", "uia.act", irreversible=True)],
        script=[("uia.click", {"window": "Notes", "control": "Save"})],
    )

    await harness.run("note-writer")

    reply = harness.sandbox.replies[0]
    assert reply.denied is True
    assert "did not approve" in reply.reason
    # `dispatch` never happened: nothing was clicked, and the tool's own mark is absent.
    assert "dispatch:uia.click" not in harness.marks
    rows = harness.rows()
    assert len(rows) == 1  # the gate's decision row only
    row = rows[0]
    assert row["tool"] == "uia.click"
    assert row["decision"] == "denied"
    assert "via" not in row and "skill" not in row
    assert row["taskId"] == harness.task_id()
    assert set(row) == BASE_AUDIT_KEYS
    # The panel saw the refusal; the run itself continued (the script did not stop) and said so.
    step = harness.bus.payloads(TASK_STEP)[0]
    assert step["status"] == "denied"
    done = harness.bus.payloads(TASK_DONE)[0]
    assert done["ok"] is True
    assert done["refusals"] == 1


async def test_the_master_switch_denies_every_call_before_dispatch(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The master switch off is a standing no: the gate refuses, the tool never runs."""
    document = Settings(permissions={"computerControl": False})
    gate = Gate(lambda: document, audit=AuditLog(tmp_path / "audit.jsonl"), timeout=1.0)
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        settings=document,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    assert harness.sandbox.replies[0].denied is True
    assert "switched off" in harness.sandbox.replies[0].reason
    assert "dispatch:uia.read" not in harness.marks
    row = harness.rows()[0]
    assert row["decision"] == "denied"
    assert "switched off" in cast(str, row["detail"])
    assert "via" not in row


# --------------------------------------------------------------------- (c) audit provenance (D3)


async def test_the_outcome_row_carries_via_and_skill_and_shares_the_run_id(
    store: MemoryStore, tmp_path: Path
) -> None:
    """D3: a skill row is findable without the task id; the gate's row stays untagged."""
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    rows = harness.rows()
    assert len(rows) == 1
    row = rows[0]
    assert row["via"] == PROVENANCE_VIA_SKILL
    assert row["skill"] == "note-writer"
    assert row["taskId"] == harness.task_id()
    assert row["step"] == 1
    assert row["decision"] == "allow"
    assert row["outcome"] == "ok"
    assert isinstance(row["durationMs"], float)
    assert set(row) == BASE_AUDIT_KEYS | {"via", "skill"}


async def test_a_real_gate_writes_the_untagged_decision_row_beside_the_tagged_outcome(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The pair the plan's GOTCHA names: gate row first, outcome row second, joined by ``taskId``.

    The gate cannot know which skill a call belongs to, so it stays untagged and the correlation is
    the id — which is why the outcome row's ``via``/``skill`` is the only provenance in the file.
    """
    document = Settings(permissions={"computerControl": True})
    gate = Gate(lambda: document, audit=AuditLog(tmp_path / "audit.jsonl"), timeout=1.0)
    harness = _harness(
        tmp_path,
        store,
        gate=gate,
        settings=document,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    decision_row, outcome_row = harness.rows()
    task_id = harness.task_id()
    assert decision_row["taskId"] == task_id == outcome_row["taskId"]
    assert decision_row["tool"] == outcome_row["tool"] == "uia.read"
    assert decision_row["step"] == outcome_row["step"] == 1
    assert decision_row["decision"] == "allow"
    assert decision_row["outcome"] == "allowed"  # the gate's row says what it decided
    assert "via" not in decision_row and "skill" not in decision_row
    assert set(decision_row) == BASE_AUDIT_KEYS
    assert outcome_row["decision"] == "allow"
    assert outcome_row["outcome"] == "ok"  # the runner's row says what happened
    assert (outcome_row["via"], outcome_row["skill"]) == (PROVENANCE_VIA_SKILL, "note-writer")
    assert set(outcome_row) == BASE_AUDIT_KEYS | {"via", "skill"}


# --------------------------------------------------------------------- (d) the four task.* shapes


async def test_the_run_publishes_the_four_documented_payload_shapes(
    store: MemoryStore, tmp_path: Path
) -> None:
    """``task.started``/``step``/``done`` under one ``skill-<name>-<hex8>`` id, and one terminal."""
    notes = tmp_path / "notes"
    notes.mkdir()
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read"), _tool("fs.write", "fs.write")],
        capabilities="uia.read, fs.write",
        allowed_paths=notes,
        script=[
            ("uia.read", {"window": "Notes"}),
            ("fs.write", {"path": (notes / "a.txt").as_posix(), "text": "hi"}),
        ],
    )

    await harness.run("note-writer")

    names = harness.bus.names()
    assert names[0] == TASK_STARTED
    assert names.count(TASK_DONE) + names.count(TASK_ERROR) == 1
    assert names[-1] == TASK_DONE

    started = harness.bus.payloads(TASK_STARTED)[0]
    assert set(started) == {"taskId", "text"}
    assert "note-writer" in cast(str, started["text"])
    task_id = cast(str, started["taskId"])
    match = TASK_ID.match(task_id)
    assert match is not None
    assert match.group("name") == "note-writer"

    steps = harness.bus.payloads(TASK_STEP)
    assert [step["index"] for step in steps] == [1, 2]
    assert [step["tool"] for step in steps] == ["uia.read", "fs.write"]
    assert all(step["taskId"] == task_id for step in steps)
    assert steps[0]["status"] == "ok"
    assert "Notes" in cast(str, steps[0]["target"])

    done = harness.bus.payloads(TASK_DONE)[0]
    assert set(done) == {"taskId", "ok", "steps"}
    assert done == {"taskId": task_id, "ok": True, "steps": 2}


# --------------------------------------------------------------------- (e) quarantine


class _OrderingTrust(TrustStore):
    """A real ladder that marks when a quarantine is written, so the event order is checkable."""

    def __init__(self, store: MemoryStore, marks: list[str]) -> None:
        super().__init__(store)
        self._marks = marks

    def quarantine(self, name: str, *, path: Path | None = None) -> TrustRecord:
        self._marks.append(f"quarantine:{name}")
        return super().quarantine(name, path=path)


async def test_a_protocol_violation_quarantines_the_skill_before_the_terminal_event(
    store: MemoryStore, tmp_path: Path
) -> None:
    """A violation is not a failed run: it drops the skill to the terminal level, then says so."""
    marks: list[str] = []
    ladder = _OrderingTrust(store, marks)
    sandbox = FakeSandbox(
        [("uia.read", {"window": "Notes"})],
        status="violation",
        reason="the skill asked for 'shell.run', which is not in the tools it declared",
        quarantine=True,
    )
    harness = _harness(
        tmp_path,
        store,
        trust=ladder,
        marks=marks,
        sandbox=sandbox,
        tools=[_tool("uia.read", "uia.read")],
    )

    await harness.run("note-writer")

    record = harness.trust.get("note-writer")
    assert record is not None
    assert record.trust == "quarantined"
    detail = cast(str, harness.bus.payloads(TASK_ERROR)[0]["detail"])
    assert "quarantined" in detail
    assert "re-arm" in detail
    assert harness.bus.payloads(TASK_DONE) == []
    # Before the terminal event: a person must never see "done" while the skill is still runnable.
    assert marks.index("quarantine:note-writer") < harness.marks.index("event:task.error")
    assert (record.success_count, record.fail_count) == (0, 1)


# --------------------------------------------------------------------- (f) counters


async def test_each_run_is_counted_once_in_procedural_skills(
    store: MemoryStore, tmp_path: Path
) -> None:
    """Two calls in one run are still one run: the counter is per run, not per call."""
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"}), ("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")
    first = harness.trust.get("note-writer")
    assert first is not None
    assert (first.success_count, first.fail_count) == (1, 0)
    assert first.last_run_at is not None

    await harness.run("note-writer")
    second = harness.trust.get("note-writer")
    assert second is not None
    assert (second.success_count, second.fail_count) == (2, 0)

    harness.sandbox.status = "failed"
    harness.sandbox.reason = "the script raised SystemExit"
    await harness.run("note-writer")
    third = harness.trust.get("note-writer")
    assert third is not None
    assert (third.success_count, third.fail_count) == (2, 1)


# --------------------------------------------------------------------- (g) bounds


async def test_the_call_ceiling_stops_a_script_loop_and_names_itself(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The wall clock bounds time, not actions: a tight loop would otherwise click all minute."""
    script: list[tuple[str, Mapping[str, object]]] = [
        ("uia.read", {"window": "Notes"})
    ] * (MAX_SKILL_CALLS + 3)
    harness = _harness(tmp_path, store, tools=[_tool("uia.read", "uia.read")], script=script)

    await harness.run("note-writer")

    assert len(harness.sandbox.replies) == MAX_SKILL_CALLS
    detail = cast(str, harness.bus.payloads(TASK_ERROR)[0]["detail"])
    assert str(MAX_SKILL_CALLS) in detail
    # Both the value and the identifier: a reader must be able to grep for the constant.
    assert "MAX_SKILL_CALLS" in detail
    assert "capability calls" in detail
    assert harness.bus.payloads(TASK_DONE) == []


async def test_a_second_run_of_the_same_skill_is_refused_while_one_is_in_flight(
    store: MemoryStore, tmp_path: Path
) -> None:
    """A double-click is normal: the second request is told why, without a second run."""
    block = asyncio.Event()
    sandbox = FakeSandbox([("uia.read", {"window": "Notes"})], block=block)
    harness = _harness(tmp_path, store, sandbox=sandbox, tools=[_tool("uia.read", "uia.read")])

    first = await harness.runner.start("note-writer")
    assert first.available is True
    assert first.task_id is not None

    second = await harness.runner.start("note-writer")

    assert second.available is False
    assert second.task_id is None
    assert second.detail is not None
    assert "already running" in second.detail
    assert first.task_id in second.detail

    block.set()
    await harness.runner.wait()
    assert harness.bus.payloads(TASK_DONE)[0]["taskId"] == first.task_id
    assert harness.runner.running == ()


async def test_a_run_refuses_to_start_after_shutdown(store: MemoryStore, tmp_path: Path) -> None:
    """The route reports it as data; nothing pretends a run is in flight."""
    harness = _harness(tmp_path, store, tools=[_tool("uia.read", "uia.read")])

    await harness.runner.aclose()
    handle = await harness.runner.start("note-writer")

    assert handle.available is False
    assert "shutting down" in (handle.detail or "")
    assert harness.runner.available is False


# --------------------------------------------------------------------- (h) swallowed refusals


async def test_a_script_that_carried_on_after_a_refusal_is_not_a_clean_run(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The child's refusal count reaches the audit trail *and* the terminal payload.

    A caught ``SandboxViolation`` leaves no call to gate, no outcome row and a run that ends ``ok``;
    without this counter, that run is indistinguishable from one that never tried.
    """
    sandbox = FakeSandbox([("uia.read", {"window": "Notes"})], refusals=2)
    harness = _harness(tmp_path, store, sandbox=sandbox, tools=[_tool("uia.read", "uia.read")])

    await harness.run("note-writer")

    done = harness.bus.payloads(TASK_DONE)[0]
    assert done["ok"] is True
    assert done["refusals"] == 2
    rows = harness.rows()
    aggregate = [row for row in rows if row["tool"] == RUN_TOOL_NAME]
    assert len(aggregate) == 1
    row = aggregate[0]
    assert row["via"] == PROVENANCE_VIA_SKILL
    assert row["skill"] == "note-writer"
    assert row["decision"] == "denied"
    assert "carried on after 2 attempt(s)" in cast(str, row["detail"])


async def test_a_clean_run_carries_no_refusal_key_at_all(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The counter is additive: an untroubled run's payload is the three original keys."""
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    done = harness.bus.payloads(TASK_DONE)[0]
    assert "refusals" not in done
    assert [row["tool"] for row in harness.rows()] == ["uia.read"]


# --------------------------------------------------------------------- (i) the registry binding


async def test_a_skill_never_sees_a_tool_it_did_not_declare(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The copy keeps only covered capabilities, and the sandbox receives exactly those names.

    The sandbox refuses an undeclared name as a protocol violation anyway; the binding makes the
    allowlist and the registry agree, so "undeclared but registered" is unreachable twice over.
    """
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read"), _tool("uia.click", "uia.act")],
        capabilities="uia.read",
        script=[],
    )

    await harness.run("note-writer")

    assert harness.sandbox.allowed_tools == ("uia.read",)


async def test_fs_tools_are_bound_to_the_skills_own_folders(
    store: MemoryStore, tmp_path: Path
) -> None:
    """``fs.*`` needs a root, so it is bound per run — and only the declared literal survives."""
    notes = tmp_path / "notes"
    notes.mkdir()
    harness = _harness(
        tmp_path,
        store,
        capabilities="fs.write",
        allowed_paths=notes,
        script=[],
    )

    await harness.run("note-writer")

    assert harness.sandbox.allowed_tools == ("fs.write",)
    assert harness.sandbox.allowed_paths == (notes.resolve(),)


# ------------------------------------- (j) what comes back to the child (output, not arguments)


async def test_a_text_keyed_result_reaches_the_child_as_content_not_a_mask(
    store: MemoryStore, tmp_path: Path
) -> None:
    """``data["text"]`` is the tool's *output*: masking it here is what made ``fs.read`` useless.

    The same key means the opposite thing on the way in (a typed password) and on the way out (a
    file's body, a control's value), so the argument rule must not be run over the reply — nested
    values included, because the masking walked containers too.
    """
    body = "the note body"
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.get_text", "uia.read", data={"window": "Notes", "text": body})],
        script=[("uia.get_text", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    reply = harness.sandbox.replies[0]
    assert reply.ok is True
    assert reply.data["text"] == body
    assert reply.data["window"] == "Notes"
    assert "[redacted]" not in json.dumps(reply.data)


async def test_a_nested_text_value_is_not_masked_either(store: MemoryStore, tmp_path: Path) -> None:
    """The default fake echoes its arguments into ``data`` — nested ``text`` and all."""
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes", "text": "the control's value"})],
    )

    await harness.run("note-writer")

    echo = cast(Mapping[str, object], harness.sandbox.replies[0].data["seen"])
    assert echo["text"] == "the control's value"


async def test_fs_read_returns_the_files_content_to_the_script(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The measured repro, end to end: a trusted skill reads a file and receives its content."""
    notes = tmp_path / "notes"
    notes.mkdir()
    note = notes / "hello.txt"
    # Bytes, so the newline is exactly the one asserted (``write_text`` would translate it to CRLF).
    note.write_bytes(b"keep me\n")
    harness = _harness(
        tmp_path,
        store,
        capabilities="fs.read",
        allowed_paths=notes,
        script=[("fs.read", {"path": str(note)})],
    )

    await harness.run("note-writer")

    reply = harness.sandbox.replies[0]
    assert reply.ok is True
    assert reply.data["text"] == "keep me\n"
    assert reply.data["bytes"] == len("keep me\n")
    assert reply.data["truncated"] is False
    assert harness.bus.payloads(TASK_DONE)[0]["ok"] is True


async def test_a_maximum_size_read_arrives_whole(store: MemoryStore, tmp_path: Path) -> None:
    """``MAX_DATA_CHARS`` equals ``fs.MAX_READ_BYTES``: a legal read is not clipped twice."""
    notes = tmp_path / "notes"
    notes.mkdir()
    note = notes / "big.txt"
    note.write_text("a" * MAX_DATA_CHARS, encoding="utf-8")
    harness = _harness(
        tmp_path,
        store,
        capabilities="fs.read",
        allowed_paths=notes,
        script=[("fs.read", {"path": str(note)})],
    )

    await harness.run("note-writer")

    reply = harness.sandbox.replies[0]
    assert len(cast(str, reply.data["text"])) == MAX_DATA_CHARS
    assert reply.data["truncated"] is False


async def test_a_result_larger_than_the_reply_budget_is_still_bounded(
    store: MemoryStore, tmp_path: Path
) -> None:
    """Bounded as a frame, not as a secret: each string at ``MAX_DATA_CHARS``, the whole at the
    total.

    The sandbox rejects a protocol line over 1 MiB, so an unbounded ``data`` is a violation waiting
    for a big enough window: the cap is what keeps a huge tree a *large answer* rather than a
    quarantine.
    """
    huge = {
        "text": "x" * (MAX_DATA_CHARS + 4096),
        "items": ["y" * 1000 for _ in range(1000)],
        "after": "dropped once the budget is spent",
    }
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read", data=huge)],
        script=[("uia.read", {"window": "Notes"})],
    )

    await harness.run("note-writer")

    payload = harness.sandbox.replies[0].data
    assert len(cast(str, payload["text"])) == MAX_DATA_CHARS
    items = cast(Sequence[str], payload["items"])
    assert 0 < len(items) < 1000
    assert sum(len(item) for item in items) <= MAX_DATA_TOTAL_CHARS
    # Every string is bounded, and no value was replaced by a mask.
    assert all(len(item) <= MAX_DATA_CHARS for item in items)
    assert "[redacted]" not in json.dumps(payload)


async def test_the_audit_row_still_masks_an_argument_the_reply_does_not(
    store: MemoryStore, tmp_path: Path
) -> None:
    """The two jobs side by side: ``text`` is masked in ``audit.jsonl`` and carried in the reply.

    This is the invariant the fix must not break — the audit row is byte-for-byte what it was, so
    a typed password stays out of the trail while the tool's own output stays readable by the
    script that asked for it.
    """
    harness = _harness(
        tmp_path,
        store,
        tools=[_tool("uia.read", "uia.read")],
        script=[("uia.read", {"window": "Notes", "text": "hunter2"})],
    )

    await harness.run("note-writer")

    row = harness.rows()[0]
    assert row["args"] == {
        "window": "Notes",
        "text": "[redacted]",
        "textLength": len("hunter2"),
    }
    echo = cast(Mapping[str, object], harness.sandbox.replies[0].data["seen"])
    assert echo["text"] == "hunter2"
