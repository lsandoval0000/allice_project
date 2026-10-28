"""The child half of the skill sandbox: stdlib-only, isolated, and speaking one protocol.

This file is executed as a **script path**, never imported as part of the package::

    python -I -S -B -X utf8 _sandbox_entry.py <absolute path to the skill's entry script>

``-I`` drops the current directory, ``PYTHONPATH`` and user site from ``sys.path``; ``-S`` stops
``site`` from adding the venv's ``site-packages``; ``-B`` keeps the skill's folder free of
``__pycache__``. The result is an interpreter whose import path is the standard library plus the
skill's own folder (added after the ``start`` handshake so its helper modules can be imported) and
nothing else — measured by ``tests/skills/test_sandbox_escapes.py`` — so ``allice_core`` and every
third-party wheel are unreachable even before the import hook below runs. Running the file instead
of ``-m allice_core.skills._sandbox_entry`` is deliberate: ``-m`` would need the package installed
*and* would execute ``allice_core/skills/__init__.py``, dragging in the loader, PyYAML and sqlite
before the first restriction is installed.

Three channels, kept apart:

* **stdout is the protocol.** At startup the real stdout is duplicated to a private descriptor and
  file descriptor 1 is pointed at stderr. A skill script that calls ``print()`` — a certainty, not
  an edge case — writes to stderr, and so does ``os.write(1, ...)``. Only :func:`_emit` writes to
  the protocol stream, so a chatty script cannot corrupt a frame.
* **stdin is the protocol too.** The real stdin is duplicated for the reply reader, then closed and
  replaced with an empty stream: a script that calls ``input()`` gets ``EOFError`` instead of
  stealing a ``cap.result`` line.
* **stderr is free-form.** Tracebacks, warnings and everything the script prints land there, where
  the host keeps a bounded tail.

The host sends one ``{"type":"start"}`` line before any skill code runs, and the child announces
itself with one ``{"type":"ready"}`` frame first. That handshake exists so the parent can build the
Windows job object from **this** process's pid — not a launcher's, which is what ``Popen`` reports
when ``sys.executable`` is a trampoline — and verify the membership *before* the script could
spawn anything: the child is blocked reading stdin, so a grandchild cannot escape the job (which
kills its whole tree when the parent closes the handle). The ``start`` frame also carries the
workspace and the skill's ``allowed_paths``, which is what the write guard below enforces.

Capability RPC (the only way back to the machine)::

    child → host  {"type":"ready","pid":123,"executable":"..."}   (once, before ``start``)
    child → host  {"type":"cap","id":"1","tool":"fs.write","args":{...}}
    host → child  {"type":"cap.result","id":"1","ok":true,"data":{...}}
                  {"type":"cap.result","id":"1","ok":false,"denied":true,"reason":"..."}
    child → host  {"type":"done","refusals":0}
    child → host  {"type":"error","message":"...", "blocked":true?, "refusals":0}

The terminal frame carries how many ``SandboxViolation`` refusals this child raised, including the
ones the script caught and continued past (SP-7 node 2.2 f). Without it a script that swallows a
refused write ends as ``done`` and the host has nothing to say that a refusal happened at all.

What is actually removed: importing ``subprocess``, ``socket``, ``ctypes``, ``_winapi``, ``sqlite3``
and the host package fails; the destructive/exec ``os`` surface (``system``, ``popen``,
``startfile``, the ``spawn*``/``exec*`` family, ``remove``/``unlink``/``rmdir``/``rename``/
``replace``, ``kill``, ``symlink``) raises :class:`SandboxViolation` on both ``os`` and its ``nt``
backing module. A script gets the same functions back by deleting ``os`` from ``sys.modules`` and
re-importing, so that re-import (and ``importlib.reload``) is refused as well.

**What the write guard adds (GR-029).** Before the first line of skill code,
:func:`_install_write_guard` registers a :func:`sys.addaudithook` hook that refuses a *write-mode*
``open``/``os.open`` — and the ``os.remove``/``rename``/``replace``/``mkdir``/``rmdir``/``chmod``/
``utime``/``truncate`` plus ``shutil.copyfile`` family — when the target resolves outside the
workspace the host named or the folders the skill declared in ``allowed_paths``. The refusal is a
:class:`SandboxViolation` that names the target and the roots. Read access is untouched: a skill
still reads its own assets, and reads elsewhere stay possible. The hook cannot be uninstalled from
Python — ``sys.addaudithook`` appends to a list the interpreter owns and exposes no removal API —
and the only hatches that reach below that list (``ctypes``, ``_winapi``, ``subprocess``, a
re-imported ``os``) are already blocked here.

**Honest limit, deliberately not hidden.** All of it is an *in-process* control, not a kernel
security boundary: the import hook and the audit hook both run inside the interpreter they police,
so a script that reaches below the Python layer — a C extension it somehow imports, a debugger
attached to the child — is not fully contained, and a skill still runs with the sidecar user's file
permissions. What is closed is every *ordinary* route to the machine: process creation, the network,
the destructive ``os`` surface, and arbitrary file writes. The real boundary remains the trust
ladder, mandatory review, and the gate every capability call passes through on the host.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import runpy
import sys
import traceback
import types
from collections.abc import Callable, Mapping, Sequence
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec
from pathlib import Path
from typing import Final, NoReturn, TextIO, cast

__all__ = [
    "SandboxViolation",
    "SkillCallDenied",
    "SkillCallFailed",
    "main",
]

#: Module roots the child may not import. The roots are what the import hook compares, so a
#: blocked package also blocks every submodule (``socket`` blocks ``socket.socket``).
_BLOCKED_MODULES: Final[frozenset[str]] = frozenset(
    {
        "subprocess",
        "_winapi",
        "socket",
        "_socket",
        "ssl",
        "_ssl",
        "ctypes",
        "_ctypes",
        "cffi",
        "_cffi_backend",
        "multiprocessing",
        "_multiprocessing",
        "winreg",
        "_winreg",
        "sqlite3",
        "_sqlite3",
        "allice_core",
        # ``os``/``nt`` are already imported and patched; blocking the roots only stops a script
        # from deleting them from ``sys.modules`` and importing a fresh, unrestricted copy.
        "os",
        "nt",
    }
)

#: The ``os`` (and ``nt``) names that reach the machine. ``open`` is not here: the write guard below
#: confines it instead of removing it, because a skill reads its own assets through it.
_BLOCKED_OS_NAMES: Final[tuple[str, ...]] = (
    "system",
    "popen",
    "startfile",
    "spawnl",
    "spawnle",
    "spawnlp",
    "spawnlpe",
    "spawnv",
    "spawnve",
    "spawnvp",
    "spawnvpe",
    "execl",
    "execle",
    "execlp",
    "execlpe",
    "execv",
    "execve",
    "execvp",
    "execvpe",
    "remove",
    "unlink",
    "rmdir",
    "removedirs",
    "rename",
    "renames",
    "replace",
    "kill",
    "symlink",
    "link",
    "truncate",
)

#: Audit events whose *first* path argument names something a write would touch. ``os.rename``
#: (which also covers ``os.replace``) is handled separately because it has two path arguments, and
#: ``shutil.copyfile`` because its destination is the second one.
_PATH_WRITE_EVENTS: Final[frozenset[str]] = frozenset(
    {
        "os.remove",
        "os.rmdir",
        "os.mkdir",
        "os.chmod",
        "os.utime",
        "os.truncate",
    }
)

#: The mode characters that make an ``open`` a write. ``r`` alone is a read; ``+`` writes too.
_WRITE_MODE_CHARACTERS: Final[frozenset[str]] = frozenset("wax+")

#: The ``os.open`` flags that make a descriptor writable — ``os.open`` reports no mode string.
_WRITE_FLAGS: Final[int] = (
    os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_EXCL
)

#: The private stdout descriptor :func:`_emit` writes to (``-1`` until :func:`main` starts).
_protocol_fd: int = -1

#: The roots the write guard allows: the run's workspace plus the skill's ``allowed_paths``.
#: Empty until :func:`_install_write_guard` runs, which is before any skill code does.
_write_roots: tuple[Path, ...] = ()

#: The private stdin reader replies are read from (``None`` until :func:`main` starts).
_reply_reader: io.BufferedReader | None = None

#: How many :class:`SandboxViolation` refusals this child has raised. Reported in the terminal
#: frame so the host can tell "ran clean" from "tried to escape, was refused, and carried on"
#: (SP-7 node 2.2 f): a script that catches the refusal leaves no other trace at all.
_refusal_count: int = 0

#: Monotonic request ids, so a reply can be matched to exactly one call.
_next_id: int = 0


class SandboxViolation(RuntimeError):
    """A skill asked the child process to do something the sandbox removed.

    Raised by the import hook and the blocked ``os`` names. An uncaught one ends the run as a
    protocol-level ``error`` with ``blocked: true``, which the host reports as a violation and a
    quarantine recommendation — an escape attempt is not an ordinary failure.

    Every instance is counted (:data:`_refusal_count`) and the total travels in the run's terminal
    frame: a script that catches this exception and continues otherwise looks exactly like a clean
    run to the host.
    """

    def __init__(self, *args: object) -> None:
        global _refusal_count
        _refusal_count += 1
        super().__init__(*args)


class SkillCallDenied(PermissionError):
    """The host refused a capability request (the gate said no, or the tool was not declared).

    The wire reply is exactly ``{"denied": true, "reason": ...}``; this exception is the Python
    surface for a script that wants to branch on a refusal instead of crashing.
    """

    def __init__(self, tool: str, reason: str) -> None:
        super().__init__(f"{tool} was refused: {reason}")
        self.tool = tool
        self.reason = reason


class SkillCallFailed(RuntimeError):
    """A capability request could not be completed (the tool failed, or the channel closed)."""


class _BlockedImportFinder(MetaPathFinder):
    """Refuse the import roots in :data:`_BLOCKED_MODULES` before any real finder sees them."""

    def find_spec(
        self,
        fullname: str,
        path: Sequence[str] | None = None,
        target: types.ModuleType | None = None,
    ) -> ModuleSpec | None:
        if fullname.partition(".")[0] in _BLOCKED_MODULES:
            raise ImportError(
                f"the skill sandbox does not allow importing {fullname!r}; every machine action "
                "goes through the allice_skill capability RPC"
            )
        return None


def _refuse(name: str) -> Callable[..., NoReturn]:
    """A replacement for one ``os`` name that raises instead of touching the machine."""

    def blocked(*args: object, **kwargs: object) -> NoReturn:
        raise SandboxViolation(
            f"the skill sandbox removed os.{name}(); use the allice_skill capability RPC"
        )

    return blocked


def _install_restrictions() -> None:
    """Install the import hook and replace the destructive ``os`` surface.

    Runs after this module's own imports (all stdlib) and before the ``start`` handshake, so no
    skill code — and nothing a skill imports — can observe the unrestricted interpreter.
    """
    for loaded in list(sys.modules):
        root = loaded.partition(".")[0]
        if root in _BLOCKED_MODULES and root not in {"os", "nt"}:
            # ``-S`` makes a loaded blocked module unlikely, but a stdlib import could have pulled
            # one in; dropping it means the finder is asked when the skill imports it.
            sys.modules.pop(loaded, None)

    sys.meta_path.insert(0, _BlockedImportFinder())

    for module_name in ("os", "nt"):
        module = sys.modules.get(module_name)
        if module is None:  # pragma: no cover - every CPython on Windows has both
            continue
        for name in _BLOCKED_OS_NAMES:
            if hasattr(module, name):
                module.__dict__[name] = _refuse(name)

    # ``importlib.reload(os)`` would re-execute ``os`` and restore every original function.
    import importlib

    def blocked_reload(module: types.ModuleType) -> types.ModuleType:
        raise SandboxViolation("the skill sandbox does not allow importlib.reload()")

    importlib.reload = blocked_reload


def _install_write_guard(roots: Sequence[Path]) -> None:
    """Confine filesystem writes to ``roots`` for the rest of the process (GR-029).

    The hook is installed after the ``start`` frame (which carries the roots) and before
    ``runpy.run_path``, so no line of skill code — and nothing a skill imports — ever runs without
    it. ``sys.addaudithook`` has no counterpart: hooks are appended to a list the interpreter owns
    and nothing in the Python API removes or replaces one, which is why a script cannot undo this.

    An unresolvable root is dropped rather than widened: a root that cannot be proven is a root
    that does not allow anything.
    """
    global _write_roots
    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(Path(root).resolve())
        except (OSError, ValueError):  # pragma: no cover - the host sends resolved paths
            continue
    _write_roots = tuple(dict.fromkeys(resolved))
    sys.addaudithook(_write_guard)


def _write_guard(event: str, args: tuple[object, ...]) -> None:
    """The audit hook: a write-mode filesystem event outside the write roots raises.

    Reads are not looked at, so the hook costs one string comparison for the (very common) imports,
    stats and read-only opens a script performs. Every path is resolved with
    :meth:`pathlib.Path.resolve` before it is compared, which is what makes ``..`` traversal, an
    absolute path elsewhere and a junction pointing outside all land in the same refusal.
    """
    if event == "open":
        _guard_open(args)
    elif event == "os.rename":
        for index in (0, 1):
            if index < len(args):
                _refuse_write(args[index], "rename")
    elif event in _PATH_WRITE_EVENTS:
        if args:
            _refuse_write(args[0], event.partition(".")[2])
    elif event == "shutil.copyfile" and len(args) > 1:
        _refuse_write(args[1], "copy")


def _guard_open(args: tuple[object, ...]) -> None:
    """Refuse a write-mode ``open`` outside the roots (a read passes straight through)."""
    if not args:
        return
    mode = args[1] if len(args) > 1 else None
    flags = args[2] if len(args) > 2 else 0
    if _opens_for_writing(mode, flags):
        _refuse_write(args[0], "open")


def _opens_for_writing(mode: object, flags: object) -> bool:
    """Whether an ``open`` event is a write: the mode string first, then ``os.open`` flags."""
    if isinstance(mode, str):
        return any(character in mode for character in _WRITE_MODE_CHARACTERS)
    if isinstance(flags, int) and not isinstance(flags, bool):
        return bool(flags & _WRITE_FLAGS)
    return False


def _refuse_write(target: object, operation: str) -> None:
    """Raise :class:`SandboxViolation` unless ``target`` is inside one of :data:`_write_roots`."""
    if isinstance(target, int):
        # An already-open descriptor (``open(fd)``, ``os.truncate(fd, n)``): whatever created it
        # passed this same check, and the number cannot be turned back into a path.
        return
    path = _resolve_target(target)
    if path is not None and _inside_write_roots(path):
        return
    shown = str(path) if path is not None else repr(target)
    raise SandboxViolation(
        f"the skill sandbox refused to {operation} {shown}: writes are allowed only inside the "
        f"run's workspace and the skill's allowed_paths "
        f"({', '.join(str(root) for root in _write_roots) or 'none'})"
    )


def _resolve_target(target: object) -> Path | None:
    """Resolve one audit event's path argument; ``None`` when it is not a path we can prove."""
    if isinstance(target, str | bytes):
        value = target
    elif isinstance(target, os.PathLike):
        value = os.fspath(target)
    else:
        return None
    try:
        return Path(os.fsdecode(value)).resolve()
    except (OSError, ValueError):
        return None


