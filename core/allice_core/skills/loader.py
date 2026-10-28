"""The SKILL.md loader: one folder per skill, parsed and validated, never fatal.

A skill is a folder under :func:`allice_core.paths.skills_dir` holding a ``SKILL.md``: a YAML front
matter block between two ``---`` fences, then the instructions a run reads. The folder layout —
``SKILL.md`` plus optional ``scripts/``, ``assets/`` and ``metadata.json`` — is the Agent Skills
convention, so a skill written for another client loads here unchanged.

Three rules shape this module:

* **Validated here, not at run time.** The name equals its folder and is a lowercase slug, every
  declared capability is one of the closed nine (a *tool* name such as ``uia.click`` is the mistake
  this catches, because a capability the gate does not know would silently grant nothing), a skill
  that declares ``fs.*`` must say which folders it may touch, and a declared ``entry`` must exist.
* **Never fatal, never raised.** :func:`scan` answers ``(skills, errors)``: one malformed folder —
  an unparseable fence, an unknown capability, a missing script — cannot take the sidecar down with
  it, nor hide the other skills. A folder without a ``SKILL.md`` is not a skill and is *not* an
  error (``scripts/`` and ``assets/`` live inside a skill, not beside it, but a user's half-copied
  folder must not read as a failure either).
* **Progressive disclosure.** The body is not kept in memory: :meth:`Skill.read_body` reads it when
  a run actually needs the instructions, so a library of a hundred skills costs a hundred small
  front-matter reads at boot and nothing else.

The front matter fields, all of them optional but ``name`` and ``description``::

    name: save-notepad-note          # must equal the folder name (lowercase, hyphenated)
    description: Save text into Notepad. Use when the user asks to write a note.
    version: 1.0.0                   # free text, informational
    trust: draft                     # draft | reviewed | trusted | quarantined — seeds the row ONCE
    capabilities: [uia.read, uia.act]  # the closed nine; uia.click is a TOOL, not a capability
    allowed_paths: ["%USERPROFILE%\\Documents\\Allice"]  # required whenever fs.* is declared
    entry: scripts/main.py           # optional; absent = instructions-only skill
    timeout_s: 30                    # optional wall-clock bound; absent = the sandbox default

``allowed_paths`` entries are expanded (``~`` and ``%VARS%``) and a relative entry resolves against
the skill's own folder, so a skill can ship ``notes/`` beside its ``SKILL.md`` without knowing where
the library lives.
"""

from __future__ import annotations

import logging
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast

import yaml

from allice_core.control.capabilities import ALL_CAPABILITIES, Capability, is_capability
from allice_core.skills.trust import TRUST_LEVELS, TrustLevel, is_trust_level

__all__ = [
    "MAX_NAME_LENGTH",
    "SKILL_FILE_NAME",
    "Skill",
    "SkillError",
    "scan",
]

logger = logging.getLogger(__name__)

#: The one file that makes a folder a skill.
SKILL_FILE_NAME: Final = "SKILL.md"

#: Longest skill name (the Agent Skills bound; also keeps a name from becoming a path).
MAX_NAME_LENGTH: Final = 64

#: The one fence that opens and closes the YAML block.
_FENCE: Final = "---"

#: A name is a folder-safe slug: lowercase letters and digits, single hyphens between groups.
_NAME_PATTERN: Final = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True, slots=True)
class SkillError:
    """One folder that looks like a skill but is not a usable one.

    ``errors`` in :func:`scan`'s answer, deliberately a value rather than an exception: the skills
    route reports these beside the working skills (and the tab can show "this folder is broken"),
    instead of one typo emptying the list.
    """

    path: Path
    name: str
    detail: str

    def __str__(self) -> str:
        return f"{self.name}: {self.detail}" if self.name else f"{self.path}: {self.detail}"


@dataclass(frozen=True, slots=True)
class Skill:
    """One loaded ``SKILL.md``: what it is called, what it may do, and where it lives.

    ``trust`` is the level the front matter *declares*, not the level in force: the ladder in
    :mod:`allice_core.skills.trust` seeds the database from it once and owns every change after
    that. ``capabilities`` is a set of capabilities, never of tool names — the runner maps a tool
    to its capability set and checks containment.
    """

    name: str
    description: str
    path: Path
    skill_file: Path
    trust: TrustLevel
    capabilities: frozenset[Capability] = frozenset()
    allowed_paths: tuple[Path, ...] = ()
    entry: Path | None = None
    version: str | None = None
    timeout_s: float | None = None

    @property
    def instructions_only(self) -> bool:
        """Whether the skill ships no script (its body alone is what a run has to offer)."""
        return self.entry is None

    def read_body(self) -> str:
        """The instructions, read on demand (progressive disclosure).

        Raises:
            OSError: the file was removed or became unreadable since the scan. The caller decides
                whether that ends a run; the loader never caches the body to hide it.
        """
        text = self.skill_file.read_text(encoding="utf-8-sig")
        parts = _split_front_matter(text)
        return parts[1] if parts is not None else text


