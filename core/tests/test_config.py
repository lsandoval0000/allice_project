"""Settings parsing — against the real document ``tauri-plugin-store`` writes.

``REAL_DOCUMENT`` is copied verbatim from ``%APPDATA%\\Allice\\settings.json`` — the document a
fresh install wrote before 2026-10-27: a *flat* object of sections with camelCased keys,
``opencode.baseUrl`` absent until the user sets one, an empty ``opencode.catalog.models``, and the
model trio that shipped then. The fixture stays as-is on purpose: explicit values are legal input,
and after 2026-10-27 they are exactly what the frontend's one-shot upgrade rewrites.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from allice_core.config import MODEL_DEFAULTS, Settings, load_settings

REAL_DOCUMENT = """{
  "models": {
    "chat": "glm-5.3-flash",
    "utility": "glm-5.3-flash",
    "vision": "gemini-4-argon-contributor"
  },
  "memory": {
    "enabled": false
  },
  "avatar": {
    "enabled": false,
    "modelFile": null,
    "roam": false,
    "roamIntervalSec": 300,
    "scale": 1
  },
  "voice": {
    "enabled": false,
    "hotkey": "Ctrl+Shift+Space",
    "inputDevice": null,
    "pushToTalk": false,
    "stt": "auto",
    "tts": "auto"
  },
  "skills": {
    "allowTrustedSilent": false
  },
  "permissions": {
    "computerControl": false,
    "destructiveAlwaysConfirm": true,
    "screenCapture": false,
    "webcam": false
  },
  "opencode": {
    "catalog": {
      "autoSync": false,
      "autoSyncIntervalHours": 24,
      "models": [],
      "syncedAt": null
    }
  }
}
"""


def _write(tmp_path: Path, contents: str) -> Path:
    path = tmp_path / "settings.json"
    path.write_text(contents, encoding="utf-8")
    return path


def test_reads_the_real_document(tmp_path: Path) -> None:
    settings = load_settings(_write(tmp_path, REAL_DOCUMENT))

    assert settings.models.model_dump() == {
        "chat": "glm-5.3-flash",
        "vision": "gemini-4-argon-contributor",
        "utility": "glm-5.3-flash",
    }
    assert settings.opencode.base_url is None
    assert settings.opencode.catalog.models == ()
    assert settings.opencode.catalog.synced_at is None
    assert settings.opencode.catalog.auto_sync is False
    assert settings.opencode.catalog.auto_sync_interval_hours == 24


def test_unknown_sections_are_ignored(tmp_path: Path) -> None:
    document = json.loads(REAL_DOCUMENT)
    document["voice"]["enabled"] = True
    document["somethingNew"] = {"nested": True}

    settings = load_settings(_write(tmp_path, json.dumps(document)))

    assert settings.models.chat == "glm-5.3-flash"


def test_reads_a_synced_catalog(tmp_path: Path) -> None:
    document = json.loads(REAL_DOCUMENT)
    document["models"]["chat"] = "house-model"
    document["opencode"] = {
        "baseUrl": "https://gateway.example.test/v1",
        "catalog": {
            "models": [
                {"id": "house-model", "modality": "vision", "endpointStyle": "anthropic-messages"},
                {"id": "house-model", "modality": "text", "endpointStyle": "openai-completions"},
                {"id": "  ", "modality": "text", "endpointStyle": "google"},
                {"id": 42, "modality": "text", "endpointStyle": "google"},
                {"modality": "text"},
            ],
            "syncedAt": "2026-10-23T10:00:00.000Z",
            "autoSync": True,
            "autoSyncIntervalHours": 12,
        },
    }

    settings = load_settings(_write(tmp_path, json.dumps(document)))

    assert settings.opencode.base_url == "https://gateway.example.test/v1"
    assert settings.opencode.catalog.synced_at == "2026-10-23T10:00:00.000Z"
    assert settings.opencode.catalog.auto_sync is True
    # Duplicates and unusable ids are dropped, the first occurrence wins.
    assert [(m.id, m.modality) for m in settings.opencode.catalog.models] == [
        ("house-model", "vision")
    ]


@pytest.mark.parametrize(
    "contents",
    [
        pytest.param("{not json", id="invalid-json"),
        pytest.param("[]", id="not-an-object"),
        pytest.param('"a string"', id="string"),
        pytest.param("", id="empty-file"),
    ],
)
def test_unreadable_documents_fall_back_to_defaults(tmp_path: Path, contents: str) -> None:
    settings = load_settings(_write(tmp_path, contents))

    assert settings.models.chat == MODEL_DEFAULTS["chat"]
    assert settings.models.vision == MODEL_DEFAULTS["vision"]
    assert settings.models.utility == MODEL_DEFAULTS["utility"]


def test_missing_file_falls_back_to_defaults(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "does-not-exist.json")

    assert settings.models.model_dump() == MODEL_DEFAULTS


@pytest.mark.parametrize("value", [None, "", "   ", 7, [], {"id": "glm-5.3"}])
def test_invalid_model_ids_fall_back_per_field(tmp_path: Path, value: object) -> None:
    document = json.loads(REAL_DOCUMENT)
    document["models"]["chat"] = value
    document["models"]["utility"] = "deepseek-v4-pro"

    settings = load_settings(_write(tmp_path, json.dumps(document)))

    assert settings.models.chat == MODEL_DEFAULTS["chat"]
    # The other slots are untouched: one bad field never resets the whole document.
    assert settings.models.utility == "deepseek-v4-pro"


def test_a_file_with_a_bom_is_still_readable(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("\ufeff" + REAL_DOCUMENT, encoding="utf-8")

    assert load_settings(path).models.chat == "glm-5.3-flash"


def test_defaults_match_the_settings_module_contract() -> None:
    assert Settings().models.model_dump() == {
        "chat": "mimo-v2.6-flash",
        "vision": "mimo-v2.6-flash",
        "utility": "mimo-v2.6-flash",
    }


def test_web_search_ships_on_in_a_fresh_document() -> None:
    """S1: the feature was asked for, so the switch a new document gets is *on*."""
    assert Settings().permissions.web_search is True


def test_the_web_search_switch_round_trips_through_the_document(tmp_path: Path) -> None:
    """Off is honoured, on is honoured, and a document without the key keeps the shipped default."""
    off = json.loads(REAL_DOCUMENT)
    off["permissions"]["webSearch"] = False
    on = json.loads(REAL_DOCUMENT)
    on["permissions"]["webSearch"] = True

    assert load_settings(_write(tmp_path, json.dumps(off))).permissions.web_search is False
    assert load_settings(_write(tmp_path, json.dumps(on))).permissions.web_search is True
    # The real pre-web-search document carries no such key: it must not read as "off".
    assert load_settings(_write(tmp_path, REAL_DOCUMENT)).permissions.web_search is True
