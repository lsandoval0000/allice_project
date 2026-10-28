"""The shell layer: a read-only PowerShell allowlist, an encoded argv, and a killed timeout.

**Two entry points, one executor.** :func:`run` is the *read-only* tool: it refuses anything whose
first token is not one of :data:`ALLOWED_CMDLETS` or whose text carries a command separator, an
operator, a backtick escape or a subexpression. :func:`run_irreversible` is the *confirmed* tool:
it accepts any command, and a ``ToolSpec`` wrapping it **must** be declared ``irreversible=True`` so
the gate always asks a person first (node 3.5 b, R-011) — no configuration switch can turn that
confirmation off. Splitting them is what keeps the common case fast and the dangerous case loud.

**The command never appears in argv.** ``powershell.exe`` is started with
``-NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand <base64>``, where the base64
is the UTF-16LE bytes of the command (PowerShell's documented wire form for ``-EncodedCommand``).
There is no ``shell=True``, no string interpolation by a shell and no quoting to get wrong: the
only thing the process sees is one opaque token. A command containing ``"``, ``;`` or a newline is
therefore not a parsing problem — it is either refused by the allowlist or encoded whole.

**Bounded.** :data:`SHELL_TIMEOUT_SECONDS` is the default; on expiry the child is killed and reaped,
and the caller gets ``Observation(status="timeout")`` with ``killed: true`` rather than a task that
waits for a hung command. stderr is clipped to :data:`MAX_STDERR_CHARS` (2000) so a chatty failure
cannot flood the observation or the audit row.

**Exit codes are data.** A non-zero exit code is a *completed* command — status ``ok`` with
``exitCode`` set — because the planner needs to read the code and decide whether to re-plan; only a
process that could not start or could not be killed is a transport failure.

**Out of scope.** Driving Excel/Word through COM would be a PowerShell script shaped like the
allowlist's read-only verbs or a new ``irreversible`` tool with its own confirmation; it is not a
third path here.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import shutil
import subprocess
import time
from typing import Final

from allice_core.control.capabilities import Capability
from allice_core.control.redact import redact_text
from allice_core.control.registry import Observation

__all__ = [
    "ALLOWED_CMDLETS",
    "CAPABILITIES",
    "MAX_STDERR_CHARS",
    "SHELL_TIMEOUT_SECONDS",
    "ShellUnavailable",
    "is_allowlisted",
    "run",
    "run_irreversible",
]

logger = logging.getLogger(__name__)

#: ``shell.run`` is what both entry points exercise; the difference between them is the
#: ``irreversible`` flag on the ``ToolSpec``, never a different capability.
CAPABILITIES: Final[frozenset[Capability]] = frozenset({"shell.run"})

#: The read-only cmdlets, matched as prefixes of the command's first token (case-insensitive).
#: ``Get-`` is the family rule; the named entries are the four read-only cmdlets the plan
#: sanctions explicitly and are kept for documentation value even where ``Get-`` already covers
#: them. Anything else — ``Remove-Item``, ``Stop-Process``, ``Set-ItemProperty`` — is not here.
ALLOWED_CMDLETS: Final[tuple[str, ...]] = (
    "Get-",
    "Test-Path",
    "Resolve-Path",
    "Get-ChildItem",
    "Get-Process",
    "Get-ItemProperty",
)

#: Characters that turn a "read" into a pipeline, a statement sequence, an escape or a
#: subexpression. Newlines and redirections are included although the node names the first five:
#: PowerShell treats a line break as a statement separator, and ``>`` writes a file, which a
#: read-only tool must never do.
INJECTION_MARKERS: Final[tuple[str, ...]] = (";", "|", "&", "`", "$(", "\r", "\n", ">", "<")

#: Default ceiling for one command, in seconds.
SHELL_TIMEOUT_SECONDS: Final = 20.0

#: How much stderr the observation (and therefore the audit row) may carry.
MAX_STDERR_CHARS: Final = 2000

#: Keep a console window from flashing for every command when the sidecar has no console.
_NO_WINDOW: Final = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ShellUnavailable(RuntimeError):
    """No PowerShell on this machine, or the process could not be started."""


class _InvalidCommand(ValueError):
    """An argument is not a command string or a positive timeout (never escapes)."""


def is_allowlisted(cmdlet: str) -> bool:
    """Whether ``cmdlet`` may run without a confirmation through :func:`run`.

    The rule is the first token plus a ban on every separator: a prefix alone would let
    ``"Get-Process | Stop-Process"`` through, and the pipeline is the injection. Matching is
    case-insensitive because PowerShell's own verb matching is.
    """
    text = cmdlet.strip()
    if not text:
        return False
    if any(marker in text for marker in INJECTION_MARKERS):
        return False
    first = text.split(maxsplit=1)[0].casefold()
    return any(first.startswith(prefix.casefold()) for prefix in ALLOWED_CMDLETS)


async def run(cmdlet: str, *, timeout: float = SHELL_TIMEOUT_SECONDS) -> Observation:
    """Run one read-only PowerShell command; anything else is refused as ``denied``.

    Args:
        cmdlet: A PowerShell command whose first token is on :data:`ALLOWED_CMDLETS` and whose text
            carries no separator or operator.
        timeout: Seconds before the child is killed and ``status="timeout"`` is returned.

    Returns:
        ``Observation(status="ok")`` with ``data`` = ``{stdout, stderr, exitCode, durationMs}``
        (plus ``stderrTruncated``). A command outside the allowlist is ``status="denied"`` and is
        never started; it must go through :func:`run_irreversible`, whose ``ToolSpec`` is
        ``irreversible=True`` and therefore always confirms.
    """
    try:
        command = _command(cmdlet)
        seconds = _timeout(timeout)
    except _InvalidCommand as exc:
        return _rejected(exc)
    if not is_allowlisted(command):
        return Observation(
            status="denied",
            summary="command is not on the read-only allowlist",
            detail=(
                "only read-only commands (Get-*, Test-Path, Resolve-Path, Get-ChildItem, "
                "Get-Process, Get-ItemProperty) without ; | & ` $( or a line break run without "
                "confirmation; send this one through the irreversible shell tool"
            ),
            data={"allowlisted": False},
        )
    return await _execute(command, seconds)


async def run_irreversible(cmdlet: str, *, timeout: float = SHELL_TIMEOUT_SECONDS) -> Observation:
    """Run **any** PowerShell command — only reachable through an ``irreversible=True`` tool.

    This function exists so the allowlist is a property of the fast path rather than a filter that
    silences legitimate work: deleting a file, stopping a process or writing a registry value is a
    real task, and it runs here after the gate has put the exact command in front of a person.

    The ``ToolSpec`` that wraps this **must** be declared ``irreversible=True``: the gate then
    answers ``confirm`` regardless of ``permissions.destructiveAlwaysConfirm`` (R-011). Declaring it
    destructive-not-irreversible would make the confirmation switchable off, which is the one thing
    node 3.5 b forbids.
    """
    try:
        command = _command(cmdlet)
        seconds = _timeout(timeout)
    except _InvalidCommand as exc:
        return _rejected(exc)
    return await _execute(command, seconds)


async def _execute(command: str, timeout: float) -> Observation:
    """Spawn ``powershell.exe`` with an encoded command and bound it by ``timeout``."""
    started = time.perf_counter()
    try:
        powershell = _powershell()
    except ShellUnavailable as exc:
        return Observation(
            status="unavailable",
            summary="PowerShell is not available",
            detail=redact_text(str(exc)),
            data={"available": False},
        )
    argv = [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
        _encode(command),
    ]
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
    except OSError as exc:
        logger.debug("PowerShell could not be started", exc_info=True)
        return Observation(
            status="unavailable",
            summary="PowerShell could not be started",
            detail=redact_text(f"{type(exc).__name__}: {exc}"),
            data={"available": False},
        )
    try:
        stdout_bytes, stderr_bytes = await asyncio.wait_for(process.communicate(), timeout)
    except TimeoutError:
        process.kill()
        await process.wait()
        logger.warning("a PowerShell command timed out after %g s and was killed", timeout)
        return Observation(
            status="timeout",
            summary=f"PowerShell command timed out after {timeout:g} s",
            detail="the child process was killed and reaped; nothing else was run",
            data={
                "timeoutSeconds": timeout,
                "killed": True,
                "durationMs": _elapsed_ms(started),
            },
        )
    stdout = _decode(stdout_bytes)
    stderr = _decode(stderr_bytes)
    truncated = len(stderr) > MAX_STDERR_CHARS
    exit_code = int(process.returncode) if process.returncode is not None else -1
    return Observation(
        status="ok",
        summary=f"PowerShell exited {exit_code} ({len(stdout)} chars of stdout)",
        data={
            "stdout": stdout,
            "stderr": stderr[:MAX_STDERR_CHARS],
            "stderrTruncated": truncated,
            "exitCode": exit_code,
            "durationMs": _elapsed_ms(started),
        },
    )


def _encode(command: str) -> str:
    """The ``-EncodedCommand`` wire form: base64 of the UTF-16LE command text.

    UTF-16LE is what PowerShell's decoder expects; base64 makes the argv one token that contains
    neither the command's text nor any character a shell or the Windows command-line parser would
    reinterpret.
    """
    return base64.b64encode(command.encode("utf-16-le")).decode("ascii")


def _powershell() -> str:
    """Resolve the PowerShell executable, preferring Windows PowerShell 5.1.

    Raises:
        ShellUnavailable: neither ``powershell.exe`` nor ``pwsh.exe`` is on ``PATH``.
    """
    for name in ("powershell.exe", "pwsh.exe"):
        found = shutil.which(name)
        if found:
            return found
    raise ShellUnavailable("neither powershell.exe nor pwsh.exe is on PATH")


def _decode(payload: bytes) -> str:
    """Decode child output as UTF-8, falling back to the OEM code page.

    PowerShell writes to a redirected pipe in the console's code page on Windows, so a Spanish
    error message is not necessarily UTF-8. The fallback is lossy rather than fatal: mangled
    accents must never make a command look like a transport failure.
    """
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload.decode("cp850", "replace")


def _command(cmdlet: object) -> str:
    """Trim and validate one command string.

    Raises:
        _InvalidCommand: the value is not a string or is blank.
    """
    if not isinstance(cmdlet, str):
        raise _InvalidCommand(f"cmdlet must be a string, not {type(cmdlet).__name__}")
    command = cmdlet.strip()
    if not command:
        raise _InvalidCommand("cmdlet must not be empty")
    return command


def _timeout(value: object) -> float:
    """Validate a positive, finite timeout in seconds.

    Raises:
        _InvalidCommand: the value is a boolean, not a number, non-finite, or not positive.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _InvalidCommand(f"timeout must be a number of seconds, not {value!r}")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise _InvalidCommand(f"timeout must be positive and finite, not {value!r}")
    return seconds


def _rejected(exc: _InvalidCommand) -> Observation:
    """An invalid argument is an ``error`` observation, not an exception in the planner."""
    return Observation(
        status="error",
        summary="invalid shell arguments",
        detail=redact_text(str(exc)),
    )


def _elapsed_ms(started: float) -> float:
    """Milliseconds since ``started``, rounded for a JSON-friendly observation."""
    return round((time.perf_counter() - started) * 1000.0, 1)