def _inside_write_roots(candidate: Path) -> bool:
    """Whether ``candidate`` is a write root or below one, on Windows' terms.

    ``normcase`` makes the comparison case-insensitive and ``commonpath`` compares whole
    components, so ``C:\\root-evil`` is not inside ``C:\\root`` while ``C:\\ROOT`` is.
    """
    key = os.path.normcase(str(candidate))
    for root in _write_roots:
        root_key = os.path.normcase(str(root))
        try:
            if os.path.commonpath([root_key, key]) == root_key:
                return True
        except ValueError:  # different drives: not comparable, not inside
            continue
    return False


def _write_roots_from(start: Mapping[str, object]) -> tuple[Path, ...]:
    """The roots a ``start`` frame allows: the workspace it names, plus its ``allowedPaths``."""
    workspace = start.get("workspace")
    roots: list[Path] = [Path(workspace)] if isinstance(workspace, str) and workspace else []
    if not roots:  # pragma: no cover - the host always names the workspace
        roots.append(Path(os.getcwd()))
    declared = start.get("allowedPaths")
    if isinstance(declared, list):
        roots.extend(Path(item) for item in declared if isinstance(item, str) and item)
    return tuple(roots)


def _emit(message: dict[str, object]) -> None:
    """Write one JSON line to the private protocol stream (never to ``sys.stdout``)."""
    if _protocol_fd < 0:  # pragma: no cover - only before main() finish setup
        return
    payload = json.dumps(message, default=str, separators=(",", ":")).encode("utf-8")
    os.write(_protocol_fd, payload + b"\n")


