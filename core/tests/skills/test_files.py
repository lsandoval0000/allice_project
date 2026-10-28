"""Node 1.4 (D4) — the ``fs.*`` tools: declared, bound to a root, and confined to it.

Every containment test here is a way out of a folder that Windows actually offers, not a
hypothetical: ``..`` traversal, an absolute path elsewhere, a ``%USERPROFILE%`` reference, a
junction inside the root that points outside, a case-swapped path (which must still *work* when it
is inside), and a sibling that merely shares a prefix. The tools are also pinned as *tools*: three
specs with one capability each, ``fs.write`` destructive and ``fs.delete`` irreversible, charged
against the step budget, and deliberately absent from the shipped planner set (they have no root
there).
"""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

from allice_core.config import Settings
from allice_core.control.files import (
    FS_DELETE,
    FS_READ,
    FS_TOOL_NAMES,
    FS_WRITE,
    MAX_READ_BYTES,
    fs_tools,
)
from allice_core.control.gate import policy_for
from allice_core.control.planner import _DEFAULT_TOOLS, BUDGETED_CAPABILITIES, _budgeted
from allice_core.control.registry import Observation, Registry, ToolSpec

#: Permissions that let the gate reach the destructive/irreversible rules at all: with
#: ``computerControl`` off every capability is denied before ``fs.*`` is considered.
ALLOWING = Settings(permissions={"computerControl": True})


def _spec(specs: tuple[ToolSpec, ...], name: str) -> ToolSpec:
    for spec in specs:
        if spec.name == name:
            return spec
    raise AssertionError(f"{name} is not among {[spec.name for spec in specs]}")


@pytest.fixture()
def rooted(tmp_path: Path) -> tuple[Path, tuple[ToolSpec, ...]]:
    """A root with a note in it, plus the three tools bound to that root."""
    root = tmp_path / "root"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "today.txt").write_text("hola", encoding="utf-8")
    return root, fs_tools(root)


def _read(specs: tuple[ToolSpec, ...], path: Path | str) -> Observation:
    result = _spec(specs, FS_READ).callable(path=str(path))
    assert isinstance(result, Observation)
    return result


def _write(specs: tuple[ToolSpec, ...], path: Path | str, text: str = "x") -> Observation:
    result = _spec(specs, FS_WRITE).callable(path=str(path), text=text)
    assert isinstance(result, Observation)
    return result


def _delete(specs: tuple[ToolSpec, ...], path: Path | str) -> Observation:
    result = _spec(specs, FS_DELETE).callable(path=str(path))
    assert isinstance(result, Observation)
    return result


# ---------------------------------------------------------------- the declarations


def test_fs_tools_declares_three_specs_each_with_its_own_capability(tmp_path: Path) -> None:
    specs = fs_tools(tmp_path)

    assert [spec.name for spec in specs] == list(FS_TOOL_NAMES)
    for spec in specs:
        assert spec.capabilities == frozenset({spec.name})
        assert spec.description.strip() != ""


def test_the_flags_are_split_so_the_gate_asks_for_both(tmp_path: Path) -> None:
    specs = fs_tools(tmp_path)
    write = _spec(specs, FS_WRITE)
    delete = _spec(specs, FS_DELETE)
    read = _spec(specs, FS_READ)

    assert write.destructive is True
    assert write.irreversible is False
    assert delete.irreversible is True
    assert delete.destructive is False
    assert read.destructive is False
    assert read.irreversible is False
    # With the shipped defaults, both of those answers are "confirm" — a person is asked.
    assert policy_for(write, ALLOWING) == "confirm"
    assert policy_for(delete, ALLOWING) == "confirm"
    assert policy_for(read, ALLOWING) == "allow"
    # And the master switch still rules everything.
    assert policy_for(read, Settings()) == "deny"


def test_every_fs_tool_is_budgeted(tmp_path: Path) -> None:
    """GR-020 charges the capability; the set already lists ``fs.*`` (no edit needed)."""
    for spec in fs_tools(tmp_path):
        assert _budgeted(spec) is True
        assert spec.capabilities <= BUDGETED_CAPABILITIES


