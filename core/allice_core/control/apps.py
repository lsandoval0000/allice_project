"""The application launcher: a closed alias table, and exactly one place that starts a process.

**A model never spells a command line.** ``app.launch`` takes a *name*, and the name is looked up in
:data:`LAUNCHABLE` — a fixed, immutable table of ``alias -> executable basename``. A value that is
not a key (``"cmd /c calc"``, ``"C:\\Windows\\System32\\cmd.exe"``, ``"..\\evil.exe"``,
``"notepad.exe /x"``, an empty string, an executable name spelled by hand) is refused before
anything is spawned, and the refusal lists the aliases so the model can re-plan instead of guessing.
The values are *basenames*, never paths: :func:`_spawn` is handed one token from that table and
nothing else, so there is no argument, no quoting, no ``shell=True`` and no user text in the argv.

The table is closed in the strong sense: it is a ``MappingProxyType``, so nothing at runtime — a
tool, a test, a future refactor — can add an alias by mutating it. Adding an application is an edit
to this file and a new row in the test's expected table; there is no other way in.

**One spawn seam.** :func:`_spawn` is the only function in the package that creates a process, which
is what lets a test prove that a refused name never reached the OS: the spy on that one function
records zero calls. It is also the only process creation in the sidecar that asks to leave the
supervisor's Windows job object (:data:`CREATE_BREAKAWAY_FROM_JOB`), because an application a task
opened is the person's work and must outlive a sidecar restart. Everything else here reads (a
process snapshot, the window list) or decides.

**"Already open" is a running process, and its title is read when there is one.** Launching an app
the person is already looking at should not produce a second copy, so the first step is a reading of
the desktop (:func:`_session`: the running processes plus the top-level windows) and a match on the
alias's executable basename. A match starts nothing; the frontmost titled window of that process is
reported as the title and pid, and a process that owns no titled window says so instead of inventing
one. The one exception is the Windows shell: ``explorer.exe`` is *always* running, and
``explorer.exe`` with no arguments is exactly how one asks it for a window — so ``explorador``
always requests one instead of being suppressed by its own always-present desktop process. (Measured
on this machine: the frontmost titled window owned by ``explorer.exe`` is ``"Taskbar"`` — precisely
the wrong thing to report as "the file explorer is already open".)

**Honest limits.** ``calc.exe`` is a stub on Windows 10/11: it hands off to the packaged Calculator
(``CalculatorApp.exe``/``Calculator.exe``) and exits, so the duplicate check cannot see it by name —
running ``calc.exe`` again asks Windows to activate the already-running app rather than opening a
second window, which is the behaviour the check exists to provide. The snapshot is read with
``CreateToolhelp32Snapshot`` (stdlib ``ctypes``, no new dependency); a host without ``kernel32``
simply gets no duplicate check.

Nothing heavy is imported at module load: ``ctypes`` is stdlib, :mod:`allice_core.control.uia`
imports its COM library inside the call that needs it, and ``subprocess`` is only touched inside
:func:`_spawn`.
"""

from __future__ import annotations

import asyncio
import ctypes
import logging
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final, TypedDict, cast

from allice_core.control import uia
from allice_core.control.capabilities import Capability
from allice_core.control.redact import redact_text
from allice_core.control.registry import Observation
from allice_core.control.uia import WindowInfo

__all__ = [
    "ALLOWED_ALIASES",
    "CAPABILITIES",
    "CREATE_BREAKAWAY_FROM_JOB",
    "LAUNCHABLE",
    "ProcessInfo",
    "launch",
    "resolve_alias",
]

logger = logging.getLogger(__name__)

#: What opening an application exercises: it creates a process and nothing else. ``proc.run`` is
#: covered by ``permissions.computerControl`` (it has no switch of its own), so the gate refuses
#: ``app.launch`` with control off and allows it — no confirmation — with control on.
CAPABILITIES: Final[frozenset[Capability]] = frozenset({"proc.run"})

