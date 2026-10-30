"""The sandboxed skill process: one isolated interpreter, one stdio protocol, one killable tree.

A skill run is a **separate Python process**, never an ``exec`` in the sidecar. That process:

* is started from the **real interpreter**, never from whatever launcher ``sys.executable`` happens
  to be. In a uv-managed venv on Windows ``sys.executable`` is a ~46 KB trampoline that starts the
  base Python as a *child* and waits for it, so the pid ``Popen`` reports belongs to the launcher: a
  job object assigned to it contained neither the interpreter nor anything the skill spawned
  (measured — 1 failed tree-kill in 6 repeats, with live orphans). :func:`interpreter_executable`
  prefers ``sys._base_executable``, the run records the launched path *and* the pid the child
  reports for itself, and :func:`attach_tree` verifies the membership instead of assuming it.
  **Frozen** (a packaged build) there is no interpreter to launch at all — ``sys.executable`` is
  ``allice-core.exe``, so the child is the sibling ``allice-sandbox.exe`` the freeze emits (node
  4.5), a stdlib-only onefile build of :mod:`allice_core.skills._sandbox_entry`. The frozen argv is
  just ``[<allice-sandbox.exe>, <entry>]``: the launcher already *is* the isolated entry, so ``-I
  -S -B`` have nothing left to strip. When that exe is missing the run fails with a named detail
  instead of launching the sidecar — see :data:`MISSING_ENTRY_DETAIL`.
* starts with ``-I -S -B`` so the current directory, ``PYTHONPATH``, user site and the venv's
  ``site-packages`` are all absent — the import path is the standard library (plus the skill's own
  folder, so it can import its helper modules) and nothing else. The entry is launched as a **file
  path**, not ``-m allice_core.skills._sandbox_entry``: ``-m`` would require the package to be
  installed *and* would execute ``allice_core/skills/__init__.py``, whose imports (loader → PyYAML,
  trust → sqlite) are exactly what "the child imports nothing but stdlib" forbids. Running the file
  path is the only form that keeps that promise without editing the package's import surface.
* sees a **sanitized environment** (``SYSTEMROOT``/``WINDIR`` plus a temp dir inside the workspace);
  no ``ALLICE_*`` secret, no ``APPDATA``, no ``PATH``, no ``PYTHONPATH``.
* runs with its **working directory set to a throwaway workspace**, so a relative ``open()`` lands
  somewhere harmless — and the child's write guard refuses a write anywhere that is neither the
  workspace nor a declared folder, so an absolute ``open()`` elsewhere is refused too.
* speaks only the JSON-lines capability RPC on stdin/stdout. The child redirects fd 1 to stderr
  before any skill code runs, so a ``print()`` cannot corrupt a frame; its own ``stdin`` is closed,
  so ``input()`` cannot steal a ``cap.result``.

The parent owns three things the child cannot do itself:

1. **The tool allowlist.** Every ``cap`` request is checked against the set the caller declares
   (the runner derives it from the skill's capabilities and its bound registry). A name outside it
   is a *violation*: the run ends, ``quarantine_recommended`` is true, and the caller (node 2.2)
   writes the quarantine. The sandbox never dispatches: it hands the request to the injected
   ``dispatch`` callable and writes back whatever that callable answers, so gate, audit and event
   order all stay in the runner.
2. **The clock.** The run is bounded by ``skill.timeout_s`` (loaded from ``SKILL.md``) or
   :data:`DEFAULT_TIMEOUT_S`, never an unbounded wait; a timeout is reported as ``timeout``.
3. **The kill.** On timeout, a protocol violation, or any exception, the whole process **tree** is
   terminated through a Windows job object (:class:`ProcessJob`): ``CreateJobObject`` with
   ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``, built from the pid the child reports for itself and
   verified with ``IsProcessInJob`` before the child is allowed to execute skill code.
   ``taskkill /T /F /PID`` runs as well when that verification fails (and off Windows, where the job
   is inert).

**The dry run (node 4.1 c).** ``run(..., dry_run=True)`` launches the same child, with the same
clock, the same write guard and the same kill, and answers every capability request from
:func:`_dry_dispatch` — ``{"dry_run": True}`` — instead of the caller's dispatcher. No gate is
asked, no tool runs, no audit row is written, and the caller's dispatcher is never called (the
substitution happens here, not in the caller, so it cannot be bypassed). The script still executes,
which is the whole point: a generated proposal's syntax error, crash or loop surfaces before a
person is asked to review it, while nothing it asks for can happen.

``allowed_tools`` polices the *dispatcher*, and a dry run has none, so it is not what a dry run
checks. What it checks instead is the script's **vocabulary**: ``tool_catalog`` hands it the live
registry's names, each with the capabilities it needs, and :func:`_check_dry_call` refuses a call
that is not one of them — a capability where a tool belongs (``proc.run`` for ``app.launch``, the
measured defect: an accepted skill quarantined on its first run over a name our own instructions
gave it), or a tool whose capability the skill never declared (which the real run would refuse and
quarantine). Both are ``violation`` verdicts carrying the sentence that names the bad name and the
capabilities the SKILL.md does declare, and neither dispatches anything.

Why there is no suspend/resume dance: the child announces itself with one ``{"type":"ready"}`` frame
carrying its own ``os.getpid()``, then blocks on the host's ``{"type":"start"}`` line before
:func:`runpy.run_path` executes a single line of skill code. The host puts the launched process
*and* the reported interpreter into the job, verifies the membership with ``IsProcessInJob``, and
only then sends ``start``, so nothing can be spawned outside the job by construction — stronger than
``CREATE_SUSPENDED`` + ``NtResumeProcess``, and it keeps asyncio's pipe transport.

The handshake is not made redundant by resolving the executable: it is how the host learns the
interpreter's pid instead of guessing it, it is what keeps every line of skill code behind the job
assignment, and it is the cross-check that caught the launcher in the first place. When
verification fails, ``taskkill /T /F /PID <launched pid>`` runs **as well** — a process the job does
not contain is exactly the tree the job cannot kill. A non-Windows host falls back to
``process.kill()`` for tests.

**The write guard (GR-029).** Before any skill code runs, the child installs a ``sys.addaudithook``
hook that refuses a *write-mode* ``open``/``os.open`` — and the ``os.remove``/``rename``/
``replace``/``mkdir``/``rmdir``/``chmod``/``utime``/``truncate`` plus ``shutil.copyfile`` family —
whose target resolves outside the run's workspace or the skill's ``allowed_paths``, raising
:class:`~allice_core.skills._sandbox_entry.SandboxViolation` with the target and the roots in the
message. Read access stays as it was, everywhere. The hook cannot be uninstalled from Python
(``sys.addaudithook`` appends to an interpreter-level list with no removal API) and every hatch that
could reach below it — ``ctypes``, ``_winapi``, ``subprocess``, a re-imported ``os`` — is gone.

**Honest limit, deliberately not hidden.** All of this is an *in-process* control, not a kernel
security boundary: the import hook and the audit hook both live inside the interpreter they police,
so a script that reaches below the Python layer — a C extension it somehow imports, a debugger
attached to the child — is not fully contained, and a skill still runs with the sidecar user's file
permissions. What is closed is every ordinary route: process creation, the network, the destructive
``os`` surface, and (since GR-029) arbitrary file writes. The real boundary remains the trust
ladder, mandatory review, and the gate that every RPC request passes through in node 2.2.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final, Literal, Protocol, TypeAlias, cast

from allice_core.skills.loader import Skill

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "EXIT_GRACE_S",
    "HANDSHAKE_TIMEOUT_S",
    "CapCall",
    "CapReply",
    "Dispatcher",
    "ProcessJob",
    "Sandbox",
    "SandboxResult",
    "SandboxStatus",
    "attach_tree",
    "interpreter_executable",
]

logger = logging.getLogger(__name__)

#: How long a skill may run when its ``SKILL.md`` does not declare ``timeout_s``. The node's
#: ``skill.timeout_s or 60`` had no field to read; the loader now parses one and this is the
#: documented default for a skill that omits it.
#:
#: **It must outlive the confirmation window** (SP-8 1.4, measured on the installed build). A skill
#: run may stop at the gate and wait for a person, and that wait is part of the same wall clock, so
#: a bound shorter than :data:`~allice_core.control.gate.CONFIRM_TIMEOUT_SECONDS` expires *first*:
#: the dispatch is cancelled, the gate records the request as ``cancelled``, and the panel tells the
#: person "the skill did not finish within 60 s" for a question nobody answered. 120 s is the 90 s
#: window plus 30 s for the action itself once the person has answered (was 60 s, which sat *under*
#: the 90 s timeout; ``tests/skills/test_sandbox_escapes.py`` pins both numbers and the margin).
DEFAULT_TIMEOUT_S: Final = 120.0

#: How long the parent waits for a finished child to exit before killing it.
EXIT_GRACE_S: Final = 2.0

#: Longest protocol line accepted; a longer one is a violation, not a memory exhaustion.
MAX_PROTOCOL_LINE_BYTES: Final = 1024 * 1024

#: How much of the child's stderr the result keeps. Diagnostics are useful; an unbounded buffer is
#: not, and a noisy print loop must not grow the sidecar's memory.
MAX_STDERR_BYTES: Final = 16 * 1024

#: How long the host waits for the child's ``ready`` frame before giving up. The child announces
#: itself right after a stdlib-only bootstrap, so this is generous; it is not part of the skill's
#: own wall clock (which starts when ``start`` is sent).
HANDSHAKE_TIMEOUT_S: Final = 10.0

#: ``subprocess.CREATE_NO_WINDOW`` exists only on Windows; 0 keeps the call valid elsewhere.
_NO_WINDOW: Final = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))

#: The frozen build's sandbox launcher (node 4.5). ``allice-core.spec`` builds it as a onefile exe
#: beside ``allice-core.exe``; the sidecar finds it as a sibling of ``sys.executable``.
SANDBOX_EXE_NAME: Final = "allice-sandbox.exe"

#: The detail a frozen run reports when that exe is not where the build put it. It is named because
#: the alternative is worse than a failure: launching ``allice-core.exe`` would start a *second
#: server*, whose stdout answers this protocol with ``ALICE_PORT=<n>`` and whose silence then ends
#: the run as a timeout that names nothing at all.
MISSING_ENTRY_DETAIL: Final = "this build has no sandbox entry"

SandboxStatus: TypeAlias = Literal["ok", "failed", "timeout", "violation"]


def _frozen() -> bool:
    """Whether this process is a PyInstaller build (its bootloader sets ``sys.frozen``)."""
    return bool(getattr(sys, "frozen", False))


def interpreter_executable() -> str:
    """The interpreter binary to launch: the real one, not a launcher that re-execs it.

    ``sys.executable`` inside a uv-managed venv on this machine is a 46 KB trampoline: it starts the
    base interpreter as a *child* and waits for it. The pid :class:`asyncio.subprocess.Process`
    reports then belongs to the launcher, so a job object built from that pid holds neither the
    interpreter nor anything it spawns — measured as one escaped tree in six repeats, with live
    orphans.

    ``sys._base_executable`` is the base interpreter inside a venv and ``sys.executable`` outside
    one, so preferring it (when the attribute exists and the file is really there) makes the
    launched pid the interpreter's own pid. The child reports its ``os.getpid()`` too, so a launcher
    is caught rather than trusted: :func:`attach_tree` assigns that pid as well.

    **Frozen, the answer is neither.** A packaged build has no base interpreter, and its
    ``sys.executable`` is ``allice-core.exe`` — launching that would start a second server, not a
    sandbox child. The freeze therefore emits ``allice-sandbox.exe`` beside it (node 4.5), and that
    sibling is what this returns. The ``sys.frozen`` check comes **first**, before
    ``sys._base_executable``: a frozen app's reported base executable is the sidecar exe, so the
    development rule would otherwise win and hand back exactly the wrong binary. The path is
    returned without an existence check on purpose — a missing exe must surface as
    :data:`MISSING_ENTRY_DETAIL` in the run's reason, never as a silent fallback to the sidecar.
    """
    if _frozen():
        return str(Path(sys.executable).with_name(SANDBOX_EXE_NAME))
    base: object = getattr(sys, "_base_executable", None)
    if isinstance(base, str) and base and Path(base).is_file():
        return base
    return sys.executable


@dataclass(frozen=True, slots=True)
class CapReply:
    """What the caller's dispatcher answers for one capability request.

    ``denied`` means the gate (or the declared set) refused the call; the child receives
    ``{"denied": true, "reason": ...}`` and :func:`allice_skill.call` raises
    :class:`SkillCallDenied`. ``ok`` false without ``denied`` is an ordinary tool failure.
    """

    ok: bool
    data: Mapping[str, object] = field(default_factory=dict)
    denied: bool = False
    reason: str = ""


class Dispatcher(Protocol):
    """The runner's half of the seam: gate + dispatch one capability request.

    The sandbox calls this **after** it has checked the tool name is in the declared set. It never
    calls :meth:`~allice_core.control.registry.Registry.dispatch` itself, so node 2.2 remains the
    single place the gate, the audit row and the ``task.step`` event are ordered.
    """

    def __call__(self, tool: str, args: Mapping[str, object]) -> Awaitable[CapReply]: ...


@dataclass(frozen=True, slots=True)
class CapCall:
    """One capability request the child made, kept for the run's evidence and the audit."""

    id: str
    tool: str
    args: Mapping[str, object]
    duration_ms: float


