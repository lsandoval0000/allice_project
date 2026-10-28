"""Node 1.2 (D1) — the ``skills`` section in both mirrors: one switch, one set of defaults.

This is the same parity argument as ``tests/control/test_settings.py``, applied to a section that
*did* silently disagree: ``allowTrustedSilent`` has been written by the shell since SP-1, and
nothing in Python could read it, so "reviewed runs silently when the flag is on" was unimplementable
while the document claimed otherwise. Two ways to lose that again, both pinned here:

* a key the TypeScript interface lacks is dropped by ``normaliseSettings`` on the next save;
* a key the Python model lacks is dropped by ``extra="ignore"`` on every read.

The helpers mirror that file deliberately. One difference is unavoidable: its defaults matcher
targets a *multi-line* ``permissions`` block, while ``skills`` is a single-line literal in
``settings.ts`` and would match nothing through that regex — which is exactly how the missing
section survived a green suite.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from allice_core.config import Settings, SkillSettings, load_settings

#: ``core/tests/skills/test_settings.py`` → the repository root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
#: The TypeScript mirror this model has to agree with.
_TS_SOURCE = _REPO_ROOT / "src" / "shared" / "settings.ts"

#: The single-line literal, matched by its *literal boolean* values so ``normaliseSettings``'
#: ``booleanOr(...)`` repair and ``settingsDocument``'s spread cannot stand in for it.
_SKILLS_DEFAULTS = re.compile(r"skills:\s*\{((?:\s*\w+:\s*(?:true|false)\s*,?)+)\}")

#: The one field, and its default.
_EXPECTED_FIELDS: dict[str, bool] = {"allow_trusted_silent": False}


def _ts() -> str:
    return _TS_SOURCE.read_text(encoding="utf-8")


def _camel(field: str) -> str:
    """``allow_trusted_silent`` → ``allowTrustedSilent`` (the spelling the document uses)."""
    head, *rest = field.split("_")
    return head + "".join(part.capitalize() for part in rest)


def _interface_fields() -> list[str]:
    """Every ``name: boolean;`` declared inside ``interface SkillSettings``."""
    body = re.search(r"export interface SkillSettings \{(.*?)\r?\n\}", _ts(), re.DOTALL)
    assert body is not None, "SkillSettings is not declared in src/shared/settings.ts"
    return re.findall(r"^\s*(\w+): boolean;", body.group(1), re.MULTILINE)


def _default_literals() -> dict[str, bool]:
    """The literals in ``defaultSettings().skills`` (``skills: { allowTrustedSilent: false }``)."""
    block = _SKILLS_DEFAULTS.search(_ts())
    assert block is not None, "the skills defaults are not literal values in settings.ts"
    return {
        name: value == "true"
        for name, value in re.findall(r"(\w+): (true|false)", block.group(1))
    }


# ---------------------------------------------------------------- parity with the TS source


def test_the_typescript_mirror_declares_exactly_the_skill_fields_python_models() -> None:
    declared = _interface_fields()

    assert sorted(declared) == sorted(_camel(field) for field in SkillSettings.model_fields)
    # The alias each Python field reads is the TypeScript spelling, never an English translation.
    for name, info in SkillSettings.model_fields.items():
        assert info.alias in (None, _camel(name))
        assert _camel(name) in declared


def test_the_typescript_defaults_are_the_python_defaults() -> None:
    literals = _default_literals()
    model = SkillSettings()

    assert set(literals) == {_camel(field) for field in SkillSettings.model_fields}
    for name, default in _EXPECTED_FIELDS.items():
        assert getattr(model, name) is default
        assert literals[_camel(name)] is default, f"{_camel(name)} disagrees between mirrors"


def test_the_document_declares_the_skills_section_itself() -> None:
    """A model nobody mounts on ``Settings`` would pass every test above and read nothing."""
    document = re.search(r"export interface Settings \{(.*?)\r?\n\}", _ts(), re.DOTALL)
    assert document is not None
    assert re.search(r"^\s*skills: SkillSettings;", document.group(1), re.MULTILINE) is not None
    assert "skills" in Settings.model_fields


# ---------------------------------------------------------------- Python behaviour


def test_a_fresh_settings_document_reads_the_conservative_default() -> None:
    assert Settings().skills.allow_trusted_silent is False
    assert Settings().skills == SkillSettings()


def test_a_document_without_a_skills_section_still_reads_it(tmp_path: Path) -> None:
    document = tmp_path / "settings.json"
    document.write_text(json.dumps({"models": {"chat": "mimo-v2.6-flash"}}), encoding="utf-8")

    loaded = load_settings(document)

    assert loaded.skills.allow_trusted_silent is False


def test_the_flag_survives_the_load(tmp_path: Path) -> None:
    document = tmp_path / "settings.json"
    document.write_text(
        json.dumps({"skills": {"allowTrustedSilent": True}}), encoding="utf-8"
    )

    loaded = load_settings(document)

    assert loaded.skills.allow_trusted_silent is True


@pytest.mark.parametrize("key", ["allowTrustedSilent", "allow_trusted_silent"])
def test_the_document_may_spell_the_key_either_way(key: str) -> None:
    # ``populate_by_name`` is what lets a fixture (and a future Python writer) use snake_case
    # without inventing a second spelling of the wire contract.
    loaded = Settings.model_validate({"skills": {key: True}})

    assert loaded.skills.allow_trusted_silent is True


def test_an_unknown_skill_key_is_ignored_and_the_neighbours_stay_untouched(
    tmp_path: Path,
) -> None:
    document = tmp_path / "settings.json"
    document.write_text(
        json.dumps(
            {
                "skills": {"allowTrustedSilent": True, "autoInstall": True},
                "permissions": {"computerControl": True},
            }
        ),
        encoding="utf-8",
    )

    loaded = load_settings(document)

    assert loaded.skills.allow_trusted_silent is True
    assert loaded.permissions.computer_control is True
    assert loaded.models == Settings().models


def test_a_mistyped_flag_degrades_to_the_conservative_value(tmp_path: Path) -> None:
    """``"maybe"`` is not a boolean: the document fails validation and reads as all defaults.

    Recorded because the direction matters — a mistyped value can make a skill *ask*, never
    silently run. ``config.load_settings`` has no partial recovery: one bad value degrades the
    whole document, which is the documented contract.
    """
    document = tmp_path / "settings.json"
    document.write_text(
        json.dumps(
            {
                "skills": {"allowTrustedSilent": "maybe"},
                "permissions": {"computerControl": True},
            }
        ),
        encoding="utf-8",
    )

    loaded = load_settings(document)

    assert loaded.skills.allow_trusted_silent is False
    assert loaded.permissions.computer_control is False