#: The only names that can become a process, and the executable each one means. Keys are stored
#: already normalised (casefolded, single-spaced), so :func:`resolve_alias` compares exactly one
#: form; values are basenames, never paths. Spanish aliases exist because the user's prompts are
#: Spanish: the model must not have to translate "bloc de notas" into an executable name.
LAUNCHABLE: Final[Mapping[str, str]] = MappingProxyType(
    {
        "notepad": "notepad.exe",
        "bloc de notas": "notepad.exe",
        "explorer": "explorer.exe",
        "explorador": "explorer.exe",
        "calculator": "calc.exe",
        "calculadora": "calc.exe",
        "paint": "mspaint.exe",
    }
)

#: Every alias, in table order: the refusal quotes them and the tool description lists them, so the
#: model learns the vocabulary from the same source that enforces it.
ALLOWED_ALIASES: Final[tuple[str, ...]] = tuple(LAUNCHABLE)

#: Executables whose start is never suppressed by the duplicate check. ``explorer.exe`` is the
#: Windows shell: it is always running, and being called with no arguments is how it is asked for a
#: window. Suppressing it would make "abre el explorador" do nothing at all.
_ALWAYS_START: Final[frozenset[str]] = frozenset({"explorer.exe"})

#: ``TH32CS_SNAPPROCESS``: snapshot every process (a read; it creates nothing).
_TH32CS_SNAPPROCESS: Final = 0x00000002

#: ``MAX_PATH``: the length of ``szExeFile`` in ``PROCESSENTRY32W``.
_MAX_EXE_CHARS: Final = 260

#: What ``CreateToolhelp32Snapshot`` returns when it fails. ``c_void_p`` maps a returned ``-1`` to
#: the unsigned pointer value, and a returned ``0`` to ``None``.
_INVALID_HANDLE: Final = ctypes.c_void_p(-1).value

#: Longest quoted requested name in a refusal detail. :func:`redact_text` clips the whole detail to
#: 200 characters, so the name is bounded and the alias list — which is what the model needs —
#: always fits ahead of it.
_MAX_REQUESTED_CHARS: Final = 40

#: Longest window title quoted in an "already open" detail. A Notepad title is often a full document
#: path, and the sentence that follows the title ("no second copy was started…") is the part the
#: model has to read — so the title is bounded here rather than letting ``redact_text`` cut the
#: instruction off the end. ``data["title"]`` still carries the title itself.
_MAX_TITLE_CHARS: Final = 120


class ProcessInfo(TypedDict):
    """One running process, as :func:`_processes` reports it."""

    pid: int
    exe: str


@dataclass(frozen=True, slots=True)
class _Session:
    """One reading of the desktop: the running processes and the top-level windows.

    Frozen and built in one place (:func:`_session`) so a test can hand :func:`launch` a fake
    session — a process list and a window list — without starting anything or touching COM.
    """

    processes: tuple[ProcessInfo, ...] = ()
    windows: tuple[WindowInfo, ...] = ()


class _ProcessEntry(ctypes.Structure):
    """The Win32 ``PROCESSENTRY32W`` layout ``Process32FirstW``/``Process32NextW`` fill.

    Declared with plain ``ctypes`` types rather than ``ctypes.wintypes``: that module cannot be
    imported on a non-Windows host, and this package is imported by the sidecar's test suite on any
    platform. Sizes and alignment follow the documented structure (``ULONG_PTR`` is pointer-sized,
    hence ``c_size_t``); the struct is only ever read on Windows.
    """

    _fields_ = (
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_int32),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * _MAX_EXE_CHARS),
    )


def resolve_alias(name: object) -> str | None:
    """The executable basename ``name`` names, or ``None`` when it is not an alias.

    The lookup is the whole authority: casefolded and whitespace-collapsed, then an exact key match
    in :data:`LAUNCHABLE`. A path, an executable name, an alias with arguments, or a non-string is
    not a key and therefore resolves to ``None`` — it can never become a partial match.
    """
    if not isinstance(name, str):
        return None
    return LAUNCHABLE.get(_normalise(name))


