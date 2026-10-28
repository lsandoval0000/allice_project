"""Node 3.5's contract: the allowlist, the encoded argv, and a killed timeout.

The table tests never start a process: ``asyncio.create_subprocess_exec`` is replaced by a recorder,
which is the only way to prove that a refused command never reaches the OS and that the argv carries
no cleartext. Two opt-in real runs (marked ``skipif`` for a non-Windows host) cover the parts a fake
cannot: that PowerShell actually runs an allowlisted command and that a timeout leaves no child
behind.
"""

from __future__ import annotations

import ast
import asyncio
import base64
import shutil
import sys
from pathlib import Path
from typing import Final

import pytest

from allice_core.config import Settings
from allice_core.control import shell
from allice_core.control.gate import policy_for
from allice_core.control.registry import ToolSpec

#: The five commands node 3.5 b names, verbatim, plus the separators a pipeline can hide behind.
REFUSED_COMMANDS: Final[tuple[str, ...]] = (
    "Remove-Item C:\\tmp\\leak.txt",
    "Stop-Process -Name notepad",
    "Set-ItemProperty HKLM:\\X -Name Y -Value Z",
    "Get-Process | Stop-Process",
    "Get-Date`; Remove-Item x",
    "Get-ChildItem; Remove-Item x",
    "Get-ChildItem $(Remove-Item x)",
    "Get-Date\nRemove-Item x",
    "Get-ChildItem > C:\\out.txt",
    "Get-ChildItem < C:\\in.txt",
    "Get-ChildItem & calc",
)

ALLOWED_COMMANDS: Final[tuple[str, ...]] = (
    "Get-Date",
    "Get-ChildItem -Path .",
    "Test-Path C:\\Windows",
    "Resolve-Path .",
    "Get-Process -Name explorer",
    "Get-ItemProperty HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion",
    "get-process",
)


class _FakeProcess:
    """A completed or hanging child, recording whether it was killed."""

    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", code: int = 0) -> None:
        self.returncode: int | None = code
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False
        self.waited = False

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9

    async def wait(self) -> int | None:
        self.waited = True
        return self.returncode


class _HangingProcess(_FakeProcess):
    """A child whose pipe never closes: only ``kill()`` ends the wait."""

    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(60)
        return b"", b""  # pragma: no cover - the sleep is cancelled by the caller's timeout


@pytest.fixture
def fake_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[list[str]], _FakeProcess]:
    """Replace process creation with a recorder and return ``(argv log, fake child)``."""
    recorded: list[list[str]] = []
    process = _FakeProcess(stdout=b"fake stdout")

    async def spawn(*args: object, **kwargs: object) -> _FakeProcess:
        recorded.append([str(arg) for arg in args])
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return recorded, process


def test_the_allowlist_is_the_shipped_tuple() -> None:
    """Node 3.5 a: the read-only cmdlets, in the order the plan names them."""
    assert shell.ALLOWED_CMDLETS == (
        "Get-",
        "Test-Path",
        "Resolve-Path",
        "Get-ChildItem",
        "Get-Process",
        "Get-ItemProperty",
    )
    assert shell.SHELL_TIMEOUT_SECONDS == 20.0
    assert shell.MAX_STDERR_CHARS == 2000


@pytest.mark.parametrize("cmdlet", ALLOWED_COMMANDS)
def test_read_only_commands_are_allowlisted(cmdlet: str) -> None:
    """Node 3.5 a: a first token on the allowlist, with no separator, runs without confirmation."""
    assert shell.is_allowlisted(cmdlet) is True


@pytest.mark.parametrize("cmdlet", REFUSED_COMMANDS)
def test_write_and_injection_commands_are_refused(cmdlet: str) -> None:
    """Node 3.5 b: every named write/injection form is outside the read-only path."""
    assert shell.is_allowlisted(cmdlet) is False


@pytest.mark.parametrize("cmdlet", ("", "   "))
def test_a_blank_command_is_not_allowlisted(cmdlet: str) -> None:
    """A blank line is not a read-only command and must not reach PowerShell."""
    assert shell.is_allowlisted(cmdlet) is False


@pytest.mark.parametrize("cmdlet", REFUSED_COMMANDS)
async def test_a_refused_command_is_denied_and_never_spawned(
    fake_spawn: tuple[list[list[str]], _FakeProcess],
    cmdlet: str,
) -> None:
    """Node 3.5 b: ``run`` refuses before process creation; only the irreversible tool runs it."""
    recorded, _ = fake_spawn

    outcome = await shell.run(cmdlet)

    assert outcome.status == "denied"
    assert outcome.data["allowlisted"] is False
    assert recorded == [], "a refused command must not reach the OS"


async def test_the_irreversible_entry_point_is_always_confirmed() -> None:
    """Node 3.5 b: ``run_irreversible`` is ``confirm`` even when the destructive switch is off."""
    spec = ToolSpec(
        name="run_irreversible",
        description="run any PowerShell command after confirmation",
        capabilities=shell.CAPABILITIES,
        callable=shell.run_irreversible,
        irreversible=True,
    )
    settings = Settings(
        permissions={"computerControl": True, "destructiveAlwaysConfirm": False}
    )
    allowed_spec = ToolSpec(
        name="run",
        description="run a read-only command",
        capabilities=shell.CAPABILITIES,
        callable=shell.run,
    )

    assert policy_for(spec, settings) == "confirm"
    assert policy_for(allowed_spec, settings) == "allow"


