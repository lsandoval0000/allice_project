"""Node 1.3 (a) — ``SkillLibrary``: the folder scan merged with the trust ladder.

The three properties this file insists on:

* **The folders are the list.** A second ``list()`` sees a skill that appeared and loses one that
  was deleted — the tab never draws a stale library.
* **The row is the level.** The front matter declares a starting point once; every later read
  reports what the database says, and a promotion survives the next scan.
* **Only the ladder changes trust.** ``set_trust`` is the ladder's ``set`` and ``rearm`` is its
  only exit from quarantine (GR-028); an illegal edge raises with the pair named, and nothing is
  written.

The reveal path is tested with ``os.startfile`` replaced by a recorder, so no test opens a window;
what it proves is that the *library root* — and only it — is handed to the shell, and that a fresh
install gets the folder created first.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from allice_core.memory.db import MemoryStore
from allice_core.skills.library import (
    SkillLibrary,
    SkillLibraryUnavailable,
)
from allice_core.skills.loader import SKILL_FILE_NAME
from allice_core.skills.trust import InvalidTrustTransition, TrustLevel, TrustStore, UnknownSkill

#: ``core/tests/skills/test_library.py`` → ``core/tests/skills/fixtures``.
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _write(
    root: Path,
    name: str,
    *,
    trust: str = "draft",
    capabilities: str = "",
    body: str = "Do the thing.",
) -> Path:
    """Write one skill folder into ``root`` and return it."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    declared = f"capabilities: [{capabilities}]\n" if capabilities else ""
    (folder / SKILL_FILE_NAME).write_text(
        f"---\nname: {name}\ndescription: {name} does one thing.\ntrust: {trust}\n"
        f"{declared}---\n{body}\n",
        encoding="utf-8",
    )
    return folder


@pytest.fixture()
def store(tmp_path: Path) -> Iterator[MemoryStore]:
    """A database in the test's own folder — never ``%APPDATA%``."""
    opened = MemoryStore.open(tmp_path / "allice.db")
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    """An empty library root (a fresh install)."""
    return tmp_path / "skills"


@pytest.fixture()
def library(root: Path, store: MemoryStore) -> SkillLibrary:
    return SkillLibrary(root, TrustStore(store))


# ---------------------------------------------------------------- reads


def test_list_merges_the_folder_with_its_trust_row(library: SkillLibrary, root: Path) -> None:
    _write(root, "note-writer", trust="reviewed", capabilities="uia.read, input.send")

    entries = library.list()

    assert [entry.name for entry in entries] == ["note-writer"]
    entry = entries[0]
    assert entry.trust == "reviewed"
    assert entry.capabilities == ("input.send", "uia.read")  # sorted, from the closed nine
    assert entry.entry is None  # an instructions-only skill
    assert entry.path == str((root / "note-writer").resolve())
    assert entry.last_run_at is None
    assert (entry.success_count, entry.fail_count) == (0, 0)
    assert entry.description == "note-writer does one thing."


def test_the_level_in_force_is_the_row_not_the_declaration(
    library: SkillLibrary, root: Path
) -> None:
    _write(root, "grown", trust="reviewed")
    assert library.list()[0].trust == "reviewed"

    library.set_trust("grown", "trusted")

    # The declaration still says ``reviewed``; the library reports the database.
    assert "trust: reviewed" in (root / "grown" / SKILL_FILE_NAME).read_text(encoding="utf-8")
    assert library.list()[0].trust == "trusted"


def test_list_rescans_on_every_call(library: SkillLibrary, root: Path) -> None:
    _write(root, "first")
    assert [entry.name for entry in library.list()] == ["first"]

    _write(root, "second")
    assert [entry.name for entry in library.list()] == ["first", "second"]

    shutil.rmtree(root / "first")
    assert [entry.name for entry in library.list()] == ["second"]


def test_a_broken_skill_folder_is_not_listed_and_does_not_raise(
    library: SkillLibrary, root: Path
) -> None:
    _write(root, "working")
    shutil.copytree(FIXTURES / "bad-capability", root / "bad-capability")

    assert [entry.name for entry in library.list()] == ["working"]


def test_the_loader_fields_are_reported_as_the_loader_resolved_them(
    library: SkillLibrary, root: Path
) -> None:
    shutil.copytree(FIXTURES / "good", root / "good")

    entry = library.list()[0]

    assert entry.name == "good"
    assert entry.trust == "reviewed"  # the fixture's declaration, seeded once
    assert entry.entry == str((root / "good" / "scripts" / "main.py").resolve())
    assert entry.capabilities == ("fs.write", "uia.read")