async def launch(name: str) -> Observation:
    """Open one allowlisted application, by alias, unless it is already open.

    Args:
        name: An alias from :data:`LAUNCHABLE` — ``"notepad"``/``"bloc de notas"``,
            ``"explorer"``/``"explorador"``, ``"calculator"``/``"calculadora"``, ``"paint"``.
            Matched case-insensitively and without regard to surrounding or repeated whitespace.

    Returns:
        ``Observation(status="ok")`` with ``data["alreadyRunning"]=True`` plus the existing
        ``pid``/``title`` when the app is on screen, or ``data["launched"]=True`` plus the new
        ``pid`` when it was started. A name outside the table is ``status="error"`` whose ``detail``
        lists the aliases and which never reaches :func:`_spawn`; a spawn failure is
        ``status="unavailable"`` (executable not found) or ``status="error"``, never an exception.
    """
    executable = resolve_alias(name)
    if executable is None:
        return _refused(name)

    if executable not in _ALWAYS_START:
        opened = await _already_open(executable)
        if opened is not None:
            pid, title = opened
            return _already_running(executable, pid, title)

    started = time.perf_counter()
    try:
        pid = await asyncio.to_thread(_spawn, executable)
    except FileNotFoundError as exc:
        # The alias is valid but this machine has no such executable: an environment fact, in the
        # same shape the shell layer uses for a missing PowerShell.
        logger.info("the alias map names %s, which this machine does not have", executable)
        return Observation(
            status="unavailable",
            summary=f"{_label(executable)} is not installed",
            detail=redact_text(f"{executable} could not be found ({type(exc).__name__}: {exc})"),
            data={"available": False, "executable": executable},
        )
    except OSError as exc:
        logger.debug("could not start %s", executable, exc_info=True)
        return Observation(
            status="error",
            summary=f"could not open {_label(executable)}",
            detail=redact_text(f"{type(exc).__name__}: {exc}"),
            data={"executable": executable, "durationMs": _elapsed_ms(started)},
        )
    return Observation(
        status="ok",
        summary=f"opened {_label(executable)}",
        detail=(
            f"started {executable} (pid {pid}); read its window with uia.list_windows before "
            "acting on it"
        ),
        data={
            "launched": True,
            "executable": executable,
            "pid": pid,
            "durationMs": _elapsed_ms(started),
        },
    )


# --------------------------------------------------------------------------- the desktop reading


async def _session() -> _Session:
    """Read the desktop once: the running processes and every top-level window.

    The process list answers "is it already running"; the window list supplies the title and tells
    the frontmost window from a hidden one (``uia_windows`` walks the desktop in Z-order, so the
    first match is what the person would see). A failed UIA read is not fatal: the process list
    still suppresses a duplicate, and only the title is missing.
    """
    listed = await uia.uia_windows()
    windows: tuple[WindowInfo, ...] = ()
    if listed.status == "ok":
        raw = listed.data.get("windows", ())
        if isinstance(raw, Sequence) and not isinstance(raw, str):
            windows = tuple(cast(WindowInfo, window) for window in raw)
    return _Session(processes=await asyncio.to_thread(_processes), windows=windows)


async def _already_open(executable: str) -> tuple[int, str] | None:
    """The ``(pid, title)`` of a running ``executable``, or ``None`` when nothing runs it.

    A match on the executable basename is enough to suppress the start — ``status="ok"`` with an
    empty ``title`` when the process owns no titled window — because "already running" is a fact
    about the process, and a second copy is exactly what the person did not ask for. When several
    instances run, the pid that owns the frontmost titled window wins, so the observation names the
    window the person is looking at; otherwise the lowest pid keeps the answer deterministic.
    """
    session = await _session()
    pids = {
        process["pid"]
        for process in session.processes
        if process["exe"].casefold() == executable.casefold()
    }
    if not pids:
        return None
    for window in session.windows:
        title = window["title"].strip()
        if window["pid"] in pids and title:
            return (window["pid"], title)
    return (min(pids), "")


