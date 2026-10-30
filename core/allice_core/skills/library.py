"""The skills library: what is on disk, merged with what the ladder remembers about it.

The settings window's Skills tab asks this object, and the ``/skills/*`` routes are thin wrappers
around it. Three properties shape it:

* **The folders are the list.** :meth:`SkillLibrary.list` re-scans ``<data home>/skills`` on every
  call — a skill the user just dropped in appears without a restart, and one they deleted disappears
  — and then merges each :class:`~allice_core.skills.loader.Skill` with its trust row. The front
  matter declares a *starting* level; the database is what is in force after the first scan.
  :meth:`skills` and :meth:`get` are the same scan without the merge: the chat router reads
  descriptions there, because matching must not depend on the trust table.
* **The database is the ladder.** Trust lives in ``procedural_skills`` (schema v1, no migration),
  reached only through :class:`~allice_core.skills.trust.TrustStore`. A broken or closed store is
  reported as :class:`SkillLibraryUnavailable` — a value the route turns into ``available: false``
  with the reason — never as a half-drawn list of levels.
* **Trust changes are the ladder's decision, not this module's.** :meth:`set_trust` calls
  ``TrustStore.set``, which raises :class:`~allice_core.skills.trust.InvalidTrustTransition` for
  every edge the ladder does not have (including ``quarantined → draft``, which is only
  :meth:`rearm`'s to take — GR-028). This module adds no edges of its own.

:meth:`reveal` is the one write to the filesystem: it opens the library folder in the person's file
manager. That is a person's own click in their own settings window on a folder the sidecar computed
(:func:`allice_core.paths.skills_dir`), not a capability call — no tool, no gate, no arbitrary path.
It creates the folder when it is missing so the button also works on a fresh install, where no skill
has been accepted yet.

A folder that holds a broken ``SKILL.md`` is not listed and does not raise (the loader answers it as
an error value); it is logged, because the alternative — one typo hiding every other skill or
emptying the tab — is worse. Surfacing those errors in the tab is a later concern, not this node's
response shape.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from allice_core.skills.loader import Skill, scan
from allice_core.skills.trust import TrustLevel, TrustRecord, TrustStore, UnknownSkill

__all__ = [
    "DryRunBlocked",
    "ProposalGate",
    "SkillEntry",
    "SkillLibrary",
    "SkillLibraryStatus",
    "SkillLibraryUnavailable",
]

logger = logging.getLogger(__name__)

#: The detail a route shows when the trust table cannot be read (a locked or corrupt database).
_STORAGE_FAILURE: Final = "the skills trust table in the memory database could not be read"


class SkillLibraryUnavailable(RuntimeError):
    """The library cannot answer right now (unreadable trust table, no file manager, …).

    The routes translate this into ``available: false`` with ``str(exc)`` as the detail, which is
    the same degrade shape ``/memory/*`` uses: a feature that is off or broken is a state the tab
    draws, not a 500.
    """


class ProposalGate(Protocol):
    """What the library needs from the review queue: which of its skills a dry run blocks (8.2).

    Structural on purpose. ``proposer`` builds a reviewer over a library, so the library cannot
    import ``proposer`` without a cycle; a protocol keeps the dependency pointing one way and still
    lets a test hand in a two-line fake instead of a real queue. ``Mapping`` is *skill name* →
    the blocking sentence :func:`allice_core.skills.proposer.dry_run_block` produced.
    """

    def dry_run_blocks(self) -> Mapping[str, str]: ...


class DryRunBlocked(RuntimeError):
    """A promotion to ``trusted`` was refused because the skill's proposal failed its dry run.

    A 409 at the route, and deliberately *not* :class:`InvalidTrustTransition`: the ladder has the
    ``reviewed → trusted`` edge, and this refusal comes from the skill's own history instead
    (GR-035, node 8.2). Nothing is written when it is raised.
    """



@dataclass(frozen=True, slots=True)
class SkillLibraryStatus:
    """Whether the library can answer, and why not when it cannot.

    ``root`` is always reported — even when the trust table is unreadable — because the folder is
    still the place the person has to look at, and the tab shows it beside the reveal button.
    """

    available: bool
    detail: str | None
    root: str


@dataclass(frozen=True, slots=True)
class SkillEntry:
    """One skill as the tab draws it: the folder's declaration merged with its trust row.

    ``trust`` is the level **in force** (the database row), not the front matter's declared one.
    ``capabilities`` is a sorted tuple of the closed-nine literals; ``entry`` and ``path`` are
    absolute strings because that is what the loader resolved, and the tab shows them as the places
    a person has to look at.

    ``blocked_reason`` is why the skill's originating proposal may not run — a dry run that failed,
    timed out or was refused as a violation (GR-035, node 8.2). ``None`` is the ordinary case; a
    reason on a ``trusted`` row means the scan has just quarantined it, and the tab draws it.
    """

    name: str
    description: str
    trust: TrustLevel
    capabilities: tuple[str, ...]
    last_run_at: float | None
    success_count: int
    fail_count: int
    entry: str | None
    path: str
    blocked_reason: str | None = None

    @property
    def dry_run_blocked(self) -> bool:
        """Whether a failed dry run is on record for this skill (the wire's ``dryRunBlocked``)."""
        return self.blocked_reason is not None


class SkillLibrary:
    """The library root plus the trust ladder over it — everything the Skills routes need.

    Constructing this touches nothing: the root is computed (never created) and the store is
    borrowed from the memory service, so building an app costs no I/O.

    ``proposals`` is the review queue the dry-run rule reads (node 8.2). It is optional — a library
    with no queue (a hand-built one in a test, a skill dropped in by hand) simply has no opinions
    about dry runs — and it is **injected**, never opened here: the proposals folder belongs to
    :class:`~allice_core.skills.proposer.ProposalReviewer`, and a second reader would be a second
    source of truth. :meth:`attach_proposals` is how production wires it.
    """

    def __init__(
        self,
        root: Path,
        trust_store: TrustStore,
        *,
        proposals: ProposalGate | None = None,
    ) -> None:
        self._root = Path(root)
        self._trust = trust_store
        self._proposals = proposals

    def attach_proposals(self, queue: ProposalGate) -> None:
        """Wire the review queue this library checks before trusting (or keeping trusted) a skill.

        Called by :class:`~allice_core.skills.proposer.ProposalReviewer`'s constructor: the queue is
        built over the library, so it cannot be passed in when the library is built.
        """
        self._proposals = queue

    @property
    def root(self) -> Path:
        """The library folder (``<data home>/skills``)."""
        return self._root

    # ------------------------------------------------------------------ reads

    def status(self) -> SkillLibraryStatus:
        """A cheap probe: can the trust table be read at all?

        Deliberately does not scan the folder — :meth:`list` is the read that costs a filesystem
        walk, and a caller that only needs the availability line should not pay for it. A missing
        root is *available*: a fresh install has no skills yet, and that is an empty list, not a
        broken feature.
        """
        try:
            self._trust.list()
        except sqlite3.Error as exc:
            logger.warning("the skills trust table could not be read: %s", exc)
            return SkillLibraryStatus(
                available=False,
                detail=f"{_STORAGE_FAILURE}: {exc}",
                root=str(self._root),
            )
        return SkillLibraryStatus(available=True, detail=None, root=str(self._root))

    def list(self) -> tuple[SkillEntry, ...]:
        """Every skill on disk, by name, with the level in force (rescanned per call).

        The scan also seeds the ladder: a folder the database has never seen gets its row from the
        front matter exactly once, and an existing row is left where it is (only its ``path`` is
        refreshed). That is why a promotion or a quarantine survives the next scan.

        It is also where a **trusted** skill whose originating proposal recorded a blocking dry run
        is quarantined (GR-035, node 8.2). A skill accepted before the rule existed — the measured
        artefact ``notepad-write-verify-text`` — would otherwise keep running silently after a dry
        run that raised; the scan is the one moment that sees every skill and can still act. A
        ``trusted → quarantined`` is a legal ladder edge, the reason is logged and carried on the
        entry, and a quarantine is never lifted here (only an explicit re-arm does that).

        Raises:
            SkillLibraryUnavailable: the trust table could not be written or read.
        """
        skills = _scan(self._root)
        try:
            self._trust.seed(skills)
            records = {record.name: record for record in self._trust.list()}
        except sqlite3.Error as exc:
            logger.warning("the skills trust table could not be read: %s", exc)
            raise SkillLibraryUnavailable(f"{_STORAGE_FAILURE}: {exc}") from exc
        blocked = self._blocks()
        entries: list[SkillEntry] = []
        for skill in skills:
            reason = blocked.get(skill.name)
            record = records.get(skill.name)
            if reason is not None and record is not None and record.trust == "trusted":
                logger.warning(
                    "the skill %r was quarantined at scan time: %s", skill.name, reason
                )
                try:
                    record = self._trust.set(skill.name, "quarantined")
                except sqlite3.Error as exc:
                    raise SkillLibraryUnavailable(f"{_STORAGE_FAILURE}: {exc}") from exc
            entries.append(_entry(skill, record, blocked_reason=reason))
        return tuple(entries)

    def skills(self) -> tuple[Skill, ...]:
        """Every scanned skill, by name — the read the matcher indexes.

        Deliberately a **pure scan**: unlike :meth:`list` it neither seeds the ladder nor reads the
        trust table, because matching needs only the name and description and must keep working
        while the database is unavailable (an advisory route may not fail a chat turn). Broken
        folders are logged and skipped, exactly as :meth:`list` does.
        """
        return _scan(self._root)

    def get(self, name: str) -> Skill | None:
        """The scanned skill called ``name``, or ``None`` — under :meth:`list`'s scan rules.

        Public so a caller that has only a name (the chat router, after a description match) can
        resolve it without reaching for the private, raising lookup the writes use. ``None`` means
        the folder is gone — a skill deleted between a scan and a start, which the caller must
        treat as "not there" rather than as a failure.
        """
        for skill in self.skills():
            if skill.name == name:
                return skill
        return None

    # ------------------------------------------------------------------ writes

    def set_trust(self, name: str, target: TrustLevel) -> SkillEntry:
        """Move a skill one legal rung (or to ``quarantined``); return the updated entry.

        The scan happens first so a name that is not a folder on disk is an unknown skill rather
        than a stale row the person can no longer see — and so the row exists for a skill that was
        dropped in since the last read.

        **A promotion to ``trusted`` is also a dry-run question** (GR-035, node 8.2): the ladder
        has the edge, but a skill whose originating proposal recorded a failed, timed-out or
        violating dry run must not reach the one level that runs silently. That is checked before
        the ladder is asked, so nothing is written when it refuses.

        Raises:
            UnknownSkill: no folder with that name.
            DryRunBlocked: the skill's proposal recorded a blocking dry run (a 409 at the route).
            InvalidTrustTransition: the ladder has no edge from the current level to ``target``.
            SkillLibraryUnavailable: the trust table could not be read or written.
        """
        skill = self._skill(name)
        reason = self._blocks().get(name)
        if target == "trusted" and reason is not None:
            raise DryRunBlocked(f"the skill {name!r} cannot become 'trusted': {reason}")
        try:
            record = self._trust.set(name, target)
        except sqlite3.Error as exc:
            raise SkillLibraryUnavailable(f"{_STORAGE_FAILURE}: {exc}") from exc
        return _entry(skill, record, blocked_reason=reason)

    def rearm(self, name: str) -> SkillEntry:
        """Bring a quarantined skill back to ``draft`` (the only way out of quarantine).

        Raises:
            UnknownSkill: no folder with that name.
            InvalidTrustTransition: the skill is not quarantined, so there is nothing to re-arm.
            SkillLibraryUnavailable: the trust table could not be read or written.
        """
        skill = self._skill(name)
        try:
            record = self._trust.rearm(name)
        except sqlite3.Error as exc:
            raise SkillLibraryUnavailable(f"{_STORAGE_FAILURE}: {exc}") from exc
        return _entry(skill, record, blocked_reason=self._blocks().get(name))

    def reveal(self) -> Path:
        """Open the library folder in the person's file manager; create it when it is missing.

        ``os.startfile`` hands the folder to Explorer — a shell open of a fixed, computed directory,
        never a path from the front end. Creating the folder is what makes the button honest on a
        fresh install, where nothing has been accepted yet and the folder does not exist.

        Returns:
            The folder that was opened.

        Raises:
            SkillLibraryUnavailable: the folder could not be created, or there is no file manager
                (anything but Windows).
        """
        try:
            self._root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SkillLibraryUnavailable(
                f"the skills folder {self._root} could not be created: {exc}"
            ) from exc
        _open_in_file_manager(self._root)
        return self._root

    # ------------------------------------------------------------------ internals

    def _blocks(self) -> Mapping[str, str]:
        """The blocking dry-run sentence per skill name, or an empty map with no queue.

        One call per scan/promotion rather than one per skill: the queue reads its folder once, and
        a library tick must not become a directory walk per row.
        """
        if self._proposals is None:
            return {}
        return self._proposals.dry_run_blocks()

    def _skill(self, name: str) -> Skill:
        """The scanned skill called ``name``, after re-seeding the ladder (shared by the writes)."""
        skills = _scan(self._root)
        try:
            self._trust.seed(skills)
        except sqlite3.Error as exc:
            raise SkillLibraryUnavailable(f"{_STORAGE_FAILURE}: {exc}") from exc
        for skill in skills:
            if skill.name == name:
                return skill
        raise UnknownSkill(name)


def _scan(root: Path) -> tuple[Skill, ...]:
    """One folder scan, with every broken folder logged but never raised (loader's contract)."""
    skills, errors = scan(root)
    for error in errors:
        logger.warning("the skill folder %s could not be loaded: %s", error.path, error.detail)
    return skills


def _entry(
    skill: Skill, record: TrustRecord | None, *, blocked_reason: str | None = None
) -> SkillEntry:
    """Merge one scanned folder with its row (falling back to the declaration if it is unseeded).

    The fallback is unreachable through :meth:`SkillLibrary.list`, which seeds first; it exists so
    this function cannot invent a level when it is handed a skill alone. ``blocked_reason`` is the
    queue's verdict, passed through so a row and its reason cannot disagree.
    """
    return SkillEntry(
        name=skill.name,
        description=skill.description,
        trust=record.trust if record is not None else skill.trust,
        capabilities=tuple(sorted(skill.capabilities)),
        last_run_at=record.last_run_at if record is not None else None,
        success_count=record.success_count if record is not None else 0,
        fail_count=record.fail_count if record is not None else 0,
        entry=str(skill.entry) if skill.entry is not None else None,
        path=str(skill.path),
        blocked_reason=blocked_reason,
    )


def _open_in_file_manager(path: Path) -> None:
    """Hand ``path`` to the OS file manager (``os.startfile`` on Windows).

    ``getattr`` rather than a direct call so the module still imports on a platform without
    ``os.startfile``; the failure is a truthful :class:`SkillLibraryUnavailable` the route reports
    instead of a silent no-op.
    """
    startfile = getattr(os, "startfile", None)
    if startfile is None:
        raise SkillLibraryUnavailable(
            "opening a folder in the file manager is only implemented on Windows"
        )
    startfile(str(path))