def test_no_fs_tool_is_in_the_shipped_planner_set() -> None:
    """They need a root, so they are bound per skill — never registered globally."""
    shipped = {spec.name for spec in _DEFAULT_TOOLS}

    assert shipped & set(FS_TOOL_NAMES) == set()


def test_a_binding_without_a_root_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one root"):
        fs_tools()


def test_the_tools_carry_no_root_in_their_signature(tmp_path: Path) -> None:
    """The root is the binding, not an argument: a skill must not be able to pass its own."""
    for spec in fs_tools(tmp_path):
        assert "root" not in inspect.signature(spec.callable).parameters


# ---------------------------------------------------------------- what works


def test_read_write_and_delete_inside_the_root(rooted: tuple[Path, tuple[ToolSpec, ...]]) -> None:
    root, specs = rooted

    written = _write(specs, root / "notes" / "today.txt", "adiós")
    assert written.status == "ok"
    assert written.data["overwrote"] is True
    read = _read(specs, root / "notes" / "today.txt")
    assert read.status == "ok"
    assert read.data["text"] == "adiós"
    deleted = _delete(specs, root / "notes" / "today.txt")
    assert deleted.status == "ok"
    assert not (root / "notes" / "today.txt").exists()


def test_write_creates_the_parent_folders_inside_the_root(
    rooted: tuple[Path, tuple[ToolSpec, ...]],
) -> None:
    root, specs = rooted

    result = _write(specs, root / "deep" / "er" / "note.txt", "text")

    assert result.status == "ok"
    assert (root / "deep" / "er" / "note.txt").read_text(encoding="utf-8") == "text"


def test_a_relative_path_lands_in_the_first_root(
    rooted: tuple[Path, tuple[ToolSpec, ...]],
) -> None:
    root, specs = rooted

    result = _write(specs, "notes/relative.txt", "here")

    assert result.status == "ok"
    assert (root / "notes" / "relative.txt").is_file()


def test_a_read_is_bounded(rooted: tuple[Path, tuple[ToolSpec, ...]]) -> None:
    root, specs = rooted
    (root / "big.txt").write_bytes(b"a" * (MAX_READ_BYTES + 10))

    result = _read(specs, root / "big.txt")
    text = result.data["text"]

    assert result.status == "ok"
    assert result.data["truncated"] is True
    assert isinstance(text, str)
    assert len(text) == MAX_READ_BYTES


def test_a_missing_file_is_an_error_the_skill_can_read(
    rooted: tuple[Path, tuple[ToolSpec, ...]],
) -> None:
    root, specs = rooted

    result = _read(specs, root / "notes" / "absent.txt")

    assert result.status == "error"
    assert "does not exist" in result.detail


def test_a_directory_is_not_a_file(rooted: tuple[Path, tuple[ToolSpec, ...]]) -> None:
    root, specs = rooted

    assert _read(specs, root / "notes").status == "error"
    assert _delete(specs, root / "notes").status == "error"
    assert (root / "notes").is_dir()


# ---------------------------------------------------------------- containment


def test_traversal_is_refused_before_any_io(rooted: tuple[Path, tuple[ToolSpec, ...]]) -> None:
    root, specs = rooted
    secret = root.parent / "secret.txt"
    secret.write_text("do not read", encoding="utf-8")

    result = _read(specs, str(root / "notes" / ".." / ".." / "secret.txt"))

    assert result.status == "denied"
    assert "outside" in result.summary
    assert "do not read" not in result.detail
    # Proven, not promised: the file is still there and the refusal says where the path landed.
    assert secret.read_text(encoding="utf-8") == "do not read"
    assert "resolves to" in result.detail


def test_an_absolute_path_outside_the_root_is_refused(
    rooted: tuple[Path, tuple[ToolSpec, ...]], tmp_path: Path
) -> None:
    _, specs = rooted
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("mine", encoding="utf-8")

    assert _read(specs, outside).status == "denied"
    assert _write(specs, outside, "clobbered").status == "denied"
    assert outside.read_text(encoding="utf-8") == "mine"
    assert _delete(specs, outside).status == "denied"
    assert outside.is_file()