def _already_running(executable: str, pid: int, title: str) -> Observation:
    """The observation for an app that is already open: nothing was started, and it says so.

    The detail is a re-planning instruction, not an apology: the next step for the planner is to
    read the window that already exists. ``title`` is empty only when the process owns no titled
    window, and then the detail says that instead of inventing one. The quoted title is bounded
    (:data:`_MAX_TITLE_CHARS`) so the instruction after it survives :func:`redact_text`'s clip.
    """
    if title:
        window = f"its window {_clip(title, _MAX_TITLE_CHARS)!r} is on screen (pid {pid})"
    else:
        window = f"it is running (pid {pid}) but owns no titled window"
    return Observation(
        status="ok",
        summary=f"{_label(executable)} is already open",
        detail=(
            f"{executable} was already running: {window}; no second copy was started. Use "
            "uia.list_windows / uia.read_tree on the window that is already open."
        ),
        data={"alreadyRunning": True, "executable": executable, "pid": pid, "title": title},
    )


# --------------------------------------------------------------------------- the one spawn


#: ``CREATE_BREAKAWAY_FROM_JOB``: the only flag that makes a child leave the supervisor's Windows
#: job object. The job is created with ``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` as well
#: (``src-tauri/src/sidecar.rs``), and a job that does not allow breakaway refuses this call with
#: ``ERROR_ACCESS_DENIED`` (``PermissionError``).
#:
#: It is used for exactly one thing: an application a task opened must survive a sidecar restart.
#: The job's ``KILL_ON_JOB_CLOSE`` is what makes a restart (or an Allice crash) take the sidecar's
#: tree down, and without this flag it would take the person's document with it — which is what
#: GR-032 measured. Nothing else the sidecar starts asks to leave: the skill sandbox child
#: (``allice_core.skills.sandbox``) is started by its own ``Popen`` without the flag and still dies
#: with its job.
CREATE_BREAKAWAY_FROM_JOB: Final[int] = 0x0100_0000

#: What :func:`_spawn` asks the OS for. ``creationflags`` is a Windows-only argument — any non-zero
#: value raises ``ValueError`` elsewhere — so the flag is requested only where it exists. The app
#: targets Windows; this keeps the module importable (and its tests runnable) on any host.
_SPAWN_FLAGS: Final[int] = CREATE_BREAKAWAY_FROM_JOB if sys.platform == "win32" else 0


def _spawn(executable: str) -> int:
    """Start ``executable`` and return its pid. **The only process creation in this package.**

    Args:
        executable: A value from :data:`LAUNCHABLE` — one bare basename, never a path, never a
            command line, never arguments. :func:`launch` is the only caller and passes it straight
            from the table.

    The argv is a single token, ``shell=False`` is explicit, and the three standard streams go to
    ``DEVNULL`` so the child neither holds the sidecar's pipes open nor prints into a console nobody
    is watching. ``CREATE_NO_WINDOW`` is deliberately not used: these are GUI applications and a
    console flag is meaningless to them.

    **The child leaves the supervisor's job object.** ``CREATE_BREAKAWAY_FROM_JOB`` is what actually
    moves the new process out of it (the job only *permits* it); without that, the job's
    ``KILL_ON_JOB_CLOSE`` would close the person's document whenever the supervisor restarted the
    sidecar. A job that forbids breakaway answers ``ERROR_ACCESS_DENIED``, so the start is retried
    once **without** the flag and the fallback is logged: an app that dies with the sidecar is
    still better than an app that never opens at all.

    Raises:
        FileNotFoundError: the executable is not on this machine. Never retried — the flag is not
            the reason the call failed.
        OSError: Windows refused the start, with or without the flag.
    """
    base: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "shell": False,
    }
    try:
        process = subprocess.Popen([executable], creationflags=_SPAWN_FLAGS, **base)
    except FileNotFoundError:
        raise
    except OSError as exc:
        # Which path ran is part of the contract: the warning says the app was started without the
        # flag, so "it died with the sidecar" is explained by the log instead of looking like a bug.
        logger.warning(
            "the job refused breakaway for %s (%s: %s); started it without "
            "CREATE_BREAKAWAY_FROM_JOB, so it will not survive a sidecar restart",
            executable,
            type(exc).__name__,
            exc,
        )
        process = subprocess.Popen([executable], creationflags=0, **base)
    else:
        logger.debug("started %s (pid %s) with CREATE_BREAKAWAY_FROM_JOB", executable, process.pid)
    return int(process.pid)


# --------------------------------------------------------------------------- the process snapshot


