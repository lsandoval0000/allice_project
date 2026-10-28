"""``fs.read`` / ``fs.write`` / ``fs.delete``: real tools, confined to a skill's folders (D4).

The capability literals existed before any tool behind them, which made a skill that declared
``fs.write`` inert. They are real now, and their whole safety model is one rule: **a path outside
the roots this binding was built with is refused before any I/O happens**. That rule is why the
three tools are produced by :func:`fs_tools` rather than registered at import time — they have no
sensible root in the shipped tool set, so they are bound per skill (and, for a task, per task) into
a copied :class:`~allice_core.control.registry.Registry`, exactly like the grounded registry.

Containment has to survive six ways of leaving a folder on Windows, and each one is a test in
``tests/skills/test_files.py``:

* ``..`` traversal — :meth:`pathlib.Path.resolve` collapses it, so it lands outside and is refused;
* an absolute path outside the root — the obvious case;
* ``%USERPROFILE%``/``~`` expansion — the candidate is expanded *before* the check, so a skill
  cannot smuggle a path past it as a variable reference;
* a junction or symlink inside the root that points outside — ``resolve`` follows it, so the
  *target* is what is compared, not the link;
* a case-swapped path — ``os.path.normcase`` (plus Windows' own case-insensitive commonpath) makes
  ``C:\\Root`` and ``C:\\root`` the same root, so an inside path written in another case still
  works and an outside one in another case is still refused;
* a sibling that merely shares a prefix — ``os.path.commonpath`` compares whole components, so
  ``C:\\root-evil`` is not inside ``C:\\root``.

Why ``destructive``/``irreversible`` are split the way they are: ``fs.write`` can overwrite, which a
person may want to allow without being asked every time (``permissions.destructiveAlwaysConfirm``),
while ``fs.delete`` cannot be undone at all, so it always confirms and no switch can turn that off
(``policy_for``'s order).

One honest limit: the check is a *resolution* check made in this process, so a link created between
the check and the call would not be re-checked. Nothing in a skill's sandbox can create one (no
``subprocess``, no ``os.symlink`` through the capability set), and the gate plus the trust ladder
remain the real boundary — this module closes the six accidental ways out, not a hostile kernel
race.

A relative path is resolved against the **first** root: a skill that writes ``notes/today.md`` means
"in my folder", and resolving it against the child process's working directory (a temp workspace)
would refuse a path the author clearly meant.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Final

from allice_core.control.registry import Observation, ToolSpec, control_tool, spec_of

__all__ = [
    "FS_DELETE",
    "FS_READ",
    "FS_TOOL_NAMES",
    "FS_WRITE",
    "MAX_READ_BYTES",
    "fs_tools",
]

logger = logging.getLogger(__name__)

#: The three tool names (and, one for one, the capability each one carries).
FS_READ: Final = "fs.read"
FS_WRITE: Final = "fs.write"
FS_DELETE: Final = "fs.delete"

FS_TOOL_NAMES: Final[tuple[str, ...]] = (FS_READ, FS_WRITE, FS_DELETE)

#: How much of a file one ``fs.read`` returns. Bounded because the observation is rendered into a
#: model's context and clipped again by the planner; a 40 MB log would cost the whole turn.
MAX_READ_BYTES: Final = 64 * 1024

_READ_DESCRIPTION: Final = (
    "Read a UTF-8 text file inside one of this skill's allowed folders. "
    "A path outside them is refused before the file is touched."
)
_WRITE_DESCRIPTION: Final = (
    "Write UTF-8 text to a file inside one of this skill's allowed folders, creating parent "
    "folders as needed. It overwrites an existing file, so the user confirms it first."
)
_DELETE_DESCRIPTION: Final = (
    "Delete one file inside one of this skill's allowed folders. Irreversible: it always asks "
    "the user, whatever the skill's trust level, and no setting can switch that off."
)


def fs_tools(*roots: Path) -> tuple[ToolSpec, ...]:
    """The three ``fs.*`` tools, confined to ``roots`` (the skill's ``allowed_paths``).

    Args:
        roots: Every folder the tools may touch. Relative candidates resolve against the first.

    Returns:
        ``(fs.read, fs.write, fs.delete)``, in that order.

    Raises:
        ValueError: no root was given. A binding with no root would be unconfined — the one
            failure mode this module exists to prevent — so it is refused where it is built
            rather than at the first call.
    """
    allowed = tuple(dict.fromkeys(Path(root).expanduser().resolve() for root in roots))
    if not allowed:
        raise ValueError("fs_tools needs at least one root; an unrooted fs tool is unconfined")

    @control_tool(
        name=FS_READ,
        description=_READ_DESCRIPTION,
        capabilities=["fs.read"],
    )
    def read_file(path: str) -> Observation:
        return _read(allowed, path)

    @control_tool(
        name=FS_WRITE,
        description=_WRITE_DESCRIPTION,
        capabilities=["fs.write"],
        destructive=True,
    )
    def write_file(path: str, text: str) -> Observation:
        return _write(allowed, path, text)

    @control_tool(
        name=FS_DELETE,
        description=_DELETE_DESCRIPTION,
        capabilities=["fs.delete"],
        irreversible=True,
    )
    def delete_file(path: str) -> Observation:
        return _delete(allowed, path)

    return tuple(_spec(tool) for tool in (read_file, write_file, delete_file))


# ---------------------------------------------------------------- the three operations


def _read(roots: tuple[Path, ...], path: object) -> Observation:
    confinement = _confine(roots, path)
    if isinstance(confinement, Observation):
        return confinement
    candidate = confinement
    if candidate.is_dir():
        return _error(candidate, "is a directory, not a file")
    try:
        with candidate.open("rb") as handle:
            raw = handle.read(MAX_READ_BYTES + 1)
    except FileNotFoundError:
        return _error(candidate, "does not exist")
    except OSError as exc:
        return _error(candidate, str(exc))
    truncated = len(raw) > MAX_READ_BYTES
    body = raw[:MAX_READ_BYTES].decode("utf-8", errors="replace")
    return Observation(
        status="ok",
        summary=f"read {len(body)} characters from {candidate.name}",
        data={
            "path": str(candidate),
            "text": body,
            "bytes": min(len(raw), MAX_READ_BYTES),
            "truncated": truncated,
        },
    )


def _write(roots: tuple[Path, ...], path: object, text: object) -> Observation:
    if not isinstance(text, str):
        return Observation(
            status="error",
            summary=f"{FS_WRITE} needs 'text' as a string",
            detail=f"got {type(text).__name__}",
        )
    confinement = _confine(roots, path)
    if isinstance(confinement, Observation):
        return confinement
    candidate = confinement
    if candidate.is_dir():
        return _error(candidate, "is a directory, not a file")
    # Read before the write so the audit can say whether this replaced something.
    overwrote = candidate.is_file()
    payload = text.encode("utf-8")
    try:
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_bytes(payload)
    except OSError as exc:
        return _error(candidate, str(exc))
    return Observation(
        status="ok",
        summary=f"wrote {len(payload)} bytes to {candidate.name}",
        data={"path": str(candidate), "bytes": len(payload), "overwrote": overwrote},
    )


def _delete(roots: tuple[Path, ...], path: object) -> Observation:
    confinement = _confine(roots, path)
    if isinstance(confinement, Observation):
        return confinement
    candidate = confinement
    if candidate.is_dir():
        return _error(candidate, "is a directory; this tool deletes single files only")
    try:
        if not candidate.exists():
            return _error(candidate, "does not exist")
        size = candidate.stat().st_size
        candidate.unlink()
    except FileNotFoundError:
        return _error(candidate, "does not exist")
    except OSError as exc:
        return _error(candidate, str(exc))
    return Observation(
        status="ok",
        summary=f"deleted {candidate.name}",
        data={"path": str(candidate), "bytes": size},
    )


# ---------------------------------------------------------------- containment


def _confine(roots: tuple[Path, ...], path: object) -> Path | Observation:
    """Resolve ``path`` and decide whether it is inside ``roots`` — *before* any I/O.

    Returns:
        The resolved path when it is inside, or the :class:`Observation` that refuses it. One
        value, so "refused" cannot be mistaken for "the file was missing".
    """
    if not isinstance(path, str) or not path.strip():
        return Observation(
            status="error",
            summary="a non-empty 'path' string is required",
            detail=f"got {type(path).__name__}",
        )
    raw = Path(os.path.expandvars(os.path.expanduser(path.strip())))
    if not raw.is_absolute():
        raw = roots[0] / raw
    try:
        resolved = raw.resolve()
    except OSError as exc:
        # An unreadable path (an invalid name, a broken reparse point) is not a path we can
        # prove is inside the root, so it is refused rather than attempted.
        return Observation(
            status="denied",
            summary="refused: the path could not be resolved",
            detail=(
                f"{path!r} could not be resolved ({exc}) and is therefore outside the allowed "
                "folders"
            ),
        )
    if not _within_any(roots, resolved):
        return Observation(
            status="denied",
            summary="refused: the path is outside the skill's allowed folders",
            detail=(
                f"{path.strip()!r} resolves to {resolved}, which is outside "
                f"{', '.join(str(root) for root in roots)}; a skill may only touch the folders it "
                "declared in allowed_paths"
            ),
        )
    return resolved


def _within_any(roots: tuple[Path, ...], candidate: Path) -> bool:
    """Whether ``candidate`` is inside at least one root (both already resolved)."""
    return any(_within(root, candidate) for root in roots)


def _within(root: Path, candidate: Path) -> bool:
    """Whether ``candidate`` is ``root`` or below it, on Windows' terms.

    ``normcase`` lowercases and normalises the separator, and ``commonpath`` compares whole path
    components — so ``C:\\ROOT\\a`` is inside ``C:\\root`` while ``C:\\root-evil\\a`` is not. Both
    paths are resolved by the caller: a junction inside the root that points outside has already
    been replaced by its target here, which is the entire point of resolving first.
    """
    try:
        root_key = os.path.normcase(str(root.resolve()))
        candidate_key = os.path.normcase(str(candidate.resolve()))
    except OSError:  # pragma: no cover - the caller resolves both paths first
        return False
    try:
        return os.path.commonpath([root_key, candidate_key]) == root_key
    except ValueError:
        # Different drives (or a relative path that slipped through): not comparable, not allowed.
        return False


def _error(candidate: Path, detail: str) -> Observation:
    """A failure the skill can read and act on (a typo, a missing file), not a refusal."""
    return Observation(
        status="error",
        summary=f"{candidate.name} {detail}",
        detail=f"{candidate}: {detail}",
    )


def _spec(function: Callable[..., object]) -> ToolSpec:
    """The :class:`ToolSpec` a decorated tool carries (every declaration above is decorated)."""
    spec = spec_of(function)
    if spec is None:  # pragma: no cover - a declaration bug, not a runtime path
        raise ValueError(f"{getattr(function, '__name__', function)!r} carries no ToolSpec")
    return spec
