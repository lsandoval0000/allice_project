"""Node 1.3's contract: an app a task launched outlives the sidecar, and nothing else does.

The supervisor puts the sidecar in a Windows job object with ``KILL_ON_JOB_CLOSE``, so a restart —
or an Allice crash — takes the sidecar's whole tree down. That is what we want for the sidecar's own
processes, and it is what killed the Notepad a task had opened in GR-032: the document went with the
supervisor, not just the task. Two halves make the difference, and this module pins both:

* ``src-tauri/src/sidecar.rs`` creates the job with ``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` as well as
  ``KILL_ON_JOB_CLOSE`` — asserted from Rust, in
  ``sidecar::job::tests::the_job_limits_are_kill_on_close_plus_explicit_breakaway``;
* :func:`allice_core.control.apps._spawn` passes ``CREATE_BREAKAWAY_FROM_JOB``, and degrades to a
  plain start when the job refuses, because a job without ``BREAKAWAY_OK`` answers
  ``ERROR_ACCESS_DENIED`` and an app that never opens is worse than one that dies with the sidecar.

The flag half is a spy on ``subprocess.Popen``: nothing here starts a process to prove it. The
survival half is real, and deliberately so — a holder interpreter builds the same job, puts itself
in it, starts one child that asks to leave and one that does not, then exits. The job's handle
closes with it, the child that asked survives, the other does not. That is the OS mechanism the live
proof (node 1.3 (c)) exercises through the app, proven here without the app.

The control is the skill sandbox: its child is started by ``allice_core.skills.sandbox`` (a
different ``Popen``) with no breakaway flag, so it is still a member of its own job and still dies
with it —
``tests/skills/test_sandbox_escapes.py::test_the_job_object_kills_a_real_parent_and_grandchild_tree``.
Nothing in this module changes that path.
"""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

import pytest

from allice_core.control import apps

#: Job objects and ``creationflags`` are Windows mechanisms; the rest of the module is portable.
WINDOWS_ONLY: Final = pytest.mark.skipif(
    sys.platform != "win32", reason="job objects are the mechanism under test"
)

#: ``subprocess.CREATE_NO_WINDOW`` exists only on Windows; 0 keeps the calls valid elsewhere.
_NO_WINDOW: Final = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


# ---------------------------------------------------------------- the flag ``_spawn`` passes


class _FakeProcess:
    """The one attribute :func:`apps._spawn` reads from ``Popen``'s answer."""

    def __init__(self, pid: int) -> None:
        self.pid = pid


class _PopenSpy:
    """Records every ``Popen`` call; raises the queued failures first, then answers a pid."""

    def __init__(self, *, failures: Sequence[BaseException] = (), pid: int = 4242) -> None:
        self.calls: list[dict[str, Any]] = []
        self._failures = list(failures)
        self._pid = pid

    def __call__(self, argv: Sequence[str], **kwargs: Any) -> _FakeProcess:
        self.calls.append({"argv": list(argv), **kwargs})
        if self._failures:
            raise self._failures.pop(0)
        return _FakeProcess(self._pid)


@pytest.fixture
def spy_popen(monkeypatch: pytest.MonkeyPatch) -> Callable[..., _PopenSpy]:
    """Install a ``Popen`` spy on the module :func:`apps._spawn` calls and return its factory.

    ``apps`` holds one reference to the ``subprocess`` module, so patching that module's ``Popen``
    is what the seam sees; ``monkeypatch`` puts it back after the test.
    """

    def install(*, failures: Sequence[BaseException] = (), pid: int = 4242) -> _PopenSpy:
        spy = _PopenSpy(failures=failures, pid=pid)
        monkeypatch.setattr(subprocess, "Popen", spy)
        return spy

    return install


def test_the_breakaway_flag_is_the_documented_creation_flag() -> None:
    """``CREATE_BREAKAWAY_FROM_JOB`` is 0x01000000; a typo here would be a silent no-op."""
    assert apps.CREATE_BREAKAWAY_FROM_JOB == 0x0100_0000