def _processes() -> tuple[ProcessInfo, ...]:
    """Every running process as ``{pid, exe}``, read with the Toolhelp32 snapshot.

    A read, not a start: nothing here creates a process, which keeps :func:`_spawn` the only spawn.
    A host without ``kernel32`` (or a failed snapshot) answers an empty tuple — the launcher then
    starts the application, which is the correct behaviour when the desktop cannot be read.
    """
    kernel = _kernel32()
    if kernel is None:
        return ()
    try:
        return _snapshot(kernel)
    except (AttributeError, OSError, ValueError) as exc:
        # The snapshot only *informs* the duplicate check; a build without the entry points, a
        # refused handle or a layout this host rejects must never stop the launch itself.
        logger.debug("the process snapshot could not be read: %s", exc)
        return ()


def _snapshot(kernel: Any) -> tuple[ProcessInfo, ...]:
    """Walk one Toolhelp32 snapshot and return ``{pid, exe}`` for every entry."""
    # Signatures are set on every call: ``windll`` functions are process-wide objects with default
    # 32-bit integer returns, and a truncated HANDLE would compare wrongly against the sentinel.
    kernel.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    kernel.Process32FirstW.restype = ctypes.c_int32
    kernel.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
    kernel.Process32NextW.restype = ctypes.c_int32
    kernel.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ProcessEntry)]
    kernel.CloseHandle.restype = ctypes.c_int32
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]

    snapshot = kernel.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        logger.debug("the process snapshot could not be opened")
        return ()
    entry = _ProcessEntry()
    entry.dwSize = ctypes.sizeof(_ProcessEntry)
    processes: list[ProcessInfo] = []
    try:
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            processes.append(
                ProcessInfo(pid=int(entry.th32ProcessID), exe=_exe_name(entry.szExeFile))
            )
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return tuple(processes)


def _kernel32() -> Any:
    """``ctypes.windll.kernel32``, or ``None`` where the platform has no ``windll``."""
    windll = getattr(ctypes, "windll", None)
    return None if windll is None else getattr(windll, "kernel32", None)


def _exe_name(raw: object) -> str:
    """The executable name from an ``szExeFile`` field, whatever ``ctypes`` handed back.

    ``ctypes`` converts a ``c_wchar`` array field to ``str`` on CPython, but the conversion is a
    documented convenience rather than a guarantee across builds, and a wrongly stringified array
    would silently break the duplicate check instead of failing. Both shapes are reduced to the
    same name.
    """
    if isinstance(raw, str):
        return raw.split("\x00", 1)[0]
    return str(raw)


# --------------------------------------------------------------------------- the refusal


def _refused(name: object) -> Observation:
    """The refusal for a name outside the table: an ``error`` that lists what is allowed.

    The alias list comes first because :func:`redact_text` clips the detail to 200 characters: the
    model must always see the vocabulary, even when the name it sent was long. The name is quoted
    (bounded) so the model can connect the refusal to what it sent, and the trailing sentence says
    what not to try next — a path, an executable name or an alias with arguments.
    """
    requested = name if isinstance(name, str) else type(name).__name__
    detail = redact_text(
        f"the aliases are: {', '.join(ALLOWED_ALIASES)}. "
        f"{requested.strip()[:_MAX_REQUESTED_CHARS]!r} is not one of them — "
        "names only, never a path or arguments"
    )
    return Observation(
        status="error",
        summary="that application is not on the launch list",
        detail=detail,
        data={"allowed": list(ALLOWED_ALIASES)},
    )


def _normalise(name: str) -> str:
    """The table's key form: every whitespace run collapsed to one space, trimmed, casefolded."""
    return " ".join(name.split()).casefold()


def _clip(text: str, limit: int) -> str:
    """``text`` at most ``limit`` characters, with an ellipsis when something was cut."""
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _label(executable: str) -> str:
    """The panel-friendly name of an executable: its basename without the ``.exe`` suffix."""
    return executable.removesuffix(".exe")


def _elapsed_ms(started: float) -> float:
    """Milliseconds since ``started``, rounded for a JSON-friendly observation."""
    return round((time.perf_counter() - started) * 1000.0, 1)