async def test_the_argv_has_no_cleartext_and_decodes_back_to_the_command(
    fake_spawn: tuple[list[list[str]], _FakeProcess],
) -> None:
    """Node 3.5 c: ``-EncodedCommand`` base64(UTF-16LE) is the only place the command travels."""
    recorded, _ = fake_spawn

    outcome = await shell.run("Get-Date")

    assert outcome.status == "ok", outcome.detail
    argv = recorded[0]
    assert argv[1:6] == [
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
    ]
    assert len(argv) == 7
    assert "Get-Date" not in " ".join(argv)
    assert base64.b64decode(argv[6]).decode("utf-16-le") == "Get-Date"


async def test_the_observation_carries_stdout_stderr_and_exit_code(
    fake_spawn: tuple[list[list[str]], _FakeProcess],
) -> None:
    """Node 3.5 a: ``{stdout, stderr, exitCode, durationMs}`` is what the planner reads."""
    _, process = fake_spawn
    process._stdout = b"10/28/2026"
    process._stderr = b"warning"
    process.returncode = 3

    outcome = await shell.run("Get-Date")

    assert outcome.status == "ok"
    assert outcome.data["stdout"] == "10/28/2026"
    assert outcome.data["stderr"] == "warning"
    assert outcome.data["stderrTruncated"] is False
    assert outcome.data["exitCode"] == 3
    assert isinstance(outcome.data["durationMs"], float)


async def test_stderr_is_truncated_to_two_thousand_characters(
    fake_spawn: tuple[list[list[str]], _FakeProcess],
) -> None:
    """Node 3.5 d: a chatty failure cannot flood the observation or the audit row."""
    _, process = fake_spawn
    process._stderr = b"x" * 3000

    outcome = await shell.run("Get-Date")

    stderr = outcome.data["stderr"]
    assert isinstance(stderr, str)
    assert len(stderr) == shell.MAX_STDERR_CHARS
    assert outcome.data["stderrTruncated"] is True


async def test_a_timeout_kills_and_reaps_the_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Node 3.5 d: the timeout branch calls ``kill()`` and waits for the process."""
    process = _HangingProcess()

    async def spawn(*args: object, **kwargs: object) -> _HangingProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    outcome = await shell.run("Get-Date", timeout=0.05)

    assert outcome.status == "timeout"
    assert outcome.data["killed"] is True
    assert process.killed is True
    assert process.waited is True


@pytest.mark.parametrize(
    ("cmdlet", "timeout"),
    [
        ("", 20.0),
        ("   ", 20.0),
        (None, 20.0),
        ("Get-Date", 0),
        ("Get-Date", -1.0),
        ("Get-Date", True),
        ("Get-Date", "fast"),
        ("Get-Date", float("inf")),
        ("Get-Date", float("nan")),
    ],
)
async def test_invalid_arguments_are_errors_and_spawn_nothing(
    fake_spawn: tuple[list[list[str]], _FakeProcess],
    cmdlet: object,
    timeout: object,
) -> None:
    """A bad command or timeout is an ``error`` observation, never a process launch."""
    recorded, _ = fake_spawn

    outcome = await shell.run(cmdlet, timeout=timeout)  # type: ignore[arg-type]

    assert outcome.status == "error"
    assert outcome.detail
    assert recorded == []


async def test_a_missing_powershell_degrades_to_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Degrade as data: no shell is ``available:false`` with a detail, not an exception."""
    monkeypatch.setattr(shutil, "which", lambda name: None)

    outcome = await shell.run("Get-Date")

    assert outcome.status == "unavailable"
    assert outcome.data["available"] is False
    assert "PowerShell" in outcome.summary


def test_the_module_never_uses_a_shell_string() -> None:
    """The injection proof is structural: no ``shell`` keyword reaches any call."""
    source = Path(shell.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    shell_keywords = [
        keyword.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
        if keyword.arg == "shell"
    ]

    assert "create_subprocess_exec" in source
    assert shell_keywords == []
    assert "_encode(command)" in source
    assert "-EncodedCommand" in source


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell is a Windows executable")
async def test_a_real_read_only_command_runs() -> None:
    """Node 3.5 a, for real: an allowlisted command produces stdout and exit code 0."""
    outcome = await shell.run("Get-Date -Format o")

    assert outcome.status == "ok", outcome.detail
    assert outcome.data["exitCode"] == 0
    assert isinstance(outcome.data["stdout"], str) and outcome.data["stdout"]
    assert outcome.data["stderrTruncated"] is False


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell is a Windows executable")
async def test_a_real_timeout_does_not_wait_for_the_child() -> None:
    """Node 3.5 d, for real: a hung child is killed well before its own five seconds elapse."""
    outcome = await shell.run_irreversible("Start-Sleep -Seconds 5", timeout=0.3)

    assert outcome.status == "timeout"
    assert outcome.data["killed"] is True
    assert isinstance(outcome.data["durationMs"], float)
    assert outcome.data["durationMs"] < 3000.0
