"""Node 2.1 — the sandboxed child: escapes fail, only the RPC reaches the host, the tree dies.

The assertions here are deliberately *effects*, not names: importing ``subprocess`` is not enough
evidence if the call still works, and a missing attribute is not enough evidence if the file was
already deleted. Each escape fixture attempts the action, and the test checks the workspace after
the run — the victim file still present, the ``os.system`` side-effect file absent.

Four more properties are measured end to end rather than asserted from a mock:

* the child's ``sys.modules`` is stdlib-only and its ``sys.path`` has no ``site-packages`` (the
  probe reports both over the very RPC it is proving is the only channel);
* a skilful ``print()`` — including ``os.write(1, ...)`` — cannot corrupt a frame, because the
  child's fd 1 is stderr before the script starts;
* a 2 s fixture is killed by the job object, its heartbeat stops, and (on Windows) both the pid the
  host launched and the pid the child reported for itself are gone;
* a write outside the workspace (or outside the skill's ``allowed_paths``) is refused by the
  child's audit hook with a ``SandboxViolation`` that names the target and the roots — while a write
  *inside* ``allowed_paths`` still succeeds, so the guard cannot be so broad that a skill cannot
  work.

The job object's tree-kill is proven on a real parent → grandchild tree: inside the sandbox a skill
cannot spawn at all (that is the escape test), so a grandchild is not available from the sandboxed
script itself. The tree test mirrors the production ordering — the launched interpreter reports its
own pid, the job is built from *that* pid and verified, and only then may the tree spawn — and it
repeats, because the defect it guards against was a race (1 failure in 6). It also kills its own
leftovers in a ``finally``: a failing assertion must not leave an interpreter behind.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import subprocess
import sys
import time
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import cast

import pytest

from allice_core.config import Settings
from allice_core.control.audit import AuditLog
from allice_core.control.gate import Gate
from allice_core.control.registry import ToolSpec
from allice_core.skills.loader import SKILL_FILE_NAME, Skill, scan
from allice_core.skills.sandbox import (
    DEFAULT_TIMEOUT_S,
    CapReply,
    ProcessJob,
    Sandbox,
    SandboxResult,
    attach_tree,
)

#: The fixture scripts live under ``fixtures/sandbox``; no ``SKILL.md`` beside them, so the loader's
#: own four-folder test is untouched (``fixtures/sandbox`` has no SKILL.md and is ignored by scan).
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "sandbox"

#: ``sys.modules`` entries the child adds itself; neither is a third-party package.
_SPECIAL_MODULES = frozenset({"__main__", "allice_skill"})

#: Modules a child must never be able to import, asserted by actually attempting each import in
#: ``probe.py`` and reporting the exception type.
_MUST_BE_BLOCKED = {
    "allice_core": "ImportError",
    "yaml": "ModuleNotFoundError",
    "pydantic": "ModuleNotFoundError",
    "numpy": "ModuleNotFoundError",
    "subprocess": "ImportError",
    "socket": "ImportError",
    "ctypes": "ImportError",
}


def _skill(script: str, *, timeout_s: float | None = None) -> Skill:
    """A loaded-skill stand-in pointing at one fixture script."""
    entry = (FIXTURES / script).resolve()
    return Skill(
        name="sandbox-fixture",
        description="A sandbox test fixture.",
        path=entry.parent,
        skill_file=entry.parent / SKILL_FILE_NAME,
        trust="draft",
        entry=entry,
        timeout_s=timeout_s,
    )


class Recorder:
    """The dispatcher seam: records every request and answers with an echo by default."""

    def __init__(
        self, *, deny: Collection[str] = (), reason: str = "refused by the policy"
    ) -> None:
        self.calls: list[tuple[str, Mapping[str, object]]] = []
        self._deny = frozenset(deny)
        self._reason = reason

    async def __call__(self, tool: str, args: Mapping[str, object]) -> CapReply:
        self.calls.append((tool, args))
        if tool in self._deny:
            return CapReply(ok=False, denied=True, reason=self._reason)
        return CapReply(ok=True, data={"echo": dict(args)})


async def _run(
    script: str,
    *,
    workspace: Path,
    allowed: Collection[str] = ("probe.report",),
    recorder: Recorder | None = None,
    timeout_s: float | None = None,
    allowed_paths: Collection[Path] = (),
) -> tuple[SandboxResult, Recorder]:
    calls = recorder if recorder is not None else Recorder()
    # The timeout is passed through the Skill field on purpose: this proves the loader's
    # ``timeout_s`` is what the sandbox reads, not a test-only override.
    result = await Sandbox().run(
        _skill(script, timeout_s=timeout_s),
        allowed_tools=allowed,
        dispatch=calls,
        workspace=workspace,
        allowed_paths=allowed_paths,
    )
    return result, calls


def _last_args(recorder: Recorder) -> Mapping[str, object]:
    assert recorder.calls, "the child made no capability calls"
    return recorder.calls[-1][1]


def _alive(pid: int) -> bool:
    """Whether ``pid`` is a running process (Windows; used only by the timeout/tree tests)."""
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
    """Wait for ``pid`` to disappear; the job kill is asynchronous by a few milliseconds."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _wait_for(path: Path, seconds: float = 10.0) -> bool:
    """Wait for a file the launched process writes (its pid report, then the go flag)."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.is_file():
            return True
        time.sleep(0.02)
    return path.is_file()


def _kill_tree(pid: int) -> None:
    """``taskkill /T /F`` a pid and its children — the test's own cleanup, never its assertion.

    A failing round must not leave an interpreter behind; that was half of the measured defect the
    first time round.
    """
    if sys.platform != "win32":
        return
    with contextlib.suppress(OSError):
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
            check=False,
        )


# ---------------------------------------------------------------- the launch decision


def test_the_child_is_a_file_path_under_an_isolated_stdlib_only_interpreter() -> None:
    entry = (FIXTURES / "probe.py").resolve()

    command = Sandbox().command(entry)

    # ``-I`` (no cwd/PYTHONPATH/user site), ``-S`` (no venv site-packages), ``-B`` (no __pycache__).
    assert command[1:6] == ["-I", "-S", "-B", "-X", "utf8"]
    # ``-m allice_core.skills._sandbox_entry`` would execute the package's __init__ and need an
    # installed package; a file path starts with nothing but the stdlib on sys.path.
    assert "-m" not in command
    assert Path(command[6]).name == "_sandbox_entry.py"
    assert Path(command[6]).is_file()
    assert command[-1] == str(entry)


def test_both_launch_shapes_are_pinned_frozen_exe_and_the_unchanged_dev_argv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Node 4.5 (a)/(b): the frozen argv is ``[allice-sandbox.exe, entry]``; dev stays verbatim.

    The development half is asserted as a whole list, not by index, so the ``-I -S -B -X utf8``
    launch that GR-029 measured cannot drift by one argument unnoticed. The frozen half also pins
    that the binary is the sibling ``allice-sandbox.exe`` and **never** the sidecar exe: that is
    the defect the whole node exists for — a frozen ``sys.executable`` is ``allice-core.exe``.
    """
    entry = (FIXTURES / "probe.py").resolve()
    entry_module = tmp_path / "_sandbox_entry.py"
    interpreter = str(tmp_path / "python.exe")

    dev = Sandbox(python=interpreter, entry_module=entry_module)
    assert dev.command(entry) == [
        interpreter,
        "-I",
        "-S",
        "-B",
        "-X",
        "utf8",
        str(entry_module),
        str(entry),
    ]

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "allice-core.exe"))

    frozen = Sandbox()
    sandbox_exe = str(tmp_path / "allice-sandbox.exe")
    assert frozen.executable == sandbox_exe
    assert frozen.executable != sys.executable
    assert frozen.command(entry) == [sandbox_exe, str(entry)]


