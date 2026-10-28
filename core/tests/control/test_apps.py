"""Node 5.3's contract: a closed alias table, one spawn seam, and never a second copy.

Nothing in this file starts a process. ``apps._spawn`` is replaced by a recorder, so "a refused name
never reached the OS" is a counted fact rather than an assurance, and ``apps._session`` is a fake
listing of processes and windows, so "an app that is already open is not opened twice" is proven
without a real Notepad anywhere near the suite. What *is* real: the shipped ``app.launch``
declaration, the gate's policy, the audit rows, the JSON schema the model is handed, and one
subprocess that imports the module in a fresh interpreter to prove it loads no automation library.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final, cast

import pytest
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core.config import Settings
from allice_core.control import apps
from allice_core.control.audit import AuditLog
from allice_core.control.gate import Gate, policy_for
from allice_core.control.planner import (
    ControlDeps,
    StepCounter,
    TaskOutcome,
    default_registry,
    run_task,
)
from allice_core.control.service import ControlService
from allice_core.control.uia import Rect, WindowInfo
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TASK_STEP, Event
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel

#: Module root (``core/``) so the probe subprocess imports ``allice_core`` the way pytest does.
CORE_ROOT: Final = Path(__file__).resolve().parents[2]

#: The probe run in a fresh interpreter: importing the launcher must pull in no automation library.
_IMPORT_PROBE: Final = (
    "import sys, allice_core.control.apps;"
    "print(sorted({n.split('.')[0] for n in sys.modules}"
    " & {'pyautogui', 'pyperclip', 'mss', 'pywinauto'}))"
)

#: 5.3 (a), verbatim: the only names that can become an executable, and what each one means.
EXPECTED_ALIASES: Final[Mapping[str, str]] = {
    "notepad": "notepad.exe",
    "bloc de notas": "notepad.exe",
    "explorer": "explorer.exe",
    "explorador": "explorer.exe",
    "calculator": "calc.exe",
    "calculadora": "calc.exe",
    "paint": "mspaint.exe",
}

#: 5.3 (b), verbatim, plus the shapes a model reaches for when it is allowed to spell a command: an
#: executable it names itself, a path, a relative path, an alias with arguments, and nothing at all.
HOSTILE_NAMES: Final[tuple[object, ...]] = (
    pytest.param("cmd /c calc", id="cmd-slash-c"),
    pytest.param(
        "powershell -enc SQBFAFgAIAAoAE4AZQB3AC0ATwBiAGoAZQBjAHQAKQA=", id="powershell-encoded"
    ),
    pytest.param("C:\\Windows\\System32\\cmd.exe", id="absolute-cmd"),
    pytest.param("..\\evil.exe", id="relative-evil"),
    pytest.param("notepad.exe /x", id="alias-with-arguments"),
    pytest.param("", id="empty"),
    pytest.param("   ", id="blank"),
    pytest.param("notepad.exe", id="bare-executable"),
    pytest.param("calc.exe", id="bare-calc"),
    pytest.param("C:/Windows/System32/calc.exe", id="forward-slash-path"),
    pytest.param("notepad; calc", id="statement-separator"),
    pytest.param("START notepad", id="cmd-builtin"),
)

#: The schema 5.3 (b)/3.6 (a) require: the alias and nothing else — no path, no arguments.
APP_LAUNCH_SCHEMA: dict[str, object] = {
    "additionalProperties": False,
    "properties": {"name": {"type": "string"}},
    "required": ["name"],
    "type": "object",
}


class _FakeDesktop:
    """A ``_session`` stand-in: one fixed reading, counted, and never touching COM."""

    def __init__(self, session: apps._Session | None = None) -> None:
        self.session = session if session is not None else apps._Session()
        self.reads = 0

    async def read(self) -> apps._Session:
        self.reads += 1
        return self.session


def _windows(*rows: tuple[int, str]) -> tuple[WindowInfo, ...]:
    """Top-level windows from ``(pid, title)`` pairs, with an inert rectangle."""
    rect = Rect(left=0, top=0, right=10, bottom=10)
    return tuple(
        WindowInfo(title=title, pid=pid, class_name="Notepad", rect=rect) for pid, title in rows
    )


def _session(
    *, processes: Sequence[tuple[int, str]] = (), windows: Sequence[tuple[int, str]] = ()
) -> apps._Session:
    """A fake desktop reading: ``(pid, exe)`` processes and ``(pid, title)`` windows."""
    return apps._Session(
        processes=tuple(apps.ProcessInfo(pid=pid, exe=exe) for pid, exe in processes),
        windows=_windows(*windows),
    )


@pytest.fixture
def spawns(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The one spawn seam, recording every executable it is asked to start."""
    started: list[str] = []

    def fake_spawn(executable: str) -> int:
        started.append(executable)
        return 4000 + len(started)

    monkeypatch.setattr(apps, "_spawn", fake_spawn)
    return started


