"""Node 1.2 — the trust ladder: legal edges, persistence, seeding and the silent matrix.

The ladder is the *only* thing standing between a generated skill and a silent run, so these tests
are exhaustive over the transition table (16 pairs, plus the one re-arm edge outside it), and they
insist on the two properties a state machine usually loses under pressure:

* **Persisted, not remembered.** A fresh :class:`TrustStore` over the same database answers the same
  levels, because the rows live in ``procedural_skills`` (schema v1, no migration).
* **Seeded once.** The front matter declares a starting level; re-scanning must never overwrite a
  person's promotion or an automatic quarantine.

The silent matrix is asserted cell by cell — including the two cells where the settings flag must
*not* matter — because "reviewed runs silently when the flag is on" is easy to write and easy to get
backwards for ``draft``.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from allice_core.config import Settings
from allice_core.memory.db import MemoryStore
from allice_core.skills.loader import SKILL_FILE_NAME, Skill, scan
from allice_core.skills.trust import (
    ALLOWED_TRANSITIONS,
    REARM_TARGET,
    TRUST_LEVELS,
    InvalidTrustTransition,
    RunPermission,
    TrustLevel,
    TrustStore,
    UnknownSkill,
    is_trust_level,
    permission_for,
    silent_run,
)

#: ``core/tests/skills/test_trust.py`` → ``core/tests/skills/fixtures``.
FIXTURES = Path(__file__).resolve().parent / "fixtures"

#: The flag off, which is what a fresh document carries.
CONSERVATIVE = Settings()
#: The flag on: the only opt-in that makes ``reviewed`` silent.
PERMISSIVE = Settings(skills={"allowTrustedSilent": True})


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    """A database inside the test's own data home (never the real ``%APPDATA%``)."""
    return tmp_path / "allice.db"


@pytest.fixture()
def store(db_path: Path) -> Iterator[MemoryStore]:
    opened = MemoryStore.open(db_path)
    try:
        yield opened
    finally:
        opened.close()