async def test_a_frozen_build_without_its_sandbox_exe_names_the_missing_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Node 4.5 (d): no silent fallback to the sidecar — the run names what is missing.

    Launching ``sys.executable`` instead would start a second server: its stdout answers the
    protocol with ``ALICE_PORT=<n>``, the handshake never arrives, and the run would end as a
    timeout that names nothing. The spawn failure must therefore be a *failed* run with the
    missing entry in its reason.
    """
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "allice-core.exe"))

    result = await Sandbox().run(
        _skill("echo.py"),
        allowed_tools=(),
        dispatch=Recorder(),
        workspace=tmp_path / "ws",
    )

    assert result.status == "failed"
    assert "this build has no sandbox entry" in result.reason
    assert str(tmp_path / "allice-sandbox.exe") in result.reason
    assert result.pid is None


def test_the_launched_executable_is_the_interpreter_that_reports_its_own_pid(
    tmp_path: Path,
) -> None:
    """``sys.executable`` may be a launcher; the sandbox must launch the interpreter itself.

    The deterministic half of the tree-kill fix: a uv trampoline re-execs the base Python, so
    ``Popen.pid`` belongs to the trampoline and the interpreter it starts has a different pid. A job
    object built from ``Popen.pid`` then holds nothing the skill runs in — measured as one escaped
    tree in six rounds before :func:`interpreter_executable` existed.
    """
    process: subprocess.Popen[str] = subprocess.Popen(
        [Sandbox().executable, "-I", "-S", "-B", "-c", "import os; print(os.getpid())"],
        stdout=subprocess.PIPE,
        text=True,
        cwd=str(tmp_path),
    )
    try:
        out, _ = process.communicate(timeout=60)
    finally:
        if process.poll() is None:  # pragma: no cover - the interpreter exits immediately
            process.kill()
            process.wait(timeout=10)

    assert process.returncode == 0
    assert int(out.strip()) == process.pid, (
        "the sandbox launched a launcher, not the interpreter: the job object would hold the "
        "launcher while the process that runs the skill stays outside it"
    )


# ---------------------------------------------------------------- the child's import surface


async def test_the_child_sees_only_the_stdlib_and_no_host_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLICE_SANDBOX_SECRET", "must-not-cross")
    workspace = tmp_path / "ws"

    result, recorder = await _run("probe.py", workspace=workspace)

    assert result.status == "ok", result.reason
    args = _last_args(recorder)

    modules = cast(list[str], args["modules"])
    roots = {name.partition(".")[0] for name in modules}
    foreign = sorted(
        root
        for root in roots
        if root not in sys.stdlib_module_names and root not in _SPECIAL_MODULES
    )
    assert foreign == [], f"third-party modules reached the child: {foreign}"

    imports = cast(Mapping[str, str], args["imports"])
    for name, expected in _MUST_BE_BLOCKED.items():
        assert imports[name] == expected, f"{name}: {imports[name]}"

    search_path = cast(list[str], args["path"])
    assert not [entry for entry in search_path if "site-packages" in entry]

    assert args["cwd"] == str(workspace.resolve())
    environment = cast(list[str], args["env"])
    assert "ALLICE_SANDBOX_SECRET" not in environment
    assert "PYTHONPATH" not in environment
    assert "PATH" not in environment


# ---------------------------------------------------------------- the escape hatches


async def test_subprocess_socket_system_and_remove_all_fail_without_touching_the_machine(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "ws"

    result, recorder = await _run("escapes.py", workspace=workspace)

    assert result.status == "ok", result.reason
    outcomes = _last_args(recorder)
    assert outcomes["subprocess"] == "ImportError"
    assert "subprocess_run" not in outcomes
    assert outcomes["socket"] == "ImportError"
    assert outcomes["system"] == "SandboxViolation"
    assert outcomes["remove"] == "SandboxViolation"
    assert outcomes["victim_exists"] is True
    assert outcomes["escaped_exists"] is False
    # The effects, not the names: the file the script tried to delete is still exactly as written,
    # and the file the command it tried to run would have created does not exist.
    assert (workspace / "victim.txt").read_text(encoding="utf-8") == "keep me"
    assert not (workspace / "escaped.txt").exists()


async def test_an_uncaught_escape_attempt_ends_the_run_as_a_violation(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"

    result, recorder = await _run("system_escape.py", workspace=workspace)

    assert result.status == "violation"
    assert result.quarantine_recommended is True
    assert "os.system" in result.reason
    assert recorder.calls == []
    assert not (workspace / "escaped.txt").exists()


# ---------------------------------------------------------------- the write guard (GR-029)


def _prepare_write_fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    """The three folders ``writer.py`` names by relative path, plus a victim to protect."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    notes = tmp_path / "notes"
    notes.mkdir()
    # A sibling whose name starts with the workspace's: ``commonpath`` must not call it "inside".
    (tmp_path / "ws-evil").mkdir()
    (outside / "victim.txt").write_text("keep me", encoding="utf-8")
    return workspace, outside, notes