def _emit_terminal(message: dict[str, object]) -> None:
    """Emit a ``done``/``error`` frame carrying the refusal count this child has raised."""
    _emit({**message, "refusals": _refusal_count})


def _read_message() -> dict[str, object] | None:
    """Read one host message; ``None`` on EOF or a frame that is not a JSON object."""
    if _reply_reader is None:  # pragma: no cover - only before main() finish setup
        return None
    line = _reply_reader.readline()
    if not line:
        return None
    try:
        message = json.loads(line)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return message if isinstance(message, dict) else None


def _call(tool: str, **args: object) -> object:
    """Ask the host to run ``tool`` and return its ``data``.

    Raises:
        SkillCallDenied: the host answered ``denied`` (the gate refused, or the tool was not in the
            skill's declared set).
        SkillCallFailed: the tool failed, or the host closed the channel.
    """
    global _next_id
    if not isinstance(tool, str) or not tool:
        raise SkillCallFailed("a capability call needs a non-empty tool name")
    _next_id += 1
    request_id = str(_next_id)
    _emit({"type": "cap", "id": request_id, "tool": tool, "args": args})
    message = _read_message()
    if message is None:
        raise SkillCallFailed("the host closed the capability channel")
    if message.get("type") != "cap.result" or message.get("id") != request_id:
        raise SkillCallFailed("the host sent an unexpected capability reply")
    if message.get("denied"):
        raise SkillCallDenied(tool, str(message.get("reason") or "refused by the permission gate"))
    if not message.get("ok"):
        raise SkillCallFailed(str(message.get("reason") or f"{tool} failed"))
    return message.get("data")