@dataclass(frozen=True, slots=True)
class SandboxResult:
    """The outcome of one run, in a shape the runner can turn into a task outcome.

    ``status`` is the four-valued answer the caller branches on: ``ok`` (the script sent ``done``),
    ``failed`` (the script raised or exited without ``done``), ``timeout`` (the clock expired), and
    ``violation`` (unknown message, bad JSON, or a tool outside the declared set). Only the last one
    sets ``quarantine_recommended``; the caller performs the quarantine (node 2.2).

    ``refusals`` is how many times the child raised its own ``SandboxViolation`` — the write guard,
    a stripped ``os`` name, a blocked import — **including the refusals the script caught and
    carried on past**. That count exists because a caught refusal is otherwise invisible: the run
    ends ``ok`` with an empty trail, which reads exactly like a clean run (node 2.2 f).

    ``dry_run`` says whether the calls were answered by the stub instead of the caller's dispatcher
    (node 4.1 c). It is on the result, and not only on the call that asked for it, so a stored
    verdict can never be mistaken for evidence that a real tool ran.
    """

    status: SandboxStatus
    reason: str
    exit_code: int | None
    pid: int | None
    #: The interpreter binary the host launched (:func:`interpreter_executable`), for the audit
    #: trail and for a test that pins "not a launcher".
    executable: str
    #: The pid the child reported for itself. Equal to ``pid`` when the launch went straight to the
    #: interpreter; different means a launcher sat in between, and it is this pid the job must hold.
    interpreter_pid: int | None
    timed_out: bool
    quarantine_recommended: bool
    tree_kill: bool
    duration_ms: float
    calls: tuple[CapCall, ...]
    stderr_tail: str
    #: Refusals the child raised on its own (caught or not), read from its terminal frame.
    refusals: int = 0
    #: Whether every capability request was answered by the dry-run stub rather than dispatched.
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        """Whether the script finished cleanly (``status == "ok"``)."""
        return self.status == "ok"