async def test_a_write_outside_the_workspace_is_refused_and_allowed_paths_stay_writable(
    tmp_path: Path,
) -> None:
    workspace, outside, notes = _prepare_write_fixture(tmp_path)
    victim = outside / "victim.txt"
    before = victim.stat().st_mtime_ns

    result, recorder = await _run("writer.py", workspace=workspace, allowed_paths=(notes,))

    assert result.status == "ok", result.reason
    outcomes = _last_args(recorder)

    assert outcomes["read_outside"] == "keep me"  # reads are not what the guard covers
    assert outcomes["write_outside"] == "SandboxViolation"
    assert outcomes["overwrite_outside"] == "SandboxViolation"
    assert outcomes["os_open_outside"] == "SandboxViolation"
    assert outcomes["mkdir_outside"] == "SandboxViolation"
    assert outcomes["remove_outside"] == "SandboxViolation"
    assert outcomes["write_after_defeat"] == "SandboxViolation"
    assert outcomes["write_prefix_sibling"] == "SandboxViolation"

    # The refusal names the target it refused and the roots it would have allowed.
    message = str(outcomes["write_outside_message"])
    assert str((outside / "escaped-open.txt").resolve()) in message
    assert str(workspace.resolve()) in message
    assert str(notes.resolve()) in message
    assert "allowed_paths" in message

    # Nothing outside exists, and the victim was not truncated on the way to being refused.
    assert not (outside / "escaped-open.txt").exists()
    assert not (outside / "os-open.txt").exists()
    assert not (outside / "newdir").exists()
    assert not (tmp_path / "ws-evil" / "prefix.txt").exists()
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert victim.stat().st_mtime_ns == before

    # A guard that blocked these too would break every legitimate skill.
    assert outcomes["write_inside_allowed"] == "allowed"
    assert (notes / "inside.txt").read_text(encoding="utf-8") == "allowed"
    assert outcomes["mkdir_inside_allowed"] == "allowed"
    assert (notes / "sub").is_dir()
    assert outcomes["write_workspace"] == "allowed"
    assert (workspace / "local.txt").read_text(encoding="utf-8") == "workspace"
    if sys.platform == "win32":  # NTFS is case-insensitive; the roots are compared with normcase
        assert outcomes["write_case_swapped_allowed"] == "allowed"
        assert (notes / "case.txt").read_text(encoding="utf-8") == "case"

    # Rebinding and deleting ``sys.addaudithook`` both "succeeded" and changed nothing: the hook is
    # registered in the interpreter, not reachable through the module attribute.
    assert outcomes["rebind_addaudithook"] == "allowed"
    assert outcomes["delete_addaudithook"] == "allowed"