@WINDOWS_ONLY
def test_spawn_asks_the_os_to_leave_the_job(spy_popen: Callable[..., _PopenSpy]) -> None:
    """1.3 (b): the one spawn seam passes ``creationflags=CREATE_BREAKAWAY_FROM_JOB``."""
    spy = spy_popen(pid=4321)

    assert apps._spawn("notepad.exe") == 4321

    assert len(spy.calls) == 1, "a start that works must not be attempted twice"
    call = spy.calls[0]
    assert call["argv"] == ["notepad.exe"], "the argv contract is one bare basename, unchanged"
    assert call["creationflags"] == apps.CREATE_BREAKAWAY_FROM_JOB
    # The stdio/shell contract of the seam is untouched by the new flag.
    assert call["shell"] is False
    assert call["stdin"] is subprocess.DEVNULL
    assert call["stdout"] is subprocess.DEVNULL
    assert call["stderr"] is subprocess.DEVNULL
    assert call["close_fds"] is True


@pytest.mark.parametrize(
    "refusal",
    [
        pytest.param(PermissionError(13, "Access is denied"), id="permission-error"),
        pytest.param(OSError(22, "the job forbids breakaway"), id="plain-oserror"),
    ],
)
def test_a_refused_breakaway_is_retried_once_without_the_flag(
    spy_popen: Callable[..., _PopenSpy],
    caplog: pytest.LogCaptureFixture,
    refusal: OSError,
) -> None:
    """1.3 (b): a refusal degrades to ``creationflags=0`` and says which path ran."""
    spy = spy_popen(failures=[refusal], pid=5150)

    with caplog.at_level(logging.WARNING, logger=apps.logger.name):
        assert apps._spawn("notepad.exe") == 5150

    assert [call["creationflags"] for call in spy.calls] == [apps._SPAWN_FLAGS, 0]
    assert spy.calls[1]["argv"] == ["notepad.exe"], "the retry starts the same single token"
    assert spy.calls[1]["shell"] is False
    # The path that ran is recorded, so "it died with the sidecar" is explained, not a mystery.
    assert "refused breakaway for notepad.exe" in caplog.text
    assert type(refusal).__name__ in caplog.text
    assert "will not survive a sidecar restart" in caplog.text


def test_a_missing_executable_is_not_retried(spy_popen: Callable[..., _PopenSpy]) -> None:
    """``FileNotFoundError`` is an environment fact, not a refusal: no second attempt."""
    spy = spy_popen(failures=[FileNotFoundError(2, "The system cannot find the file specified")])

    with pytest.raises(FileNotFoundError):
        apps._spawn("notepad.exe")

    assert len(spy.calls) == 1


# ---------------------------------------------------------------- the mechanism, on real processes

#: The holder: build the job the supervisor builds, put itself in it, then start one child that
#: asks to leave and — in ``breakaway`` mode — one that does not. Exiting closes the handle, which
#: is what ``KILL_ON_JOB_CLOSE`` reacts to, exactly like the sidecar losing its supervisor.
#:
#: ``mode`` is the scenario: ``breakaway`` proves both halves (escapee alive, ordinary child dead);
#: ``refused`` proves a job *without* ``BREAKAWAY_OK`` rejects the flagged spawn, which is the
#: degradation :func:`apps._spawn` has to survive.
_HOLDER: Final = """
import json
import subprocess
import sys

import win32api
import win32con
import win32job

BREAKAWAY = 0x01000000
SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]
#: The children must not inherit this process's pipes: a sleeping child holding stdout open would
#: keep ``subprocess.run`` reading long after the holder has exited.
STREAMS = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
mode, report_path = sys.argv[1], sys.argv[2]

handle = win32job.CreateJobObject(None, "")
info = win32job.QueryInformationJobObject(handle, win32job.JobObjectExtendedLimitInformation)
flags = int(info["BasicLimitInformation"]["LimitFlags"]) | int(
    win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
)
if mode == "breakaway":
    flags |= 0x800  # JOB_OBJECT_LIMIT_BREAKAWAY_OK
info["BasicLimitInformation"]["LimitFlags"] = flags
win32job.SetInformationJobObject(handle, win32job.JobObjectExtendedLimitInformation, info)

access = (
    win32con.PROCESS_SET_QUOTA
    | win32con.PROCESS_TERMINATE
    | win32con.PROCESS_QUERY_LIMITED_INFORMATION
)
self_handle = win32api.OpenProcess(access, False, win32api.GetCurrentProcessId())
win32job.AssignProcessToJobObject(handle, self_handle)

report = {
    "mode": mode,
    "flags": flags,
    "inJob": bool(win32job.IsProcessInJob(self_handle, handle)),
}
try:
    report["escaped"] = subprocess.Popen(SLEEPER, creationflags=BREAKAWAY, **STREAMS).pid
except OSError as exc:
    report["escaped"] = None
    report["refusal"] = type(exc).__name__
if mode == "breakaway":
    report["inside"] = subprocess.Popen(SLEEPER, **STREAMS).pid

with open(report_path, "w", encoding="utf-8") as stream:
    json.dump(report, stream)
"""