def test_the_run_counters_and_stamp_come_from_the_row(
    library: SkillLibrary, root: Path, store: MemoryStore
) -> None:
    _write(root, "counted")
    library.list()  # seeds the row
    TrustStore(store).record_run("counted", ok=True)

    entry = library.list()[0]

    assert (entry.success_count, entry.fail_count) == (1, 0)
    assert entry.last_run_at is not None


# ---------------------------------------------------------------- the ladder


def test_a_promotion_through_the_library_shows_on_the_next_list(
    library: SkillLibrary, root: Path
) -> None:
    _write(root, "promoted")

    updated = library.set_trust("promoted", "reviewed")

    assert updated.trust == "reviewed"
    assert library.list()[0].trust == "reviewed"


@pytest.mark.parametrize(("current", "target"), [("draft", "trusted"), ("trusted", "reviewed")])
def test_the_library_refuses_a_transition_the_ladder_does_not_have(
    library: SkillLibrary, root: Path, current: TrustLevel, target: TrustLevel
) -> None:
    _write(root, "stuck", trust=current)
    library.list()

    with pytest.raises(InvalidTrustTransition) as raised:
        library.set_trust("stuck", target)

    assert raised.value.current == current
    assert raised.value.requested == target
    assert library.list()[0].trust == current


def test_quarantined_to_draft_is_the_rearms_to_take(library: SkillLibrary, root: Path) -> None:
    """GR-028: the ordinary trust action cannot lift a quarantine, the re-arm can."""
    _write(root, "burned", trust="trusted")
    library.list()
    assert library.set_trust("burned", "quarantined").trust == "quarantined"

    with pytest.raises(InvalidTrustTransition) as refused:
        library.set_trust("burned", "draft")
    assert "explicit re-arm" in str(refused.value)
    assert library.list()[0].trust == "quarantined"

    assert library.rearm("burned").trust == "draft"
    assert library.list()[0].trust == "draft"


def test_rearm_refuses_a_skill_that_is_not_quarantined(
    library: SkillLibrary, root: Path
) -> None:
    _write(root, "healthy", trust="reviewed")
    library.list()

    with pytest.raises(InvalidTrustTransition) as refused:
        library.rearm("healthy")

    assert refused.value.requested == "draft"
    assert library.list()[0].trust == "reviewed"


def test_both_writes_refuse_a_name_that_is_not_a_folder(
    library: SkillLibrary, root: Path
) -> None:
    _write(root, "real")

    with pytest.raises(UnknownSkill):
        library.set_trust("ghost", "reviewed")
    with pytest.raises(UnknownSkill):
        library.rearm("ghost")


def test_a_stale_row_for_a_deleted_folder_is_not_writable(
    library: SkillLibrary, root: Path
) -> None:
    """The folder is the identity: once deleted, its leftover row cannot be promoted."""
    _write(root, "gone")
    library.list()
    shutil.rmtree(root / "gone")

    with pytest.raises(UnknownSkill):
        library.set_trust("gone", "reviewed")
    assert library.list() == ()


# ---------------------------------------------------------------- status


def test_status_is_available_for_a_root_that_does_not_exist_yet(
    library: SkillLibrary, root: Path
) -> None:
    status = library.status()

    assert status.available is True
    assert status.detail is None
    assert status.root == str(root)
    assert not root.exists()  # status never creates the folder


def test_an_unreadable_trust_table_is_reported_as_a_value(store: MemoryStore, root: Path) -> None:
    library = SkillLibrary(root, TrustStore(store))
    store.close()

    status = library.status()
    assert status.available is False
    assert status.detail is not None
    assert "trust table" in status.detail
    with pytest.raises(SkillLibraryUnavailable):
        library.list()


# ---------------------------------------------------------------- reveal


def test_reveal_creates_the_folder_and_opens_exactly_that_folder(
    library: SkillLibrary, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)

    revealed = library.reveal()

    assert root.is_dir()
    assert revealed == root
    assert opened == [str(root)]


def test_reveal_reports_a_folder_it_cannot_create(
    tmp_path: Path, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A *file* where the folder belongs: ``mkdir`` cannot win, and the answer must be a value.
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("occupied", encoding="utf-8")
    library = SkillLibrary(blocked, TrustStore(store))
    monkeypatch.setattr(os, "startfile", lambda _: None, raising=False)

    with pytest.raises(SkillLibraryUnavailable) as raised:
        library.reveal()

    assert "could not be created" in str(raised.value)