def scan(root: Path) -> tuple[tuple[Skill, ...], tuple[SkillError, ...]]:
    """Load every skill under ``root``; return ``(skills, errors)`` and never raise.

    Args:
        root: The library root (:func:`allice_core.paths.skills_dir`). A missing root is an empty
            library, not a failure: it is computed and never created by this module or by
            :func:`allice_core.paths.skills_dir`.

    Skills are ordered by name and errors by folder, so two scans of the same tree answer the same
    way and a test can compare the whole tuple.
    """
    base = Path(root)
    try:
        folders = sorted(entry for entry in base.iterdir() if entry.is_dir())
    except FileNotFoundError:
        return (), ()
    except OSError as exc:
        logger.warning("the skills folder %s could not be read: %s", base, exc)
        return (), (
            SkillError(path=base, name=base.name, detail=f"the skills folder is unreadable: {exc}"),
        )

    skills: list[Skill] = []
    errors: list[SkillError] = []
    for folder in folders:
        skill_file = folder / SKILL_FILE_NAME
        if not skill_file.is_file():
            continue  # a folder without SKILL.md is not a skill, and not an error
        try:
            skills.append(_load(folder, skill_file))
        except _InvalidSkill as exc:
            errors.append(SkillError(path=skill_file, name=folder.name, detail=str(exc)))
        except Exception as exc:  # a bug or a hostile file must not end the scan
            logger.debug("the skill in %s could not be loaded", folder, exc_info=True)
            errors.append(
                SkillError(
                    path=skill_file,
                    name=folder.name,
                    detail=f"unexpected {type(exc).__name__}: {exc}",
                )
            )
    skills.sort(key=lambda skill: skill.name)
    return tuple(skills), tuple(errors)


class _InvalidSkill(ValueError):
    """A folder holds a ``SKILL.md`` that is not a usable skill (never escapes :func:`scan`)."""


def _load(folder: Path, skill_file: Path) -> Skill:
    """Parse and validate one ``SKILL.md``.

    Raises:
        _InvalidSkill: anything the author has to fix, with a detail that names it.
    """
    try:
        text = skill_file.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise _InvalidSkill(f"{SKILL_FILE_NAME} could not be read: {exc}") from exc

    parts = _split_front_matter(text)
    if parts is None:
        raise _InvalidSkill(
            f"{SKILL_FILE_NAME} must open with a '{_FENCE}' line and close the front matter "
            f"with another '{_FENCE}' line"
        )
    front_matter, body = parts
    if not body.strip():
        raise _InvalidSkill(f"{SKILL_FILE_NAME} has no body after the front matter")

    try:
        document = yaml.safe_load(front_matter)
    except yaml.YAMLError as exc:
        raise _InvalidSkill(f"the front matter is not valid YAML: {exc}") from exc
    if not isinstance(document, dict):
        raise _InvalidSkill("the front matter must be a mapping of keys to values")

    name = _name(document.get("name"), folder)
    description = _description(document.get("description"))
    capabilities = _capabilities(document.get("capabilities"))
    allowed_paths = _allowed_paths(document.get("allowed_paths"), folder)
    _refuse_unrooted_fs(capabilities, allowed_paths)
    return Skill(
        name=name,
        description=description,
        path=folder,
        skill_file=skill_file,
        trust=_trust(document.get("trust")),
        capabilities=capabilities,
        allowed_paths=allowed_paths,
        entry=_entry(document.get("entry"), folder),
        version=_version(document.get("version")),
        timeout_s=_timeout_s(document.get("timeout_s")),
    )