def _skill(root: Path, name: str, trust: TrustLevel = "draft") -> Skill:
    """A scanned-skill stand-in: only the fields seeding reads are meaningful."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    return Skill(
        name=name,
        description=f"{name} test fixture",
        path=folder,
        skill_file=folder / SKILL_FILE_NAME,
        trust=trust,
    )


# ---------------------------------------------------------------- the transition table


@pytest.mark.parametrize(
    ("current", "requested"),
    [(current, requested) for current in TRUST_LEVELS for requested in TRUST_LEVELS],
)
def test_the_ladder_allows_exactly_the_documented_edges(
    store: MemoryStore, tmp_path: Path, current: TrustLevel, requested: TrustLevel
) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "sample", trust=current)])

    if requested in ALLOWED_TRANSITIONS[current]:
        assert ladder.set("sample", requested).trust == requested
    else:
        with pytest.raises(InvalidTrustTransition) as raised:
            ladder.set("sample", requested)
        assert raised.value.current == current
        assert raised.value.requested == requested
        # A refused transition writes nothing.
        unchanged = ladder.get("sample")
        assert unchanged is not None
        assert unchanged.trust == current


def test_a_skill_cannot_skip_a_rung(store: MemoryStore, tmp_path: Path) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "skippy")])

    with pytest.raises(InvalidTrustTransition) as raised:
        ladder.set("skippy", "trusted")

    assert "may not go from 'draft' to 'trusted'" in str(raised.value)


def test_quarantine_is_terminal(store: MemoryStore, tmp_path: Path) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "burned", trust="trusted")])

    assert ladder.set("burned", "quarantined").trust == "quarantined"
    with pytest.raises(InvalidTrustTransition):
        ladder.set("burned", "trusted")
    # Quarantining twice is idempotent, not an error.
    assert ladder.quarantine("burned").trust == "quarantined"


# ---------------------------------------------------------------- the one re-arm edge (GR-028)


def test_a_quarantine_is_lifted_only_by_an_explicit_rearm(
    store: MemoryStore, tmp_path: Path
) -> None:
    """``quarantined → draft`` is a real edge, but ``set`` is not the door (GR-028)."""
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "burned", trust="trusted")])
    ladder.set("burned", "quarantined")

    with pytest.raises(InvalidTrustTransition) as refused:
        ladder.set("burned", "draft")
    assert refused.value.current == "quarantined"
    assert refused.value.requested == "draft"
    assert "only through an explicit re-arm" in str(refused.value)
    unchanged = ladder.get("burned")
    assert unchanged is not None
    assert unchanged.trust == "quarantined"

    # The dedicated entry point is the one that takes the edge, and it lands on ``draft``.
    assert ladder.rearm("burned").trust == "draft"
    rearmed = ladder.get("burned")
    assert rearmed is not None
    assert rearmed.trust == "draft"


def test_the_rearm_edge_is_absent_from_the_set_table() -> None:
    """The table ``set`` honours stays exactly the 16 cells 1.2 shipped."""
    assert ALLOWED_TRANSITIONS["quarantined"] == frozenset({"quarantined"})
    assert REARM_TARGET == "draft"
    assert sum(len(targets) for targets in ALLOWED_TRANSITIONS.values()) == 6


def test_rearm_lands_on_the_bottom_rung_never_the_previous_level(
    store: MemoryStore, tmp_path: Path
) -> None:
    """A re-armed skill must ask again: restoring ``trusted`` would make quarantine reversible."""
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "formerly-trusted", trust="trusted")])
    ladder.set("formerly-trusted", "quarantined")

    rearmed = ladder.rearm("formerly-trusted")

    assert rearmed.trust == "draft"
    assert permission_for(rearmed.trust, PERMISSIVE) == "confirm"
    # And the ladder walks up from there, one rung at a time.
    assert ladder.set("formerly-trusted", "reviewed").trust == "reviewed"


@pytest.mark.parametrize("current", ["draft", "reviewed", "trusted"])
def test_rearm_refuses_a_skill_that_is_not_quarantined(
    store: MemoryStore, tmp_path: Path, current: TrustLevel
) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "unburned", trust=current)])

    with pytest.raises(InvalidTrustTransition) as refused:
        ladder.rearm("unburned")

    assert refused.value.current == current
    assert refused.value.requested == REARM_TARGET
    unchanged = ladder.get("unburned")
    assert unchanged is not None
    assert unchanged.trust == current


def test_rearm_never_invents_a_skill(store: MemoryStore) -> None:
    with pytest.raises(UnknownSkill):
        TrustStore(store).rearm("ghost")


def test_the_ladder_never_invents_a_skill(store: MemoryStore) -> None:
    ladder = TrustStore(store)

    with pytest.raises(UnknownSkill):
        ladder.set("ghost", "reviewed")
    with pytest.raises(UnknownSkill):
        ladder.quarantine("ghost")
    with pytest.raises(UnknownSkill):
        ladder.record_run("ghost", ok=True)


def test_quarantine_can_create_the_row_when_the_path_is_known(store: MemoryStore) -> None:
    """A violation found before the next scan must still be able to quarantine (fail closed)."""
    ladder = TrustStore(store)

    record = ladder.quarantine("late", path=Path("C:/who/knows/late"))

    assert record.trust == "quarantined"
    assert record.path == str(Path("C:/who/knows/late"))


# ---------------------------------------------------------------- persistence


def test_a_level_survives_a_new_store_over_the_same_database(db_path: Path, tmp_path: Path) -> None:
    first = MemoryStore.open(db_path)
    try:
        ladder = TrustStore(first)
        ladder.seed([_skill(tmp_path / "lib", "kept")])
        ladder.set("kept", "reviewed")
        ladder.set("kept", "trusted")
    finally:
        first.close()

    second = MemoryStore.open(db_path)
    try:
        restated = TrustStore(second).get("kept")
        assert restated is not None
        assert restated.trust == "trusted"
    finally:
        second.close()


def test_the_write_path_does_not_change_the_schema(store: MemoryStore, tmp_path: Path) -> None:
    """``procedural_skills`` shipped in schema v1; writing rows must not bump the version."""
    TrustStore(store).seed([_skill(tmp_path / "lib", "shaped")])

    assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 1


# ---------------------------------------------------------------- seeding


def test_seeding_creates_a_row_per_skill_once(store: MemoryStore, tmp_path: Path) -> None:
    ladder = TrustStore(store)
    skills = [_skill(tmp_path / "lib", "one", trust="reviewed"), _skill(tmp_path / "lib", "two")]

    assert ladder.seed(skills) == 2
    assert ladder.seed(skills) == 0
    assert [record.name for record in ladder.list()] == ["one", "two"]
    assert [record.trust for record in ladder.list()] == ["reviewed", "draft"]


def test_seeding_never_overwrites_a_promoted_or_quarantined_level(
    store: MemoryStore, tmp_path: Path
) -> None:
    ladder = TrustStore(store)
    declared = _skill(tmp_path / "lib", "grown", trust="draft")
    ladder.seed([declared])
    ladder.set("grown", "reviewed")
    ladder.set("grown", "trusted")

    ladder.seed([declared])

    record = ladder.get("grown")
    assert record is not None
    assert record.trust == "trusted"

    # The second half the name claims: the same re-scan does not lift a quarantine either, even
    # when the folder now declares ``trusted`` — GR-028 makes ``rearm`` the only door.
    ladder.set("grown", "quarantined")
    assert ladder.seed([_skill(tmp_path / "lib", "grown", trust="trusted")]) == 0
    quarantined = ladder.get("grown")
    assert quarantined is not None
    assert quarantined.trust == "quarantined"
    # ...and the level in force still refuses to run, even with the opt-in flag on.
    assert ladder.run_permission("grown", PERMISSIVE) == "refuse"


def test_seeding_refreshes_the_path_of_an_existing_row(store: MemoryStore, tmp_path: Path) -> None:
    """A relocated data home must not leave the row pointing at the old folder."""
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "old-home", "moved")])

    ladder.seed([_skill(tmp_path / "new-home", "moved")])

    record = ladder.get("moved")
    assert record is not None
    assert record.path == str((tmp_path / "new-home" / "moved").resolve())


def test_a_first_scan_seeds_the_level_the_front_matter_declares(
    store: MemoryStore, tmp_path: Path
) -> None:
    """End to end through the loader: the fixture declares ``reviewed`` and the row says so."""
    library = tmp_path / "lib"
    shutil.copytree(FIXTURES / "good", library / "good")

    skills, errors = scan(library)
    ladder = TrustStore(store)
    created = ladder.seed(skills)

    assert errors == ()
    assert created == 1
    record = ladder.get("good")
    assert record is not None
    assert record.trust == "reviewed"
    assert record.path == str((library / "good").resolve())


# ---------------------------------------------------------------- the silent matrix


@pytest.mark.parametrize(
    ("level", "settings", "expected"),
    [
        ("draft", CONSERVATIVE, "confirm"),
        ("draft", PERMISSIVE, "confirm"),
        ("reviewed", CONSERVATIVE, "confirm"),
        ("reviewed", PERMISSIVE, "silent"),
        ("trusted", CONSERVATIVE, "silent"),
        ("trusted", PERMISSIVE, "silent"),
        ("quarantined", CONSERVATIVE, "refuse"),
        ("quarantined", PERMISSIVE, "refuse"),
    ],
)
def test_the_silent_matrix(
    level: TrustLevel, settings: Settings, expected: RunPermission
) -> None:
    assert permission_for(level, settings) == expected
    assert silent_run(level, settings) is (expected == "silent")


def test_the_flag_ships_off_so_reviewed_still_asks() -> None:
    assert Settings().skills.allow_trusted_silent is False
    assert permission_for("reviewed", Settings()) == "confirm"


def test_an_unseeded_skill_is_a_confirmation_never_a_silent_run(store: MemoryStore) -> None:
    assert TrustStore(store).run_permission("never-scanned", PERMISSIVE) == "confirm"


def test_the_store_reads_the_matrix_from_the_persisted_level(
    store: MemoryStore, tmp_path: Path
) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "trusted-one", trust="trusted")])

    assert ladder.run_permission("trusted-one", CONSERVATIVE) == "silent"


# ---------------------------------------------------------------- run counters


def test_a_run_stamps_the_row_and_counts_the_outcome(store: MemoryStore, tmp_path: Path) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "counted")])

    after_success = ladder.record_run("counted", ok=True)
    after_failure = ladder.record_run("counted", ok=False)

    assert after_success.success_count == 1
    assert after_success.fail_count == 0
    assert after_success.last_run_at is not None
    assert after_failure.success_count == 1
    assert after_failure.fail_count == 1


# ---------------------------------------------------------------- defensive reads


def test_a_hand_edited_level_reads_as_the_conservative_recoverable_one(
    store: MemoryStore, tmp_path: Path
) -> None:
    ladder = TrustStore(store)
    ladder.seed([_skill(tmp_path / "lib", "typo")])
    # Tests are the documented exception to "don't write through the connection" (memory/db.py).
    store.connection.execute("UPDATE procedural_skills SET trust = 'truested' WHERE name = 'typo'")
    store.connection.commit()

    record = ladder.get("typo")

    assert record is not None
    assert record.trust == "draft"
    assert permission_for(record.trust, PERMISSIVE) == "confirm"


@pytest.mark.parametrize("value", ["draft", "reviewed", "trusted", "quarantined"])
def test_is_trust_level_accepts_exactly_the_four(value: str) -> None:
    assert is_trust_level(value) is True


@pytest.mark.parametrize("value", ["Draft", "trust", "", " trusted", 1, None])
def test_is_trust_level_refuses_anything_else(value: object) -> None:
    assert is_trust_level(value) is False