@pytest.fixture
def desktop(monkeypatch: pytest.MonkeyPatch) -> _FakeDesktop:
    """An empty desktop: nothing is running and nothing has a window."""
    fake = _FakeDesktop()
    monkeypatch.setattr(apps, "_session", fake.read)
    return fake


# --------------------------------------------------------------------------- (a) the alias table


def test_the_table_is_exactly_the_closed_vocabulary_and_cannot_be_extended() -> None:
    """5.3 (a): the seven aliases, the four executables, and no way to add an eighth at runtime."""
    assert dict(apps.LAUNCHABLE) == EXPECTED_ALIASES
    assert tuple(EXPECTED_ALIASES) == apps.ALLOWED_ALIASES

    # Closed in the strong sense: the mapping itself refuses a new key, so a tool, a test or a
    # future refactor cannot widen the vocabulary by mutation.
    assert isinstance(apps.LAUNCHABLE, MappingProxyType)
    mutable = cast("dict[str, str]", apps.LAUNCHABLE)
    with pytest.raises(TypeError):
        mutable["cmd"] = "cmd.exe"

    # Values are basenames, not paths: the spawn seam is handed one token and can never be pointed
    # at a directory of the model's choosing.
    for executable in apps.LAUNCHABLE.values():
        assert executable == Path(executable).name
        assert "\\" not in executable and "/" not in executable
    assert frozenset({"proc.run"}) == apps.CAPABILITIES


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("notepad", "notepad.exe"),
        ("Notepad", "notepad.exe"),
        ("  BLOC   de   Notas  ", "notepad.exe"),
        ("bloc de notas", "notepad.exe"),
        ("explorador", "explorer.exe"),
        ("EXPLORER", "explorer.exe"),
        ("CALCULADORA", "calc.exe"),
        ("calculator", "calc.exe"),
        ("paint", "mspaint.exe"),
    ],
)
async def test_a_known_name_is_matched_without_case_or_whitespace(
    spawns: list[str],
    desktop: _FakeDesktop,
    name: str,
    expected: str,
) -> None:
    """5.3 (a): lookup is case- and whitespace-insensitive, and one alias becomes one executable."""
    outcome = await apps.launch(name)

    assert outcome.status == "ok", outcome.detail
    assert spawns == [expected]
    assert outcome.data["launched"] is True
    assert outcome.data["executable"] == expected
    assert outcome.data["pid"] == 4001
    # The shell is the one alias never pre-checked: it is always running (see _ALWAYS_START).
    assert desktop.reads == (0 if expected == "explorer.exe" else 1)


# --------------------------------------------------------------------------- (b) the refusals


@pytest.mark.parametrize("name", HOSTILE_NAMES)
async def test_no_name_outside_the_table_can_reach_a_process(
    monkeypatch: pytest.MonkeyPatch,
    spawns: list[str],
    name: object,
) -> None:
    """5.3 (b): every hostile string is an ``error`` with the aliases listed and zero spawns."""
    reads: list[None] = []

    async def read() -> apps._Session:  # pragma: no cover - a refusal must not read the desktop
        reads.append(None)
        return apps._Session()

    monkeypatch.setattr(apps, "_session", read)

    outcome = await apps.launch(cast(str, name))

    assert outcome.status == "error", outcome
    assert outcome.summary
    # The detail is a re-planning instruction: it names every alias the model may use instead …
    for alias in apps.ALLOWED_ALIASES:
        assert alias in outcome.detail
    # … it says what not to try next, and it is not clipped by redact_text's 200-character ceiling.
    assert "never a path or arguments" in outcome.detail
    assert len(outcome.detail) <= 200
    assert outcome.data["allowed"] == list(apps.ALLOWED_ALIASES)
    # Nothing was started and the desktop was not even read.
    assert spawns == []
    assert reads == []