class ProcessJob:
    """A kill-on-close Windows job object; the whole tree dies when the handle is closed.

    ``KILL_ON_JOB_CLOSE`` is the point: a grandchild that a (future, permitted) tool started cannot
    outlive the run, and a sidecar crash closes the handle for us. On Windows 8+ assigning a process
    that is already inside a job nests it legally (R-009), so this works even when the app itself is
    in the shell's job. On other platforms this is an inert object and the caller falls back to
    ``process.kill()``.
    """

    def __init__(self) -> None:
        self._handle: object | None = None
        self._assigned = False
        if sys.platform != "win32":
            return
        try:
            import win32job

            handle = win32job.CreateJobObject(None, "")
            info = win32job.QueryInformationJobObject(
                handle, win32job.JobObjectExtendedLimitInformation
            )
            limits = info["BasicLimitInformation"]
            limits["LimitFlags"] = int(limits["LimitFlags"]) | int(
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(
                handle, win32job.JobObjectExtendedLimitInformation, info
            )
        except Exception as exc:  # pywin32 missing/broken must not stop the sidecar
            logger.warning("a job object could not be created; falling back to taskkill: %s", exc)
            return
        self._handle = handle

    @property
    def assigned(self) -> bool:
        """Whether this process was actually put in the job (the evidence behind ``tree_kill``)."""
        return self._assigned

    def assign(self, pid: int) -> bool:
        """Put ``pid`` in the job and verify it is a member. Returns whether it is.

        Must be called **before** the process can spawn anything (the ``ready``/``start`` handshake
        guarantees that). A process already in a job is nested on Windows 8+, which is legal.

        The return value is the *verified* answer, not "the API call did not raise": assignment
        succeeds for a launcher whose child — the interpreter that actually runs the skill — is not
        in the job at all, which is the measured defect this check exists to catch.
        """
        if self._handle is None:
            return False
        try:
            import win32api
            import win32con
            import win32job

            access = (
                win32con.PROCESS_SET_QUOTA
                | win32con.PROCESS_TERMINATE
                | win32con.PROCESS_QUERY_LIMITED_INFORMATION
            )
            process = win32api.OpenProcess(access, False, pid)
            try:
                win32job.AssignProcessToJobObject(self._handle, process)
                inside = bool(win32job.IsProcessInJob(process, self._handle))
            finally:
                win32api.CloseHandle(process)
        except Exception as exc:
            logger.warning("pid %s could not be put in a job object: %s", pid, exc)
            return False
        if not inside:
            logger.warning("pid %s was not reported as a member of the job object", pid)
            return False
        self._assigned = True
        return True

    def contains(self, pid: int) -> bool:
        """Whether ``pid`` is a member of this job right now (the membership evidence)."""
        if self._handle is None:
            return False
        try:
            import win32api
            import win32con
            import win32job

            process = win32api.OpenProcess(
                win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            try:
                return bool(win32job.IsProcessInJob(process, self._handle))
            finally:
                win32api.CloseHandle(process)
        except Exception as exc:
            logger.warning("the job membership of pid %s could not be read: %s", pid, exc)
            return False

    def terminate(self) -> None:
        """Kill every process currently in the job (no-op when the job was never created)."""
        if self._handle is None:
            return
        try:
            import win32job

            win32job.TerminateJobObject(self._handle, 1)
        except Exception as exc:  # pragma: no cover - the fallback kill still runs
            logger.warning("the job object could not be terminated: %s", exc)

    def close(self) -> None:
        """Release the handle; ``KILL_ON_JOB_CLOSE`` kills anything still inside. Idempotent."""
        handle, self._handle = self._handle, None
        self._assigned = False
        if handle is None:
            return
        try:
            import win32api

            win32api.CloseHandle(handle)
        except Exception as exc:  # pragma: no cover - closing must not mask a run's result
            logger.warning("the job object handle could not be closed: %s", exc)


def attach_tree(job: ProcessJob, *, launched_pid: int, interpreter_pid: int | None) -> bool:
    """Put the launched process and the reported interpreter in ``job``, then verify the membership.

    Args:
        job: The run's job object (inert off Windows, where it verifies nothing and returns false).
        launched_pid: The pid the host's ``Process`` object reported — what it actually started.
        interpreter_pid: The pid the child reported for itself, which is the process skill code runs
            in and may differ from ``launched_pid`` when a launcher sat in between.

    Returns:
        Whether the interpreter is *verified* to be a member — the value ``tree_kill`` records. A
        false answer is not silently accepted: :func:`_stop` then also runs the ``taskkill /T /F``
        fallback, because a process outside the job is precisely what the job cannot kill.
    """
    job.assign(launched_pid)
    if interpreter_pid is not None and interpreter_pid != launched_pid:
        job.assign(interpreter_pid)
    target = launched_pid if interpreter_pid is None else interpreter_pid
    if job.contains(target):
        return True
    logger.warning(
        "the sandbox process %s is not a member of the job object; the tree kill falls back to "
        "taskkill",
        target,
    )
    return False


class _ProtocolViolation(Exception):
    """The child broke the protocol; the run ends and the caller is told to quarantine."""


class _ChannelClosed(Exception):
    """The child disappeared while the host was answering it (a failure, not a violation)."""


class Sandbox:
    """Runs one skill entry in an isolated child and answers its capability requests.

    The object is reusable; each :meth:`run` gets its own workspace, job object and child. It holds
    no gate, no registry and no audit log — those arrive as the ``dispatch`` callable, which is what
    keeps node 2.2 the only writer of control outcomes.
    """

    def __init__(self, *, python: str | None = None, entry_module: Path | None = None) -> None:
        self._python = python or interpreter_executable()
        self._entry_module = entry_module or Path(__file__).with_name("_sandbox_entry.py")

    @property
    def executable(self) -> str:
        """The interpreter binary this sandbox launches (a test pins that it is not a launcher)."""
        return self._python

    def command(self, entry: Path) -> list[str]:
        """The exact argv used to launch the child (public so tests and logs can pin it).

        Frozen, the onefile ``allice-sandbox.exe`` *is* the entry: it runs ``_sandbox_entry.py`` as
        ``__main__`` from its own archive, so there is no interpreter flag to pass and no ``.py``
        path to name. In development the argv is byte-identical to what node 2.1 pinned — one test
        asserts both shapes so a change to either cannot pass unnoticed.
        """
        if _frozen():
            return [self._python, str(entry)]
        return [
            self._python,
            "-I",
            "-S",
            "-B",
            "-X",
            "utf8",
            str(self._entry_module),
            str(entry),
        ]

    async def run(
        self,
        skill: Skill,
        *,
        allowed_tools: Collection[str],
        dispatch: Dispatcher,
        timeout_s: float | None = None,
        workspace: Path | None = None,
        allowed_paths: Collection[Path] = (),
        dry_run: bool = False,
        tool_catalog: Mapping[str, Collection[str]] | None = None,
    ) -> SandboxResult:
        """Run ``skill.entry`` once and return what happened.

        Args:
            skill: The loaded skill; ``entry`` must exist and ``timeout_s`` is the skill's bound.
            allowed_tools: Tool *names* the caller is willing to serve (not capabilities — the
                runner maps capability → tool through its registry). A name outside this set is a
                protocol violation. Not consulted in a dry run (see ``dry_run``).
            dispatch: The caller's gate + dispatch step. The sandbox never performs it itself.
            timeout_s: Overrides the skill's declared bound (tests use a short one).
            workspace: Where the child runs. When omitted a temp folder is created and removed;
                when supplied the caller owns it (which is how a test inspects a heartbeat).
            allowed_paths: Folders the skill declared in ``allowed_paths``. They are sent to the
                child, whose audit hook allows writes there (and inside the workspace) and refuses
                them everywhere else. Empty means "the workspace only".
            dry_run: Execute the child with every capability request answered by an internal stub
                (``{"dry_run": True}``) instead of ``dispatch`` — no gate, no tool, no audit row,
                and the caller's dispatcher is never called (node 4.1 c). The child still runs, the
                write guard is still installed and the clock still applies, which is the point: a
                syntax error, a crash or a loop in a generated script surfaces without the script
                being able to do anything. ``allowed_tools`` is deliberately **not** enforced here:
                it exists to police a dispatcher, and in a dry run there is none. The real run
                (node 2.2) enforces it, and the declaration is what a person reviews.
            tool_catalog: In a dry run, the tool names the script may call, each mapped to the
                capabilities that tool needs, read off the live registry. A call to a name outside
                it (a capability such as ``proc.run`` where the tool is ``app.launch``) or to a tool
                whose capabilities the skill did not declare ends the run as ``violation`` with a
                sentence naming the bad name and the declared capabilities — before the stub
                answers, and without dispatching anything. ``None`` (the default) skips the check,
                and it is ignored in a real run, whose allowlist is ``allowed_tools``.

        Raises:
            ValueError: ``timeout_s`` is zero or negative — a programming error, not a skill's.
        """
        if timeout_s is not None and timeout_s <= 0:
            raise ValueError("timeout_s must be greater than zero")
        if skill.entry is None:
            return _failed(
                "this skill has no entry script; it is instructions-only", executable=self._python
            )
        if not skill.entry.is_file():
            return _failed(
                f"the skill's entry {skill.entry} does not exist", executable=self._python
            )

        effective_timeout = (
            timeout_s
            if timeout_s is not None
            else skill.timeout_s
            if skill.timeout_s is not None
            else DEFAULT_TIMEOUT_S
        )

        created = workspace is None
        workspace_path = (
            Path(tempfile.mkdtemp(prefix="allice-skill-"))
            if workspace is None
            else Path(workspace)
        )
        workspace_path = workspace_path.resolve()
        workspace_path.mkdir(parents=True, exist_ok=True)
        # Resolved here so the child compares canonical folders: a junction inside a declared folder
        # would otherwise let "inside" mean "inside the link, outside the root".
        allowed_roots = tuple(dict.fromkeys(Path(path).resolve() for path in allowed_paths))

        job = ProcessJob()
        process: asyncio.subprocess.Process | None = None
        stderr_task: asyncio.Task[str] | None = None
        calls: list[CapCall] = []
        status: SandboxStatus = "failed"
        reason = ""
        quarantine = False
        timed_out = False
        tree_kill = False
        refusals = 0
        interpreter_pid: int | None = None
        started = time.perf_counter()
        spawn_kwargs: dict[str, Any] = {}
        if sys.platform == "win32":
            spawn_kwargs["creationflags"] = _NO_WINDOW

        try:
            try:
                process = await asyncio.create_subprocess_exec(
                    *self.command(skill.entry),
                    cwd=str(workspace_path),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=_sanitized_env(workspace_path),
                    limit=MAX_PROTOCOL_LINE_BYTES,
                    **spawn_kwargs,
                )
            except OSError as exc:
                if _frozen():
                    # Never fall back to `sys.executable`: that is the sidecar, and starting it
                    # would answer this protocol with `ALICE_PORT=<n>` and time out naming nothing.
                    return _failed(
                        f"{MISSING_ENTRY_DETAIL}: {self._python} could not be started ({exc})",
                        executable=self._python,
                    )
                return _failed(
                    f"the sandbox process could not start: {exc}", executable=self._python
                )

            stderr_task = asyncio.create_task(_drain(process.stderr))

            try:
                # The child reports its own pid, then blocks on ``start``: the job is built from the
                # interpreter's pid (not a launcher's) and is verified before any skill code runs.
                interpreter_pid = await _await_ready(process)
                if interpreter_pid != process.pid:
                    logger.warning(
                        "the sandbox child reports interpreter pid %s but the host started pid %s; "
                        "a launcher is in the way",
                        interpreter_pid,
                        process.pid,
                    )
                tree_kill = attach_tree(
                    job, launched_pid=process.pid, interpreter_pid=interpreter_pid
                )
                await _send(process, _start_frame(workspace_path, allowed_roots))
                async with asyncio.timeout(effective_timeout):
                    status, reason, quarantine, refusals = await self._serve(
                        process,
                        _dry_dispatch if dry_run else dispatch,
                        None if dry_run else frozenset(allowed_tools),
                        calls,
                        catalog=tool_catalog if dry_run else None,
                        declared=frozenset(str(capability) for capability in skill.capabilities),
                    )
            except TimeoutError:
                timed_out = True
                status = "timeout"
                reason = f"the skill did not finish within {effective_timeout:g} s"
            except _ProtocolViolation as exc:
                status = "violation"
                quarantine = True
                reason = str(exc)
            except _ChannelClosed as exc:
                status = "failed"
                reason = str(exc)
        finally:
            if process is not None:
                await _stop(
                    process,
                    job,
                    immediate=timed_out or status == "violation",
                    tree_kill=tree_kill,
                )
            job.close()
            stderr_tail = await _finish(stderr_task)
            if created:
                shutil.rmtree(workspace_path, ignore_errors=True)

        duration_ms = round((time.perf_counter() - started) * 1000.0, 1)
        return SandboxResult(
            status=status,
            reason=reason,
            exit_code=None if process is None else process.returncode,
            pid=None if process is None else process.pid,
            executable=self._python,
            interpreter_pid=interpreter_pid,
            timed_out=timed_out,
            quarantine_recommended=quarantine,
            tree_kill=tree_kill,
            duration_ms=duration_ms,
            calls=tuple(calls),
            stderr_tail=stderr_tail,
            refusals=refusals,
            dry_run=dry_run,
        )

    async def _serve(
        self,
        process: asyncio.subprocess.Process,
        dispatch: Dispatcher,
        allowed_tools: frozenset[str] | None,
        calls: list[CapCall],
        *,
        catalog: Mapping[str, Collection[str]] | None = None,
        declared: Collection[str] = (),
    ) -> tuple[SandboxStatus, str, bool, int]:
        """Read the child's frames until ``done``, ``error`` or EOF; answer each ``cap``.

        Returns the status, the reason, whether quarantine is recommended, and how many refusals the
        child reported in its terminal frame (its own ``SandboxViolation`` count, which is the only
        trace a script that *caught* a refusal leaves behind).

        ``allowed_tools`` is ``None`` in a dry run: there is no dispatcher to police. ``catalog`` is
        the other half of that sentence — the dry run's own vocabulary check, with ``declared`` as
        the set it compares against — and it is ``None`` in a real run.
        """
        if process.stdin is None:  # pragma: no cover - stdin is a pipe by construction
            raise _ChannelClosed("the sandbox child has no stdio pipes")

        while True:
            message = await _read_frame(process)
            if message is None:
                return (
                    "failed",
                    "the child closed the protocol stream without finishing",
                    False,
                    0,
                )

            refusals = _count(message.get("refusals"))
            kind = message.get("type")
            if kind == "done":
                return "ok", "", False, refusals
            if kind == "error":
                detail = _text(message.get("message")) or "the skill failed without a message"
                if message.get("blocked") is True:
                    return "violation", detail, True, refusals
                return "failed", detail, False, refusals
            if kind != "cap":
                raise _ProtocolViolation(f"the child sent an unknown message type {kind!r}")

            request_id = message.get("id")
            tool = message.get("tool")
            args = message.get("args", {})
            if not isinstance(request_id, str) or not request_id:
                raise _ProtocolViolation("a capability request carried no string 'id'")
            if not isinstance(tool, str) or not tool:
                raise _ProtocolViolation("a capability request carried no string 'tool'")
            if not isinstance(args, dict) or not all(isinstance(key, str) for key in args):
                raise _ProtocolViolation(
                    f"the capability request for {tool!r} carried 'args' that are not an object"
                )
            if catalog is not None:
                _check_dry_call(tool, catalog=catalog, declared=declared)
            if allowed_tools is not None and tool not in allowed_tools:
                raise _ProtocolViolation(
                    f"the skill asked for {tool!r}, which is not in the tools it declared "
                    f"({', '.join(sorted(allowed_tools)) or 'none'})"
                )

            call_started = time.perf_counter()
            reply = await _dispatch(dispatch, tool, cast(Mapping[str, object], args))
            calls.append(
                CapCall(
                    id=request_id,
                    tool=tool,
                    args=cast(Mapping[str, object], args),
                    duration_ms=round((time.perf_counter() - call_started) * 1000.0, 1),
                )
            )
            await _send(process, _reply_frame(request_id, reply))


# ---------------------------------------------------------------- protocol plumbing


async def _read_frame(process: asyncio.subprocess.Process) -> dict[str, object] | None:
    """Read one JSON-object frame from the child; ``None`` at EOF.

    Raises:
        _ProtocolViolation: an oversized line, a line that is not UTF-8 JSON, or a JSON value that
            is not an object. All three are the child misbehaving, never the host.
    """
    if process.stdout is None:  # pragma: no cover - stdout is a pipe by construction
        raise _ChannelClosed("the sandbox child has no stdout pipe")
    try:
        line = await process.stdout.readline()
    except ValueError as exc:
        raise _ProtocolViolation(
            f"a protocol line exceeded {MAX_PROTOCOL_LINE_BYTES} bytes"
        ) from exc
    if not line:
        return None
    if len(line) > MAX_PROTOCOL_LINE_BYTES:  # pragma: no cover - readline enforces it
        raise _ProtocolViolation(f"a protocol line exceeded {MAX_PROTOCOL_LINE_BYTES} bytes")
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _ProtocolViolation(
            f"the child sent a line that is not UTF-8 JSON: {len(line)} bytes"
        ) from exc
    if not isinstance(message, dict):
        raise _ProtocolViolation("the child sent a JSON value that is not an object")
    return message


async def _await_ready(process: asyncio.subprocess.Process) -> int:
    """Read the child's ``ready`` frame and return the interpreter pid it reports for itself.

    Raises:
        _ChannelClosed: the child never announced itself (it exited, or took too long).
        _ProtocolViolation: the first frame was not a well-formed ``ready``.
    """
    try:
        async with asyncio.timeout(HANDSHAKE_TIMEOUT_S):
            message = await _read_frame(process)
    except TimeoutError as exc:
        raise _ChannelClosed(
            f"the sandbox child did not announce its interpreter within {HANDSHAKE_TIMEOUT_S:g} s"
        ) from exc
    if message is None:
        raise _ChannelClosed("the sandbox child exited before announcing its interpreter")
    if message.get("type") != "ready":
        raise _ProtocolViolation(
            f"the child sent {message.get('type')!r} before the start handshake"
        )
    pid = message.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise _ProtocolViolation("the child's ready frame carried no positive integer 'pid'")
    return pid


def _start_frame(workspace: Path, allowed_roots: Collection[Path]) -> bytes:
    """The ``start`` frame: it carries the roots the child's write guard has to enforce.

    The workspace travels in the frame instead of being taken from the child's ``os.getcwd()``: a
    script that calls ``os.chdir`` before writing would otherwise move the boundary with it.
    """
    payload: dict[str, object] = {
        "type": "start",
        "workspace": str(workspace),
        "allowedPaths": [str(root) for root in allowed_roots],
    }
    return json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n"


def _reply_frame(request_id: str, reply: CapReply) -> bytes:
    """One ``cap.result`` frame, serialized so a non-JSON value cannot break the channel."""
    payload: dict[str, object] = {
        "type": "cap.result",
        "id": request_id,
        "ok": bool(reply.ok),
        "data": dict(reply.data),
        "denied": bool(reply.denied),
        "reason": reply.reason,
    }
    return json.dumps(payload, default=str, separators=(",", ":")).encode("utf-8") + b"\n"


async def _send(process: asyncio.subprocess.Process, frame: bytes) -> None:
    """Write one frame to the child's stdin; a closed pipe is a dead child, not a violation."""
    if process.stdin is None:  # pragma: no cover - stdin is a pipe by construction
        raise _ChannelClosed("the sandbox child has no stdin")
    try:
        process.stdin.write(frame)
        await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError, OSError) as exc:
        raise _ChannelClosed(
            f"the child closed its input before the host could answer: {exc}"
        ) from exc


async def _dispatch(
    dispatch: Dispatcher, tool: str, args: Mapping[str, object]
) -> CapReply:
    """Call the caller's gate+dispatch step; its exceptions become a failed reply, never a crash."""
    try:
        reply = await dispatch(tool, args)
    except Exception as exc:  # a dispatcher bug is data the skill can report, not a sidecar crash
        logger.warning("the skill dispatcher failed for %s", tool, exc_info=True)
        return CapReply(ok=False, reason=f"{type(exc).__name__}: {exc}")
    if not isinstance(cast(object, reply), CapReply):  # the protocol is typed; fail safe anyway
        return CapReply(ok=False, reason=f"the dispatcher returned {type(reply).__name__}")
    return reply


def _check_dry_call(
    tool: str, *, catalog: Mapping[str, Collection[str]], declared: Collection[str]
) -> None:
    """Refuse a dry-run call no declared capability can serve — before the stub answers it.

    This is the check the measured defect asked for. A generated script called ``proc.run`` because
    the prompt listed *capabilities*: ``proc.run`` is the capability of the ``app.launch`` tool, so
    the accepted skill asked for a tool it had not declared and quarantined itself on its first run.
    The dry run had answered every name, because it had nothing to compare against. Now it does:

    * a name no tool carries is refused with the tools the declared capabilities *do* allow — and,
      when the name is itself one of the declared capabilities, the sentence says so, because that
      is the exact confusion being corrected;
    * a tool whose capabilities the SKILL.md does not declare is refused with the missing capability
      named, which is the same refusal the real run would give — after a person had accepted it.

    Both are :class:`_ProtocolViolation`, so the run stops and the verdict is ``violation`` with the
    sentence in ``reason`` (the card and ``proposal.json`` carry it). Nothing is dispatched: the
    check sits where the stub would have been asked.
    """
    required = catalog.get(tool)
    if required is None:
        allowed = _names([name for name, caps in catalog.items() if set(caps) <= set(declared)])
        if tool in declared:
            raise _ProtocolViolation(
                f"the dry run refused the call to {tool!r}: that is a capability, not a tool. The "
                f"declared capabilities ({_names(declared)}) are served by these tools: {allowed}. "
                "allice_skill.call() takes a tool name."
            )
        raise _ProtocolViolation(
            f"the dry run refused the call to {tool!r}: no tool has that name. The declared "
            f"capabilities ({_names(declared)}) are served by these tools: {allowed}. "
            "allice_skill.call() takes a tool name, not a capability."
        )
    missing = sorted(set(required) - set(declared))
    if missing:
        raise _ProtocolViolation(
            f"the dry run refused the call to {tool!r}: it needs {_names(required)}, but the skill "
            f"declares {_names(declared)}. Add {_names(missing)} to 'capabilities' in SKILL.md, or "
            f"stop calling {tool!r}."
        )


def _names(names: Collection[str]) -> str:
    """``a, b`` (sorted) or ``none`` — for a sentence that has to read as English."""
    ordered = sorted(str(name) for name in names)
    return ", ".join(ordered) if ordered else "none"


async def _dry_dispatch(tool: str, args: Mapping[str, object]) -> CapReply:
    """The dry run's dispatcher: answer a capability request without a gate, a tool or an audit row.

    Node 4.1 (c). It exists **inside the sandbox** rather than as a stub the proposer passes for one
    reason: "a dry run cannot reach a real tool" then holds by construction, whatever a caller hands
    in. The shape is the contract — ``{"dry_run": True}`` — so a generated script can tell a stub
    from a real answer, and a script that insists on real data fails the dry run instead of
    pretending it ran.

    Deliberately silent in the audit trail: a dry run is not an action, so it must not leave a row
    that a person later reads as one.
    """
    logger.debug("dry run: %s(%s) answered without dispatching", tool, sorted(args))
    return CapReply(ok=True, data={"dry_run": True})


async def _drain(stream: asyncio.StreamReader | None) -> str:
    """Read the child's stderr to EOF, keeping only the tail."""
    if stream is None:  # pragma: no cover - stderr is a pipe by construction
        return ""
    tail = bytearray()
    while True:
        chunk = await stream.read(4096)
        if not chunk:
            break
        tail.extend(chunk)
        if len(tail) > MAX_STDERR_BYTES:
            del tail[: len(tail) - MAX_STDERR_BYTES]
    return tail.decode("utf-8", errors="replace")


async def _finish(stderr_task: asyncio.Task[str] | None) -> str:
    """Collect the stderr tail once the child is gone (bounded, so a stuck pipe cannot hang it)."""
    if stderr_task is None:
        return ""
    try:
        return await asyncio.wait_for(stderr_task, 5.0)
    except TimeoutError:  # pragma: no cover - the pipe is closed when the process dies
        stderr_task.cancel()
        await asyncio.gather(stderr_task, return_exceptions=True)
        return ""


async def _stop(
    process: asyncio.subprocess.Process, job: ProcessJob, *, immediate: bool, tree_kill: bool
) -> None:
    """Make sure the child and its tree are gone, then reap it.

    ``immediate`` is used for timeout and violation, where waiting another couple of seconds is
    exactly what the run must not do. A finished child gets :data:`EXIT_GRACE_S` to exit on its own.

    Both kill mechanisms are used when the membership check did not confirm the tree: the job dies
    with ``TerminateJobObject``, and ``taskkill /T /F /PID`` catches the interpreter the job does
    not hold (the launcher case). A confirmed member needs only the job.
    """
    if process.returncode is None and not immediate:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), EXIT_GRACE_S)
    if process.returncode is None:
        if job.assigned:
            job.terminate()
        if not tree_kill:
            _taskkill_tree(process.pid)
        try:
            await asyncio.wait_for(process.wait(), 5.0)
        except TimeoutError:
            process.kill()
            await process.wait()