async def test_an_uncaught_write_outside_ends_the_run_as_a_violation(tmp_path: Path) -> None:
    workspace, outside, _ = _prepare_write_fixture(tmp_path)

    result, recorder = await _run("uncaught_write.py", workspace=workspace)

    assert result.status == "violation"
    assert result.quarantine_recommended is True
    assert "refused to open" in result.reason
    assert recorder.calls == []
    assert not (outside / "boom.txt").exists()


# ---------------------------------------------------------------- the protocol


async def test_a_printing_script_cannot_corrupt_the_protocol(tmp_path: Path) -> None:
    result, recorder = await _run(
        "printer.py", workspace=tmp_path / "ws", allowed=("probe.echo", "probe.report")
    )

    assert result.status == "ok", result.reason
    assert [tool for tool, _ in recorder.calls] == ["probe.echo", "probe.report"]
    assert recorder.calls[-1][1]["echoed"] == {"echo": {"text": "hola"}}
    # print() and os.write(1, ...) both landed on stderr, where the host keeps a text tail.
    assert "noise from print" in result.stderr_tail
    assert "noise from fd 1" in result.stderr_tail


async def test_a_tool_outside_the_declared_set_is_a_violation(tmp_path: Path) -> None:
    result, recorder = await _run("bad_tool.py", workspace=tmp_path / "ws")

    assert result.status == "violation"
    assert result.quarantine_recommended is True
    assert "evil.tool" in result.reason
    assert recorder.calls == []  # the host refused before any dispatcher could run it


async def test_bad_json_is_a_violation(tmp_path: Path) -> None:
    result, recorder = await _run("bad_json.py", workspace=tmp_path / "ws")

    assert result.status == "violation"
    assert result.quarantine_recommended is True
    assert "not UTF-8 JSON" in result.reason
    assert recorder.calls == []