def _split_front_matter(text: str) -> tuple[str, str] | None:
    """Split ``---`` … ``---`` from the body; ``None`` when the file is not fenced.

    ``str.splitlines`` is what makes this work on a file written with CRLF, LF or a lone CR: the
    fence is compared stripped, and the two halves are rejoined with ``\\n`` because the YAML and
    the body are both read as text, never executed.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != _FENCE:
        return None
    for index in range(1, len(lines)):
        if lines[index].strip() == _FENCE:
            return "\n".join(lines[1:index]), "\n".join(lines[index + 1 :])
    return None


def _name(value: object, folder: Path) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _InvalidSkill("the front matter must declare a non-empty 'name'")
    name = value.strip()
    if len(name) > MAX_NAME_LENGTH or _NAME_PATTERN.fullmatch(name) is None:
        raise _InvalidSkill(
            f"the skill name {name!r} must be one lowercase word of letters, digits and single "
            f"hyphens (at most {MAX_NAME_LENGTH} characters)"
        )
    if name != folder.name:
        raise _InvalidSkill(
            f"the skill name {name!r} does not match its folder {folder.name!r}; the folder name "
            "is the identity the ladder and the audit rows use"
        )
    return name


def _description(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _InvalidSkill(
            "the front matter must declare a non-empty 'description' (it is what matching reads)"
        )
    return " ".join(value.split())


def _trust(value: object) -> TrustLevel:
    if value is None:
        return "draft"
    token = value.strip() if isinstance(value, str) else value
    if not is_trust_level(token):
        raise _InvalidSkill(
            f"'trust' must be one of {', '.join(TRUST_LEVELS)}; got {value!r}. A misspelt level "
            "is refused rather than defaulted: the database is seeded from this value"
        )
    return token


def _capabilities(value: object) -> frozenset[Capability]:
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _InvalidSkill("'capabilities' must be a list of capability names")
    declared: set[Capability] = set()
    for item in value:
        token = cast(str, item).strip()
        if not is_capability(token):
            raise _InvalidSkill(
                f"{token!r} is not a capability; capabilities are "
                f"{', '.join(sorted(ALL_CAPABILITIES))}. A tool name such as 'uia.click' or "
                "'uia.read_tree' is what the runner maps *to* a capability, never what is declared"
            )
        declared.add(cast(Capability, token))
    return frozenset(declared)


def _allowed_paths(value: object, folder: Path) -> tuple[Path, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise _InvalidSkill("'allowed_paths' must be a list of folder paths")
    paths: list[Path] = []
    for item in value:
        token = cast(str, item).strip()
        if token:
            paths.append(_resolve(folder, token))
    return tuple(paths)


def _entry(value: object, folder: Path) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _InvalidSkill("'entry' must be a non-empty path string when it is declared")
    entry = _resolve(folder, value.strip())
    if not entry.is_file():
        raise _InvalidSkill(
            f"the declared entry {value.strip()!r} does not exist (resolved to {entry})"
        )
    return entry


def _version(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _timeout_s(value: object) -> float | None:
    """The optional per-skill wall-clock bound, in seconds.

    A bad value is refused at scan time rather than at launch: ``timeout_s: 0`` would mean "kill
    before the child starts" and a string would reach the sandbox as an unorderable object, so both
    are author errors the loader can name. ``bool`` is refused explicitly because ``True`` is an
    ``int`` in Python and would silently become a one-second timeout.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _InvalidSkill(
            f"'timeout_s' must be a number of seconds (got {type(value).__name__}); "
            "omit it to use the sandbox default"
        )
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise _InvalidSkill(f"'timeout_s' must be a finite number above zero; got {value!r}")
    return seconds


def _resolve(folder: Path, token: str) -> Path:
    """Expand ``~``/``%VARS%`` and make a relative path relative to the skill's folder."""
    expanded = Path(os.path.expandvars(os.path.expanduser(token)))
    if not expanded.is_absolute():
        expanded = folder / expanded
    # Resolve so the declaration is canonical: comparing an unresolved declaration against a
    # resolved candidate later is how a junction sneaks past a containment check.
    return expanded.resolve()


def _refuse_unrooted_fs(
    capabilities: frozenset[Capability], allowed_paths: tuple[Path, ...]
) -> None:
    """An ``fs.*`` capability with no ``allowed_paths`` would be unbounded, so it is refused.

    This is the loader half of the sandbox rule (D4): ``control/files.py`` confines every ``fs.*``
    tool to the roots its ``fs_tools(*roots)`` binding was given, so a skill that declares the
    capability and no folder has nothing to bind — it would either be inert or, worse, be bound to
    whatever the runner happened to pass.
    """
    filesystem = sorted(capability for capability in capabilities if capability.startswith("fs."))
    if filesystem and not allowed_paths:
        raise _InvalidSkill(
            f"the skill declares {', '.join(filesystem)} but no 'allowed_paths'; every fs.* "
            "capability is confined to the folders a skill declares, so at least one is required"
        )