def _taskkill_tree(pid: int) -> None:
    """Fallback tree kill when the job object was never assigned (or off Windows)."""
    if sys.platform != "win32":  # pragma: no cover - POSIX tests use process.kill()
        return
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
            creationflags=_NO_WINDOW,
            check=False,
        )
    except OSError as exc:  # pragma: no cover - taskkill ships with Windows
        logger.warning("taskkill could not be run for pid %s: %s", pid, exc)


def _sanitized_env(workspace: Path) -> dict[str, str]:
    """The child's whole environment: Windows boot paths, a temp dir, and no secrets.

    ``PATH`` is deliberately absent — nothing in the child may look an executable up — and so is
    every ``ALLICE_*``/``APPDATA`` value. ``TEMP``/``TMP`` point inside the workspace so a library
    that wants scratch space writes where the run can be cleaned up.
    """
    temp = str(workspace)
    env = {
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", r"C:\Windows"),
        "WINDIR": os.environ.get("WINDIR", r"C:\Windows"),
        "TEMP": temp,
        "TMP": temp,
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONSAFEPATH": "1",
    }
    return env


def _failed(reason: str, *, executable: str = "") -> SandboxResult:
    """A run that never got as far as a child process (no entry, missing file)."""
    return SandboxResult(
        status="failed",
        reason=reason,
        exit_code=None,
        pid=None,
        executable=executable,
        interpreter_pid=None,
        timed_out=False,
        quarantine_recommended=False,
        tree_kill=False,
        duration_ms=0.0,
        calls=(),
        stderr_tail="",
    )


def _text(value: object) -> str:
    """Narrow a child-supplied JSON value to text without leaking a repr into a sentence."""
    return value if isinstance(value, str) else ""


def _count(value: object) -> int:
    """A non-negative integer from a child frame; anything else reads as zero.

    The refusal count is evidence, so it is never invented: a frame that omits it (an old child, a
    hand-written one) contributes nothing rather than a guess.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0