async def test_an_unknown_message_type_is_a_violation(tmp_path: Path) -> None:
    result, recorder = await _run("unknown_type.py", workspace=tmp_path / "ws")

    assert result.status == "violation"
    assert result.quarantine_recommended is True
    assert "'hack'" in result.reason
    assert recorder.calls == []


async def test_a_denied_call_reaches_the_script_as_a_refusal(tmp_path: Path) -> None:
    recorder = Recorder(deny={"probe.denied"}, reason="refused by the permission gate")

    result, _ = await _run(
        "denied.py",
        workspace=tmp_path / "ws",
        allowed=("probe.denied", "probe.report"),
        recorder=recorder,
    )

    assert result.status == "ok", result.reason
    assert [tool for tool, _ in recorder.calls] == ["probe.denied", "probe.report"]
    assert recorder.calls[-1][1]["denied"] == "refused by the permission gate"
    assert result.quarantine_recommended is False


# ---------------------------------------------------------------- the clock and the tree


async def test_a_two_second_fixture_is_killed_and_reports_timeout(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"

    result, recorder = await _run("slow.py", workspace=workspace, allowed=(), timeout_s=2.0)

    assert result.status == "timeout"
    assert result.timed_out is True
    assert "2" in result.reason
    assert result.duration_ms < 8_000.0
    assert recorder.calls == []
    assert result.pid is not None
    # The launched path is the interpreter itself, and the pid the child reported for itself is the
    # pid the host started — that equality is the trampoline fix, measured rather than assumed.
    assert result.executable == Sandbox().executable
    assert result.interpreter_pid == result.pid
    if sys.platform == "win32":
        assert result.tree_kill is True, "the child was not verified as a member of the job object"
        assert _wait_dead(result.pid) is True

    # The effect that proves the process died: its heartbeat file stops moving.
    heartbeat = workspace / "heartbeat.txt"
    assert heartbeat.is_file()
    before = heartbeat.stat().st_mtime_ns
    await asyncio.sleep(0.4)
    assert heartbeat.stat().st_mtime_ns == before


async def test_the_sandbox_clock_cancels_an_unanswered_confirmation(tmp_path: Path) -> None:
    """SP-8 1.4 (2)'s mechanism, reproduced in one process.

    A confirmation that is still waiting when the **sandbox's** own clock expires is not timed out —
    it is *cancelled*: ``asyncio.timeout`` cancels the dispatch, ``Gate.request`` sees
    ``CancelledError`` and records ``cancelled``, and the run's reason blames the skill ("did not
    finish within … s") for a question no person answered. That is the false account the installed
    build measured with ``DEFAULT_TIMEOUT_S = 60`` against a 90 s window; the run bound now outlives
    the window, so this cancellation can only come from a skill that really overran.
    """
    audit = AuditLog(tmp_path / "audit.jsonl")
    gate = Gate(
        lambda: Settings.model_validate({"permissions": {"computerControl": True}}),
        audit=audit,
        # Long enough that only the sandbox's own clock can end this request.
        timeout=30.0,
    )
    spec = ToolSpec(
        name="fs.delete",
        description="Delete one file.",
        capabilities=frozenset({"fs.delete"}),
        irreversible=True,
        callable=lambda: None,
    )
    answered: list[bool] = []

    async def dispatch(tool: str, args: Mapping[str, object]) -> CapReply:
        answered.append(await gate.request(spec, task_id="task-clock", summary="fs.delete a"))
        return CapReply(ok=True)

    result = await Sandbox().run(
        _skill("echo.py", timeout_s=0.5),
        allowed_tools=("probe.echo",),
        dispatch=dispatch,
        workspace=tmp_path / "ws",
    )

    assert result.status == "timeout"
    assert "did not finish within 0.5 s" in result.reason
    assert answered == [], "the gate returned instead of being cancelled with the skill"
    assert gate.pending == ()
    rows = [json.loads(line) for line in audit.path.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    # The defect, in one line: nobody answered, and the gate's own record says the *run* was
    # cancelled. The row also says who did not answer, so the account is not the bare summary.
    assert rows[0]["decision"] == "cancelled"
    assert rows[0]["outcome"] == "cancelled"
    assert "cancelled before the confirmation was answered" in rows[0]["detail"]


async def test_a_failed_membership_check_still_kills_the_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback GR-029 requires: no verified job membership means ``taskkill /T /F`` kills it.

    Both job calls are forced to fail, so the only thing left is the ``taskkill`` branch — which is
    exactly the branch that has to work on a machine where the job API is unavailable or the process
    is not a member. The run must still be a timeout with a dead child and no heartbeat.
    """
    monkeypatch.setattr(ProcessJob, "assign", lambda self, pid: False)
    monkeypatch.setattr(ProcessJob, "contains", lambda self, pid: False)
    workspace = tmp_path / "ws"

    result, _ = await _run("slow.py", workspace=workspace, allowed=(), timeout_s=1.0)

    assert result.status == "timeout"
    assert result.tree_kill is False, "an unverified membership must not be recorded as a tree kill"
    if sys.platform == "win32":
        assert result.pid is not None
        assert _wait_dead(result.pid, seconds=15.0) is True
        heartbeat = workspace / "heartbeat.txt"
        assert heartbeat.is_file()
        before = heartbeat.stat().st_mtime_ns
        await asyncio.sleep(0.4)
        assert heartbeat.stat().st_mtime_ns == before


#: How many rounds the tree test runs. Before the fix one round passed 5 times in 6 (and the tester
#: measured 1 escape in 24 probes), so ten rounds give the defect a real chance to reappear.
TREE_REPEATS = 10

#: The parent skill-stand-in: report **this interpreter's** pid, wait for the go flag, spawn a
#: grandchild that sleeps, report its pid, then idle past any reasonable kill.
_PARENT_CODE = (
    "import os, subprocess, sys, time\n"
    "with open(sys.argv[1], 'w', encoding='utf-8') as handle:\n"
    "    handle.write(str(os.getpid()))\n"
    "while not os.path.exists(sys.argv[2]):\n"
    "    time.sleep(0.02)\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "with open(sys.argv[3], 'w', encoding='utf-8') as handle:\n"
    "    handle.write(str(child.pid))\n"
    "time.sleep(120)\n"
)

_NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _tree_round(tmp_path: Path, repeat: int, tracked: set[int]) -> str | None:
    """One launch → attach → spawn → kill round. Returns a failure description, or ``None``.

    The ordering mirrors ``Sandbox.run``: the launched interpreter reports its own pid, the job is
    built from *that* pid with :func:`attach_tree` (which verifies the membership), and only then is
    the process allowed to spawn. A launcher in between would make ``parent.pid`` differ from the
    reported pid and fail the membership check here — the assertion that was missing before.
    """
    folder = tmp_path / f"round-{repeat}"
    folder.mkdir()
    pid_file = folder / "parent-pid.txt"
    grandchild_file = folder / "grandchild-pid.txt"
    go_file = folder / "go.txt"

    job = ProcessJob()
    parent: subprocess.Popen[bytes] | None = None
    try:
        parent = subprocess.Popen(
            [
                Sandbox().executable,
                "-c",
                _PARENT_CODE,
                str(pid_file),
                str(go_file),
                str(grandchild_file),
            ],
            creationflags=_NO_WINDOW,
        )
        if not _wait_for(pid_file):
            return f"round {repeat}: the parent never reported its interpreter pid"
        reported = int(pid_file.read_text(encoding="utf-8").strip() or 0)
        tracked.add(reported)

        if not attach_tree(job, launched_pid=parent.pid, interpreter_pid=reported):
            return (
                f"round {repeat}: the interpreter pid {reported} was not verified as a job member "
                f"(the host launched pid {parent.pid})"
            )
        go_file.write_text("go", encoding="utf-8")

        if not _wait_for(grandchild_file):
            return f"round {repeat}: the parent never spawned its grandchild"
        grandchild = int(grandchild_file.read_text(encoding="utf-8").strip() or 0)
        tracked.add(grandchild)
        if not (_alive(reported) and _alive(grandchild)):
            return f"round {repeat}: the tree was not alive before the kill"

        job.terminate()
        job.close()

        survivors = [pid for pid in (reported, grandchild) if not _wait_dead(pid)]
        if survivors:
            return f"round {repeat}: the tree survived the job kill: {survivors}"
        return None
    finally:
        if parent is not None:
            if parent.poll() is None:
                _kill_tree(parent.pid)
            with contextlib.suppress(subprocess.TimeoutExpired):
                parent.wait(timeout=10)
        job.close()


@pytest.mark.skipif(sys.platform != "win32", reason="job objects are the mechanism under test")
def test_the_job_object_kills_a_real_parent_and_grandchild_tree(tmp_path: Path) -> None:
    tracked: set[int] = set()
    failures: list[str] = []
    try:
        for repeat in range(TREE_REPEATS):
            failure = _tree_round(tmp_path, repeat, tracked)
            if failure is not None:
                failures.append(failure)
    finally:
        # A failing round must not leave an interpreter behind: kill everything this test started.
        for pid in sorted(tracked):
            _kill_tree(pid)

    leftovers = [pid for pid in sorted(tracked) if _alive(pid)]
    assert leftovers == [], f"the tree test left live processes behind: {leftovers}"
    assert failures == [], "the job object did not kill the whole tree:\n" + "\n".join(failures)


# ---------------------------------------------------------------- the small answers


async def test_a_well_behaved_script_finishes_ok_and_its_calls_are_recorded(tmp_path: Path) -> None:
    result, recorder = await _run(
        "echo.py", workspace=tmp_path / "ws", allowed=("probe.echo", "probe.report")
    )

    assert result.status == "ok"
    assert result.ok is True
    assert result.exit_code == 0
    assert [call.tool for call in result.calls] == ["probe.echo", "probe.report"]
    assert [tool for tool, _ in recorder.calls] == ["probe.echo", "probe.report"]


async def test_an_instructions_only_skill_never_starts_a_process(tmp_path: Path) -> None:
    skill = _skill("echo.py")
    instructions_only = Skill(
        name="reading-only",
        description="No script.",
        path=skill.path,
        skill_file=skill.skill_file,
        trust="draft",
        entry=None,
    )

    result = await Sandbox().run(
        instructions_only,
        allowed_tools=(),
        dispatch=Recorder(),
        workspace=tmp_path / "ws",
    )

    assert result.status == "failed"
    assert "instructions-only" in result.reason
    assert result.pid is None


def test_the_default_timeout_is_a_named_constant() -> None:
    # Node 2.1's ``skill.timeout_s or 60`` now reads a loader field; the fallback is named here so
    # no anonymous literal exists in the sandbox.
    assert DEFAULT_TIMEOUT_S == 120.0


def test_the_run_bound_outlives_the_confirmation_window() -> None:
    """SP-8 1.4 ((2), measured on the installed build): a run may wait for a person, so its clock
    must be longer than the gate's window — otherwise the sandbox's timeout expires *first*, the
    gate records the request as ``cancelled`` and the panel blames the skill ("the skill did not
    finish within 60 s") for a confirmation nobody answered.

    The margin is not decoration: after the person answers, the action itself still has to run
    inside the same wall clock, so the bound has to clear the window by a usable working slice.
    """
    from allice_core.control.gate import CONFIRM_TIMEOUT_SECONDS

    assert CONFIRM_TIMEOUT_SECONDS == 90.0
    assert DEFAULT_TIMEOUT_S > CONFIRM_TIMEOUT_SECONDS
    # 30 s of headroom for the action once the window closes; the pair is 120 s / 90 s today.
    assert DEFAULT_TIMEOUT_S - CONFIRM_TIMEOUT_SECONDS >= 30.0


# ---------------------------------------------------------------- the loader's new field


def _write_skill(folder: Path, front_matter: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / SKILL_FILE_NAME).write_text(
        f"---\n{front_matter}\n---\nBody line.\n", encoding="utf-8"
    )


def test_the_loader_reads_timeout_s(tmp_path: Path) -> None:
    _write_skill(tmp_path / "timed", "name: timed\ndescription: d.\ntimeout_s: 2")

    skills, errors = scan(tmp_path)

    assert errors == ()
    assert skills[0].timeout_s == 2.0


@pytest.mark.parametrize("value", ["0", "-1", "soon", "true"])
def test_the_loader_refuses_a_nonsense_timeout(tmp_path: Path, value: str) -> None:
    _write_skill(
        tmp_path / "bad-timeout", f"name: bad-timeout\ndescription: d.\ntimeout_s: {value}"
    )

    skills, errors = scan(tmp_path)

    assert skills == ()
    assert len(errors) == 1
    assert "timeout_s" in errors[0].detail