def test_an_expanded_userprofile_outside_the_root_is_refused(
    rooted: tuple[Path, tuple[ToolSpec, ...]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, specs = rooted
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    (fake_home / "notes.txt").write_text("private", encoding="utf-8")
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    result = _read(specs, "%USERPROFILE%\\notes.txt")

    assert result.status == "denied"
    assert "outside" in result.summary


def test_a_sibling_that_shares_a_prefix_is_refused(
    rooted: tuple[Path, tuple[ToolSpec, ...]], tmp_path: Path
) -> None:
    _, specs = rooted
    sibling = Path(f"{tmp_path / 'root'}-evil")
    sibling.mkdir()
    (sibling / "notes.txt").write_text("nope", encoding="utf-8")

    assert _read(specs, sibling / "notes.txt").status == "denied"


@pytest.mark.skipif(sys.platform != "win32", reason="needs a case-insensitive filesystem")
def test_a_case_swapped_path_inside_the_root_is_allowed(
    rooted: tuple[Path, tuple[ToolSpec, ...]],
) -> None:
    root, specs = rooted

    result = _read(specs, str(root).upper() + "\\NOTES\\today.txt")

    assert result.status == "ok"
    assert result.data["text"] == "hola"


@pytest.mark.skipif(sys.platform != "win32", reason="needs a case-insensitive filesystem")
def test_a_case_swapped_path_outside_the_root_is_refused(
    rooted: tuple[Path, tuple[ToolSpec, ...]], tmp_path: Path
) -> None:
    _, specs = rooted
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("no", encoding="utf-8")

    assert _read(specs, str(outside).upper() + "\\SECRET.TXT").status == "denied"


def test_a_junction_pointing_outside_is_refused(
    rooted: tuple[Path, tuple[ToolSpec, ...]], tmp_path: Path
) -> None:
    root, specs = rooted
    outside = tmp_path / "outside-dir"
    outside.mkdir()
    (outside / "secret.txt").write_text("escaped", encoding="utf-8")
    link = root / "link"
    if not _make_link(link, outside):
        pytest.skip("this machine allows neither a symlink nor a junction")

    read = _read(specs, link / "secret.txt")
    write = _write(specs, link / "new.txt", "escaped")

    assert read.status == "denied"
    assert "resolves to" in read.detail
    assert write.status == "denied"
    assert not (outside / "new.txt").exists()


def test_a_second_root_is_honoured(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    specs = fs_tools(first, second)

    assert _write(specs, second / "note.txt", "ok").status == "ok"
    assert (second / "note.txt").is_file()


async def test_the_registry_dispatches_a_json_shaped_call(
    rooted: tuple[Path, tuple[ToolSpec, ...]],
) -> None:
    """The sandbox speaks kwargs from JSON; a bound registry is how the runner will call it."""
    root, specs = rooted
    registry = Registry()
    registry.register_tools(specs)

    allowed = await registry.dispatch(FS_READ, {"path": str(root / "notes" / "today.txt")})
    refused = await registry.dispatch(FS_READ, {"path": "..\\..\\etc\\passwd"})
    broken = await registry.dispatch(FS_WRITE, {"path": str(root / "a.txt")})

    assert allowed.status == "ok"
    assert allowed.data["text"] == "hola"
    assert refused.status == "denied"
    # A missing required argument is the tool's failure, never a crashed dispatch.
    assert broken.status == "error"


def test_a_missing_path_argument_is_an_error_not_a_crash(
    rooted: tuple[Path, tuple[ToolSpec, ...]],
) -> None:
    _, specs = rooted

    result = _spec(specs, FS_READ).callable(path=42)

    assert isinstance(result, Observation)
    assert result.status == "error"


def test_a_non_string_text_is_refused(rooted: tuple[Path, tuple[ToolSpec, ...]]) -> None:
    root, specs = rooted

    result = _spec(specs, FS_WRITE).callable(path=str(root / "note.txt"), text=None)

    assert isinstance(result, Observation)
    assert result.status == "error"


def _make_link(link: Path, target: Path) -> bool:
    """Create a link to ``target`` at ``link``; junction fallback for unprivileged Windows."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return link.exists()
    except (OSError, NotImplementedError):
        pass
    if sys.platform != "win32":
        return False
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode == 0 and link.exists()
