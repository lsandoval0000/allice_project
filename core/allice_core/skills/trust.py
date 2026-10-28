"""The trust ladder: four levels, one legal direction, and the rule that decides a run.

A skill's trust is a *person's* judgement about a folder of instructions and a script, so the
ladder is deliberately narrow:

* ``draft → reviewed → trusted`` — promotion, one rung at a time, always a person's click.
* ``* → quarantined`` — whatever the level, a policy violation drops it to the terminal one.
* Everything else raises :class:`InvalidTrustTransition`.

There is no ``trusted → reviewed`` on purpose: a demotion path would make "trusted" a soft state
that an attacker (or a bug) could round-trip. ``quarantined`` has exactly **one** way out — a
person's explicit re-arm to ``draft`` (:meth:`TrustStore.rearm`, GR-028) — and it is deliberately
absent from :data:`ALLOWED_TRANSITIONS`: a quarantine that a plain ``set``, a re-scan or a future
seed can lift would not be a quarantine. A re-armed skill starts the ladder again from the bottom,
so its next run asks.

The ladder is persisted in the ``procedural_skills`` table that shipped with schema v1 (its
columns were reserved for this sub-plan, so there is no migration to write), and every statement
goes through :meth:`allice_core.memory.MemoryStore.transaction` — the store's documented write
path — never through the bare connection.

:func:`permission_for` is a module function rather than a method because it is the whole policy in
four branches: it takes a level and the settings document and answers ``refuse``/``confirm``/
``silent``. Keep it total over :data:`TRUST_LEVELS`, so a new level cannot slip in with a default
of "silent".
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, TypeAlias, TypeGuard

from allice_core.config import Settings
from allice_core.memory.db import MemoryStore

if TYPE_CHECKING:
    from allice_core.skills.loader import Skill

__all__ = [
    "ALLOWED_TRANSITIONS",
    "REARM_TARGET",
    "TRUST_LEVELS",
    "InvalidTrustTransition",
    "RunPermission",
    "TrustLevel",
    "TrustRecord",
    "TrustStore",
    "UnknownSkill",
    "is_trust_level",
    "permission_for",
    "silent_run",
]

logger = logging.getLogger(__name__)

#: The four levels, in ladder order (the order the Skills tab lists them in).
TrustLevel: TypeAlias = Literal["draft", "reviewed", "trusted", "quarantined"]

TRUST_LEVELS: Final[tuple[TrustLevel, ...]] = ("draft", "reviewed", "trusted", "quarantined")

#: What :meth:`TrustStore.set` may do: ``draft → reviewed → trusted``, one rung at a time, plus
#: ``* → quarantined``. ``quarantined`` maps to itself so a repeated quarantine (a second
#: violation in the same run, a retried auto-quarantine) is idempotent instead of an error.
#:
#: The one edge out of ``quarantined`` — back to ``draft`` — is **not** here: it is
#: :meth:`TrustStore.rearm`'s alone, so ``set``, ``seed`` and a re-scan can never lift a quarantine.
ALLOWED_TRANSITIONS: Final[dict[TrustLevel, frozenset[TrustLevel]]] = {
    "draft": frozenset({"reviewed", "quarantined"}),
    "reviewed": frozenset({"trusted", "quarantined"}),
    "trusted": frozenset({"quarantined"}),
    "quarantined": frozenset({"quarantined"}),
}

#: Where a re-arm lands: the bottom of the ladder, so the next run asks again (GR-028).
REARM_TARGET: Final[TrustLevel] = "draft"

#: What a run of a skill at a given level may do. Three values, not a boolean: "refuses to run"
#: and "runs but must ask" are different outcomes, and folding them into ``False`` is how a
#: quarantined skill would end up merely asking.
RunPermission: TypeAlias = Literal["refuse", "confirm", "silent"]

#: The columns every read selects, in the order :func:`_record` unpacks them.
_ROW_COLUMNS: Final = "name, path, trust, last_run_at, success_count, fail_count"


class InvalidTrustTransition(ValueError):
    """A transition the ladder does not allow (``draft → trusted``, ``trusted → reviewed``, …).

    Carries the three facts a caller needs to answer the request rather than log it: the skill,
    where it is now and what was asked for. The skills route turns this into a 409, and the message
    is the 409 body: it names the refused pair *and* what the level does allow (or that nothing is
    allowed, which is the quarantined case).
    """

    def __init__(self, name: str, current: TrustLevel, requested: str) -> None:
        # The identity edge (a repeated quarantine) is legal but is not an *option* to offer, so it
        # is left out of the sentence: "only quarantined is allowed" would read as a suggestion.
        others = sorted(
            target for target in ALLOWED_TRANSITIONS.get(current, frozenset()) if target != current
        )
        scope = (
            f"from {current!r} only {', '.join(others)} is allowed"
            if others
            else f"nothing is allowed from {current!r}"
        )
        # A plain set() refused the one edge that exists but is not set()'s to take: say which
        # action does take it, so the 409 is actionable rather than a dead end.
        hint = (
            "; a quarantined skill comes back only through an explicit re-arm"
            if current == "quarantined" and requested == REARM_TARGET
            else ""
        )
        super().__init__(
            f"the skill {name!r} may not go from {current!r} to {requested!r}; {scope}{hint}"
        )
        self.name = name
        self.current = current
        self.requested = requested


class UnknownSkill(KeyError):
    """No ``procedural_skills`` row exists for that name (it was never scanned and seeded)."""


@dataclass(frozen=True, slots=True)
class TrustRecord:
    """One ``procedural_skills`` row: the persisted state of a skill's trust.

    ``path`` stays a string because that is what the column holds; the live folder comes from
    :class:`allice_core.skills.loader.Skill`, and this row is the *record*, not the location.
    """

    name: str
    path: str
    trust: TrustLevel
    last_run_at: float | None = None
    success_count: int = 0
    fail_count: int = 0


def is_trust_level(value: object) -> TypeGuard[TrustLevel]:
    """Whether ``value`` names a level of the ladder (narrows the type for the caller)."""
    return isinstance(value, str) and value in TRUST_LEVELS


def permission_for(level: TrustLevel, settings: Settings) -> RunPermission:
    """What a run at ``level`` may do under ``settings`` — the silent matrix.

    ==============  =======================  ======================================
    Level           ``allowTrustedSilent``   Run
    ==============  =======================  ======================================
    ``draft``       either                   ``confirm`` — every run asks
    ``reviewed``    ``false`` (the default)  ``confirm``
    ``reviewed``    ``true``                 ``silent`` — the person opted in
    ``trusted``     either                   ``silent``
    ``quarantined`` either                   ``refuse``
    ==============  =======================  ======================================

    Irreversible and destructive tool calls inside a *permitted* run still confirm through the
    gate: this answers only whether the run itself has to be approved.
    """
    if level == "quarantined":
        return "refuse"
    if level == "trusted":
        return "silent"
    if level == "reviewed":
        return "silent" if settings.skills.allow_trusted_silent else "confirm"
    return "confirm"


def silent_run(level: TrustLevel, settings: Settings) -> bool:
    """Whether a run at ``level`` may start without asking.

    ``False`` for ``quarantined`` for the same reason it is ``False`` for a ``draft``: this
    boolean cannot say "refuse", so a caller that may also refuse must ask :func:`permission_for`
    instead. The runner does.
    """
    return permission_for(level, settings) == "silent"


class TrustStore:
    """The ladder over ``procedural_skills``: seed, read, promote, quarantine, re-arm, count.

    Every method opens one transaction, so a concurrent scan and a promotion cannot interleave
    into a half-written row; reads go through the same lock rather than the bare connection, which
    is what makes :meth:`get` safe beside a running run.
    """

    def __init__(self, store: MemoryStore) -> None:
        self._store = store

    # ------------------------------------------------------------------ seeding

    def seed(self, skills: Iterable[Skill]) -> int:
        """Insert a row for every scanned skill; **never** overwrite an existing level.

        The front matter's ``trust`` seeds exactly once: it is the author's declaration, not an
        override, so re-scanning after a person promoted the skill (or after a violation
        quarantined it) must not move it back. Only ``path`` is refreshed, so a relocated data
        home keeps the row honest.

        Returns:
            How many rows were created (a second scan of the same folders returns ``0``).
        """
        created = 0
        with self._store.transaction() as conn:
            known = {
                row[0] for row in conn.execute("SELECT name FROM procedural_skills").fetchall()
            }
            for skill in skills:
                if skill.name in known:
                    conn.execute(
                        "UPDATE procedural_skills SET path = ? WHERE name = ?",
                        (str(skill.path), skill.name),
                    )
                    continue
                conn.execute(
                    "INSERT INTO procedural_skills (name, path, trust) VALUES (?, ?, ?)",
                    (skill.name, str(skill.path), skill.trust),
                )
                created += 1
        return created

    # ------------------------------------------------------------------ reads

    def get(self, name: str) -> TrustRecord | None:
        """The row for ``name``, or ``None`` when the skill was never seeded."""
        with self._store.transaction() as conn:
            return _fetch(conn, name)

    def list(self) -> tuple[TrustRecord, ...]:
        """Every row, by name (a stable order across scans, which is what the tab renders)."""
        with self._store.transaction() as conn:
            rows = conn.execute(
                f"SELECT {_ROW_COLUMNS} FROM procedural_skills ORDER BY name"
            ).fetchall()
        return tuple(_record(row) for row in rows)

    def run_permission(self, name: str, settings: Settings) -> RunPermission:
        """What a run of ``name`` may do now.

        An unseeded skill answers ``confirm``: the ladder's unknown is a person's decision, never
        a silent run.
        """
        record = self.get(name)
        if record is None:
            return "confirm"
        return permission_for(record.trust, settings)

    # ------------------------------------------------------------------ writes

    def set(self, name: str, level: TrustLevel) -> TrustRecord:
        """Move ``name`` to ``level`` if the ladder allows it; return the new row.

        Raises:
            UnknownSkill: no row exists — seeding is :meth:`seed`'s job, and the ladder never
                invents a skill.
            InvalidTrustTransition: the ladder has no such edge.
        """
        with self._store.transaction() as conn:
            row = _fetch(conn, name)
            if row is None:
                raise UnknownSkill(name)
            if level not in ALLOWED_TRANSITIONS[row.trust]:
                raise InvalidTrustTransition(name, row.trust, level)
            if level != row.trust:
                conn.execute(
                    "UPDATE procedural_skills SET trust = ? WHERE name = ?", (level, name)
                )
                row = _fetch(conn, name)
                if row is None:  # pragma: no cover - the row was just written under the lock
                    raise UnknownSkill(name)
        logger.info("skill %s is now %s", name, level)
        return row

    def rearm(self, name: str) -> TrustRecord:
        """Bring a quarantined skill back to ``draft`` — the one user entry point (GR-028).

        This is the *only* code path that leaves ``quarantined``, and it exists because a
        quarantine is otherwise permanent by design: a skill the person edited and wants to try
        again would have no way back. Re-arming lands on ``draft``, never on the level it held
        before, so the next run asks again and the ladder is walked from the bottom — a re-arm
        cannot restore a silent run.

        Raises:
            UnknownSkill: no row exists (nothing was ever scanned under that name).
            InvalidTrustTransition: the skill is not quarantined, so there is nothing to re-arm.
        """
        with self._store.transaction() as conn:
            row = _fetch(conn, name)
            if row is None:
                raise UnknownSkill(name)
            if row.trust != "quarantined":
                raise InvalidTrustTransition(name, row.trust, REARM_TARGET)
            conn.execute(
                "UPDATE procedural_skills SET trust = ? WHERE name = ?", (REARM_TARGET, name)
            )
            rearmed = _fetch(conn, name)
            if rearmed is None:  # pragma: no cover - the row was just written under the lock
                raise UnknownSkill(name)
        logger.info("skill %s was re-armed and is %s again", name, REARM_TARGET)
        return rearmed

    def quarantine(self, name: str, *, path: Path | None = None) -> TrustRecord:
        """Force the terminal level, whatever the skill's current one.

        Unlike :meth:`set` this can create the row, and only when ``path`` is given: an
        auto-quarantine is a security action, so it must not fail because the row is missing (a
        violation detected before the next scan is exactly when it matters most). Without a path
        the skill must already exist.
        """
        with self._store.transaction() as conn:
            row = _fetch(conn, name)
            if row is None:
                if path is None:
                    raise UnknownSkill(name)
                conn.execute(
                    "INSERT INTO procedural_skills (name, path, trust)"
                    " VALUES (?, ?, 'quarantined')",
                    (name, str(path)),
                )
            elif row.trust != "quarantined":
                conn.execute(
                    "UPDATE procedural_skills SET trust = 'quarantined' WHERE name = ?", (name,)
                )
            quarantined = _fetch(conn, name)
            if quarantined is None:  # pragma: no cover - the row exists by construction
                raise UnknownSkill(name)
        logger.warning("skill %s was quarantined", name)
        return quarantined

    def record_run(self, name: str, *, ok: bool) -> TrustRecord:
        """Count one finished run and stamp it, atomically with both counters.

        Raises:
            UnknownSkill: no row exists (a run always starts from a scanned skill).
        """
        stamp = time.time()
        with self._store.transaction() as conn:
            if _fetch(conn, name) is None:
                raise UnknownSkill(name)
            conn.execute(
                "UPDATE procedural_skills SET last_run_at = ?,"
                " success_count = success_count + ?, fail_count = fail_count + ?"
                " WHERE name = ?",
                (stamp, 1 if ok else 0, 0 if ok else 1, name),
            )
            row = _fetch(conn, name)
            if row is None:  # pragma: no cover - the row was just updated under the lock
                raise UnknownSkill(name)
        return row


def _fetch(conn: sqlite3.Connection, name: str) -> TrustRecord | None:
    """Read one row on an already-open transaction."""
    row = conn.execute(
        f"SELECT {_ROW_COLUMNS} FROM procedural_skills WHERE name = ?", (name,)
    ).fetchone()
    return None if row is None else _record(row)


def _record(row: tuple[object, ...]) -> TrustRecord:
    """Turn one ``procedural_skills`` row into a :class:`TrustRecord`.

    An unrecognised ``trust`` value (a hand-edited database, a future level) reads as ``draft``:
    the conservative *and recoverable* end of the ladder. Reading it as ``trusted`` would be the
    bug this module exists to prevent, and reading it as ``quarantined`` would be a one-way trap
    for a row nobody deliberately quarantined.
    """
    trust: TrustLevel = row[2] if is_trust_level(row[2]) else "draft"
    last_run = row[3]
    return TrustRecord(
        name=_text(row[0]),
        path=_text(row[1]),
        trust=trust,
        last_run_at=float(last_run) if isinstance(last_run, int | float) else None,
        success_count=_count(row[4]),
        fail_count=_count(row[5]),
    )


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _count(value: object) -> int:
    return int(value) if isinstance(value, int | float) else 0