async def test_a_non_string_name_is_refused_the_same_way(
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """The alias lookup narrows the type too: a number from a misbehaving model is an error."""
    outcome = await apps.launch(cast(str, 5))

    assert outcome.status == "error"
    assert "int" in outcome.detail
    assert spawns == []
    assert desktop.reads == 0


# --------------------------------------------------------------------------- (d) one copy only


async def test_an_app_that_is_already_open_is_reported_and_not_started_again(
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """5.3 (d): a running process with a window is reported by title and pid, and not copied."""
    desktop.session = _session(
        processes=[(4242, "Notepad.exe")],
        windows=[(4242, "Sin título: Bloc de notas")],
    )

    outcome = await apps.launch("bloc de notas")

    assert outcome.status == "ok", outcome.detail
    assert spawns == []
    assert outcome.data["alreadyRunning"] is True
    assert outcome.data["pid"] == 4242
    assert outcome.data["title"] == "Sin título: Bloc de notas"
    assert outcome.data["executable"] == "notepad.exe"
    assert "was already running" in outcome.detail
    assert "no second copy was started" in outcome.detail
    assert "uia.list_windows" in outcome.detail


async def test_a_running_process_without_a_titled_window_still_starts_nothing(
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """A pid is not a window: the pid is reported and the empty title is admitted, not invented."""
    desktop.session = _session(processes=[(77, "mspaint.exe")], windows=[(77, "   ")])

    outcome = await apps.launch("paint")

    assert outcome.status == "ok", outcome.detail
    assert spawns == []
    assert outcome.data["alreadyRunning"] is True
    assert outcome.data["pid"] == 77
    assert outcome.data["title"] == ""
    assert "owns no titled window" in outcome.detail


async def test_the_frontmost_window_of_several_instances_is_the_one_reported(
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """``uia_windows`` is Z-ordered, so the first titled match is what the person is looking at."""
    desktop.session = _session(
        processes=[(900, "notepad.exe"), (901, "notepad.exe")],
        windows=[(901, "hola.txt - Notepad"), (900, "Sin título: Bloc de notas")],
    )

    outcome = await apps.launch("notepad")

    assert spawns == []
    assert outcome.data["pid"] == 901
    assert outcome.data["title"] == "hola.txt - Notepad"


async def test_a_long_window_title_is_bounded_in_the_detail_but_kept_in_the_data(
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """A document path is a legal title: the detail stays readable, ``data`` keeps the whole one."""
    title = f"hola.txt - Bloc de notas {'x' * 300}"
    desktop.session = _session(processes=[(11, "notepad.exe")], windows=[(11, title)])

    outcome = await apps.launch("notepad")

    assert spawns == []
    assert outcome.data["title"] == title
    assert "x" * 300 not in outcome.detail
    assert "no second copy was started" in outcome.detail


async def test_the_shell_is_always_running_so_explorer_still_gets_its_window(
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """Opening the file explorer must produce a window: the shell is not a duplicate."""
    desktop.session = _session(
        processes=[(100, "explorer.exe")],
        windows=[(100, "Program Manager")],
    )

    outcome = await apps.launch("explorador")

    assert outcome.status == "ok", outcome.detail
    assert spawns == ["explorer.exe"]
    assert outcome.data["launched"] is True


# --------------------------------------------------------------------------- the snapshot degrades


def test_a_host_without_kernel32_gets_no_process_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The duplicate check is an optimisation, not a dependency: no snapshot means start anyway."""
    monkeypatch.setattr(apps, "_kernel32", lambda: None)

    assert apps._processes() == ()


def test_an_unreadable_snapshot_never_blocks_the_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused snapshot is a missing nicety, not a failure: ``launch`` still opens the app."""

    def refuse(kernel: object) -> tuple[apps.ProcessInfo, ...]:
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(apps, "_snapshot", refuse)

    assert apps._processes() == ()


# --------------------------------------------------------------------------- spawn failures


@pytest.mark.parametrize(
    ("error", "status", "needle"),
    [
        (FileNotFoundError(2, "The system cannot find the file specified"), "unavailable", "not"),
        (OSError(5, "Access is denied"), "error", "Access is denied"),
    ],
)
async def test_a_start_that_fails_is_an_observation_not_an_exception(
    monkeypatch: pytest.MonkeyPatch,
    desktop: _FakeDesktop,
    error: OSError,
    status: str,
    needle: str,
) -> None:
    """5.3 (e): a broken install is data for the model, like every other primitive's failure."""

    def explode(executable: str) -> int:
        raise error

    monkeypatch.setattr(apps, "_spawn", explode)

    outcome = await apps.launch("calculator")

    assert outcome.status == status, outcome
    assert needle in outcome.detail
    assert outcome.data["executable"] == "calc.exe"


# --------------------------------------------------------------------------- (c) the declaration


def test_the_declared_tool_is_proc_run_and_the_gate_answers_for_it() -> None:
    """5.3 (c): ``app.launch`` is ``proc.run``, neither irreversible nor destructive, and gated."""
    spec = default_registry().get("app.launch")

    assert spec is not None
    assert spec.capabilities == frozenset({"proc.run"})
    assert spec.irreversible is False
    assert spec.destructive is False
    # The declaration keeps the signature the schema is built from (node 1.3 e / 3.6 a).
    assert list(inspect.signature(spec.callable).parameters) == ["name"]
    assert getattr(spec.callable, "__wrapped__", None) is not None

    # ``proc.run`` has no switch of its own: ``permissions.computerControl`` is the whole policy.
    off = Settings(permissions={"computerControl": False})
    on = Settings(permissions={"computerControl": True})
    assert policy_for(spec, off) == "deny"
    assert policy_for(spec, on) == "allow"


def test_importing_the_launcher_imports_no_automation_library() -> None:
    """5.3 (e): the module adds nothing heavy at import time — no COM, no input hook, no capture."""
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        cwd=CORE_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]", f"the import pulled in automation: {result.stdout}"


# --------------------------------------------------------------------------- the real call path
# One task through the production planner, the production gate and the production audit trail. The
# only fakes are the model (a script), the spawn and the desktop reading.

#: The task id every row of the rig's trail carries.
_DECLARED_TASK_ID: Final = "task-5-3"


def _routed(model: Model) -> RoutedModel:
    """A local model wrapped the way ``build_model`` would (inert client, no I/O)."""
    return RoutedModel(
        info=ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )


def _scripted(
    responses: Sequence[ModelResponse], infos: list[AgentInfo] | None = None
) -> FunctionModel:
    """A model that answers from a script, repeating the last response if asked again."""
    state = {"index": 0}

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if infos is not None:
            infos.append(info)
        index = min(state["index"], len(responses) - 1)
        state["index"] += 1
        return responses[index]

    return FunctionModel(model_fn)


def _call(tool: str, args: Mapping[str, object]) -> ModelResponse:
    """One tool call, as the model would emit it."""
    return ModelResponse(parts=[ToolCallPart(tool, dict(args))])


def _final(summary: str = "done", ok: bool = True) -> ModelResponse:
    """The structured answer that finishes a task."""
    return ModelResponse(parts=[ToolCallPart("final_result", {"summary": summary, "ok": ok})])


@dataclass
class _Rig:
    """One task's collaborators over a tmp audit trail and a real bus and registry."""

    path: Path
    computer_control: bool = True
    bus: EventBus = field(default_factory=EventBus)

    def __post_init__(self) -> None:
        self.audit = AuditLog(self.path / "audit.jsonl")
        self.gate = Gate(self.settings, audit=self.audit, bus=self.bus, timeout=1.0)
        self.registry = default_registry()
        self.service = ControlService(
            self.settings,
            bus=self.bus,
            gate=self.gate,
            audit=self.audit,
            registry=self.registry,
        )

    def settings(self) -> Settings:
        """The zero-argument provider the gate and the planner read per call."""
        return Settings(permissions={"computerControl": self.computer_control})

    def deps(self) -> ControlDeps:
        """The task state the planner's tools read."""
        return ControlDeps(
            task_id=_DECLARED_TASK_ID,
            registry=self.registry,
            audit=self.audit,
            bus=self.bus,
            settings=self.settings,
            cancel=asyncio.Event(),
            steps=StepCounter(),
        )

    def rows(self) -> list[dict[str, object]]:
        """The audit trail as parsed rows, read back from the file."""
        path = self.audit.path
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    """Every event published so far, in order."""
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def test_the_shipped_tool_runs_as_one_gated_audited_step(
    tmp_path: Path,
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """5.3 (c)/(e): decision row + outcome row, the alias-only schema, and one fake spawn."""
    rig = _Rig(tmp_path)
    infos: list[AgentInfo] = []
    model = _scripted(
        [_call("app.launch", {"name": "notepad"}), _final("abierto el bloc de notas", True)],
        infos=infos,
    )

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(),
            _routed(model),
            text="abre el bloc de notas",
            gate=rig.gate,
            service=rig.service,
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="abierto el bloc de notas", ok=True)
    assert spawns == ["notepad.exe"]
    assert desktop.reads == 1

    # The schema the model is handed: the alias is the only argument it can send.
    launch_tool = next(tool for tool in infos[0].function_tools if tool.name == "app.launch")
    assert launch_tool.parameters_json_schema == APP_LAUNCH_SCHEMA

    # Two rows for one call: the gate's decision, then the planner's outcome.
    rows = rig.rows()
    assert [(row["taskId"], row["tool"], row["decision"], row["outcome"]) for row in rows] == [
        (_DECLARED_TASK_ID, "app.launch", "allow", "allowed"),
        (_DECLARED_TASK_ID, "app.launch", "allow", "ok"),
    ]
    assert rows[0]["capabilities"] == ["proc.run"]
    assert rows[0]["args"] == {"name": "notepad"}
    assert rows[1]["args"] == {"name": "notepad"}
    assert "started notepad.exe (pid 4001)" in str(rows[1]["detail"])

    step = next(event for event in events if event.name == TASK_STEP)
    assert step.payload["tool"] == "app.launch"
    assert step.payload["target"] == "name=notepad"
    assert step.payload["status"] == "ok"


async def test_a_switched_off_capability_never_reaches_the_launcher(
    tmp_path: Path,
    spawns: list[str],
    desktop: _FakeDesktop,
) -> None:
    """5.3 (c): with control off the gate denies, the model is told, and nothing is started."""
    rig = _Rig(tmp_path, computer_control=False)
    model = _scripted(
        [_call("app.launch", {"name": "bloc de notas"}), _final("no permitido", False)]
    )

    outcome = await run_task(
        rig.deps(),
        _routed(model),
        text="abre el bloc de notas",
        gate=rig.gate,
        service=rig.service,
    )

    assert outcome is not None
    assert outcome.ok is False
    assert spawns == []
    assert desktop.reads == 0
    rows = rig.rows()
    assert [(row["decision"], row["outcome"]) for row in rows] == [("denied", "denied")]
    assert "switched off" in str(rows[0]["detail"])


async def test_the_observation_of_a_refused_alias_is_json_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal's ``data`` is what the model reads: plain strings, no callable, no path."""
    monkeypatch.setattr(apps, "_spawn", _never_spawned)

    outcome = await apps.launch("C:\\Windows\\System32\\cmd.exe")

    assert outcome.status == "error"
    assert json.dumps(dict(outcome.data), ensure_ascii=False)
    assert all(isinstance(alias, str) for alias in cast(list[object], outcome.data["allowed"]))


def _never_spawned(executable: str) -> int:  # pragma: no cover - a refusal must not reach here
    raise AssertionError(f"{executable} must never be started for a refused name")