def _run_holder(tmp_path: Path, mode: str) -> dict[str, Any]:
    """Run the holder for one ``mode`` and return its report (the pids it started)."""
    report_path = tmp_path / f"holder-{mode}.json"
    completed = subprocess.run(
        [sys.executable, "-c", _HOLDER, mode, str(report_path)],
        capture_output=True,
        text=True,
        timeout=120,
        creationflags=_NO_WINDOW,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert report_path.is_file(), completed.stderr
    report: dict[str, Any] = json.loads(report_path.read_text(encoding="utf-8"))
    return report


def _alive(pid: int) -> bool:
    """Whether ``pid`` is a running process (Windows; used only by the survival tests)."""
    if sys.platform != "win32":
        return False
    import win32api
    import win32con
    import win32process

    try:
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except Exception:
        return False
    try:
        return bool(win32process.GetExitCodeProcess(handle) == win32con.STILL_ACTIVE)
    finally:
        win32api.CloseHandle(handle)


def _wait_dead(pid: int, seconds: float = 10.0) -> bool:
    """Wait for ``pid`` to disappear; a job kill is asynchronous by a few milliseconds."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _kill_tree(pid: int) -> None:
    """``taskkill /T /F`` a pid and its children — the test's own cleanup, never its assertion."""
    if sys.platform != "win32":
        return
    with contextlib.suppress(OSError):
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
            check=False,
        )


@WINDOWS_ONLY
def test_a_child_that_asks_survives_the_job_close_and_the_rest_dies(tmp_path: Path) -> None:
    """1.3 (c)'s mechanism, measured: the app lives, every other child of the job does not.

    The escapee stands in for Notepad (same flag, same code path in ``_spawn``); the ordinary child
    stands in for everything the sidecar starts without asking, the skill sandbox included.
    """
    report = _run_holder(tmp_path, "breakaway")
    assert report["inJob"] is True, "the holder must really be inside the job it built"
    inside = int(report["inside"])
    escaped = int(report["escaped"])
    try:
        assert _wait_dead(inside), (
            "a child that did not ask to leave must die when the job closes — the skill sandbox "
            "relies on exactly this"
        )
        assert not _wait_dead(escaped, seconds=1.0), (
            "a child started with CREATE_BREAKAWAY_FROM_JOB must outlive the job that closed"
        )
    finally:
        _kill_tree(escaped)


@WINDOWS_ONLY
def test_a_job_that_forbids_breakaway_refuses_the_flag(tmp_path: Path) -> None:
    """The refusal ``_spawn`` retries from: without ``BREAKAWAY_OK`` the spawn is denied."""
    report = _run_holder(tmp_path, "refused")
    assert report["inJob"] is True
    escaped = report["escaped"]
    if escaped is not None:  # pragma: no cover - only on an unexpected success
        _kill_tree(int(escaped))
    assert escaped is None, "a job without BREAKAWAY_OK must not hand out an escapee"
    assert report["refusal"] == "PermissionError"
