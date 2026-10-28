"""The ``permissions`` section in both mirrors: five switches, one set of defaults.

The settings document is written by the frontend and read by the sidecar, and the two mirrors are
hand-maintained, so the interesting failures are silent: a key the TypeScript interface lacks is
dropped by ``normaliseSettings`` on the next save, and a key the Python model lacks is ignored by
``extra="ignore"``. Either way the gate would read a default forever while the tab showed a switch.
These tests therefore pin **parity with the TypeScript source itself** (read as text, no build step
in the way) and the Python behaviour that follows from it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from allice_core.config import PermissionSettings, Settings, load_settings

#: ``core/tests/control/test_settings.py`` → the repository root.
_REPO_ROOT = Path(__file__).resolve().parents[3]
#: The TypeScript mirror this model has to agree with.
_TS_SOURCE = _REPO_ROOT / "src" / "shared" / "settings.ts"

#: The five fields, in the order the tab shows them.
_EXPECTED_FIELDS: dict[str, bool] = {
    "computer_control": False,
    "screen_capture": False,
    "webcam": False,
    "destructive_always_confirm": True,
    "grounding": False,
}


def _ts() -> str:
    return _TS_SOURCE.read_text(encoding="utf-8")


def _camel(field: str) -> str:
    """``screen_capture`` → ``screenCapture`` (the spelling the document uses)."""
    head, *rest = field.split("_")
    return head + "".join(part.capitalize() for part in rest)


def _interface_fields() -> list[str]:
    """Every ``name: boolean;`` declared inside ``interface PermissionSettings``."""
    body = re.search(r"export interface PermissionSettings \{(.*?)\r?\n\}", _ts(), re.DOTALL)
    assert body is not None, "PermissionSettings is not declared in src/shared/settings.ts"
    return re.findall(r"^\s*(\w+): boolean;", body.group(1), re.MULTILINE)


def _default_literals() -> dict[str, bool]:
    """The literals in ``defaultSettings().permissions``.

    The block is matched by its *literal* shape (``name: true|false``), which distinguishes it from
    ``normaliseSettings``' ``booleanOr(...)`` repairs and from ``settingsDocument``'s spread.
    """
    block = re.search(
        r"permissions: \{\r?\n((?:\s+\w+: (?:true|false),\r?\n)+)\s*\},",
        _ts(),
    )
    assert block is not None, "the permissions defaults are not literal values in settings.ts"
    return {
        name: value == "true"
        for name, value in re.findall(r"(\w+): (true|false),", block.group(1))
    }


def test_the_typescript_mirror_declares_exactly_the_permission_fields_python_models() -> None:
    declared = _interface_fields()

    assert sorted(declared) == sorted(_camel(field) for field in PermissionSettings.model_fields)
    # The alias each Python field reads is the TypeScript spelling (none needed when it is the
    # same word, as for ``webcam``), never an English translation.
    for name, info in PermissionSettings.model_fields.items():
        assert info.alias in (None, _camel(name))
        assert _camel(name) in declared


def test_the_typescript_defaults_are_the_python_defaults() -> None:
    literals = _default_literals()
    model = PermissionSettings()

    assert set(literals) == {_camel(field) for field in PermissionSettings.model_fields}
    for name, default in _EXPECTED_FIELDS.items():
        assert getattr(model, name) is default
        assert literals[_camel(name)] is default, f"{_camel(name)} disagrees between mirrors"


def test_grounding_ships_off_so_no_vision_request_is_made_by_default() -> None:
    assert PermissionSettings().grounding is False
    assert _default_literals()["grounding"] is False


def test_a_fresh_settings_document_has_no_permissions_section_and_reads_defaults(
    tmp_path: Path,
) -> None:
    document = tmp_path / "settings.json"
    document.write_text(json.dumps({"models": {"chat": "mimo-v2.6-flash"}}), encoding="utf-8")

    loaded = load_settings(document)

    assert loaded.permissions == PermissionSettings()
    assert loaded.permissions.computer_control is False
    assert loaded.permissions.destructive_always_confirm is True


def test_a_missing_document_still_answers_with_the_conservative_permissions(
    tmp_path: Path,
) -> None:
    loaded = load_settings(tmp_path / "absent.json")

    assert loaded.permissions == PermissionSettings()


def test_grounding_true_survives_the_load(tmp_path: Path) -> None:
    document = tmp_path / "settings.json"
    document.write_text(
        json.dumps({"permissions": {"grounding": True, "computerControl": True}}),
        encoding="utf-8",
    )

    loaded = load_settings(document)

    assert loaded.permissions.grounding is True
    assert loaded.permissions.computer_control is True


def test_the_permissions_key_is_no_longer_dropped_and_unknown_keys_are_ignored(
    tmp_path: Path,
) -> None:
    document = tmp_path / "settings.json"
    document.write_text(
        json.dumps(
            {
                "permissions": {
                    "screenCapture": True,
                    "webcam": True,
                    "destructiveAlwaysConfirm": False,
                    "teleport": True,
                },
                "avatar": {"enabled": True},
            }
        ),
        encoding="utf-8",
    )

    loaded = load_settings(document)

    assert loaded.permissions.screen_capture is True
    assert loaded.permissions.webcam is True
    assert loaded.permissions.destructive_always_confirm is False
    assert loaded.permissions.grounding is False
    # The rest of the document is untouched: a new section must not disturb its neighbours.
    assert loaded.models.chat == Settings().models.chat


@pytest.mark.parametrize("key", ["computerControl", "computer_control"])
def test_the_document_may_spell_a_key_either_way(key: str) -> None:
    # ``populate_by_name`` is what lets a fixture (and a future Python writer) use snake_case
    # without inventing a second spelling of the wire contract.
    loaded = Settings.model_validate({"permissions": {key: True}})

    assert loaded.permissions.computer_control is True