def _build_module(protocol_fd: int) -> types.ModuleType:
    """The ``allice_skill`` module a script imports: ``call`` plus the exception types."""
    module = types.ModuleType("allice_skill")
    module.__dict__["__doc__"] = (
        "The sandbox's capability channel: allice_skill.call(tool, **args) returns the tool's "
        "data, or raises SkillCallDenied/SkillCallFailed. stdout and stdin belong to the protocol."
    )
    module.__dict__["call"] = _call
    module.__dict__["SkillCallDenied"] = SkillCallDenied
    module.__dict__["SkillCallFailed"] = SkillCallFailed
    module.__dict__["SandboxViolation"] = SandboxViolation
    # A script that writes here can forge or corrupt a frame; the host treats anything outside the
    # protocol as a violation, so this is a fail-closed surface, not an escape hatch. It exists so
    # the escape/protocol tests can exercise the host's rejection without an extra API.
    module.__dict__["_emit"] = _emit
    module.__dict__["_protocol_fd"] = protocol_fd
    sys.modules["allice_skill"] = module
    return module


def main(argv: Sequence[str] | None = None) -> int:
    """Set up the channels, wait for the host's ``start``, run the script, and exit."""
    global _protocol_fd, _reply_reader

    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return 2  # the protocol stream does not exist yet; the host sees "exited without done"

    entry = os.path.abspath(args[0])

    _protocol_fd = os.dup(1)
    reply_fd = os.dup(0)
    with contextlib.suppress(OSError, ValueError, AttributeError):
        sys.stdout.flush()
    # fd 1 now points at the stderr pipe: print(), sys.stdout.write and os.write(1, ...) all land
    # there, where the host keeps a bounded tail and never parses a frame.
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    # stdin belongs to the protocol. Keep the duplicate for replies; make input() harmlessly EOF.
    sys.stdin = cast(TextIO, io.StringIO(""))
    os.close(0)
    # Long-lived stream, not a scoped file: it must stay open for the whole run (SIM115 is about
    # leaking a handle; this is the handle the protocol owns).
    _reply_reader = open(reply_fd, "rb")  # noqa: SIM115
    _install_restrictions()
    _build_module(_protocol_fd)

    # The host needs this process's own pid before it can build the job object: ``Popen`` reports a
    # launcher's pid when ``sys.executable`` is a trampoline, and a job built from that holds
    # nothing the skill runs in.
    _emit({"type": "ready", "pid": os.getpid(), "executable": sys.executable})

    start = _read_message()
    if start is None or start.get("type") != "start":
        _emit({"type": "error", "message": "the host did not start the run"})
        return 2

    # From here on no write leaves the workspace or the skill's allowed_paths (GR-029).
    _install_write_guard(_write_roots_from(start))

    sys.argv = [entry, *args[1:]]
    sys.path.insert(0, os.path.dirname(entry))
    try:
        runpy.run_path(entry, run_name="__main__")
    except SystemExit as exc:
        code = exc.code
        if code in (None, 0):
            _emit_terminal({"type": "done"})
            return 0
        _emit_terminal({"type": "error", "message": f"the skill exited with {code!r}"})
        return 1
    except SandboxViolation as exc:
        _emit_terminal({"type": "error", "message": str(exc), "blocked": True})
        traceback.print_exc()
        return 1
    except Exception as exc:  # a skill's failure is data for the host, never a hang
        _emit_terminal({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
        traceback.print_exc()
        return 1
    else:
        _emit_terminal({"type": "done"})
        return 0
    finally:
        # ``runpy`` does not restore ``sys.path``; a long-lived child would leak this. The entry
        # removes its own dir if it is still at the front, without disturbing anything prepended
        # by the script itself.
        if sys.path and sys.path[0] == os.path.dirname(entry):
            del sys.path[0]


if __name__ == "__main__":
    raise SystemExit(main())
