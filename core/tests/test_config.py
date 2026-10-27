"""Settings parsing — against the real document ``tauri-plugin-store`` writes.

``REAL_DOCUMENT`` is copied verbatim from ``%APPDATA%\\Allice\\settings.json`` on a fresh
install: a *flat* object of sections with camelCased keys, ``opencode.baseUrl`` absent until
the user sets one, and an empty ``opencode.catalog.models``.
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

    assert settings.models.model_dump(exclude={"providers"}) == {
        "chat": "glm-5.3-flash",
        "vision": "gemini-4-argon-contributor",
        "utility": "glm-5.3-flash",
    }
    # Written before GR-007: no provider fields at all, so every slot stays on opencode-go.
    assert settings.models.providers.model_dump() == {
        "chat": "opencode",
        "vision": "opencode",
        "utility": "opencode",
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

    assert settings.models.model_dump(exclude={"providers"}) == MODEL_DEFAULTS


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
    assert Settings().models.model_dump(exclude={"providers"}) == {
        "chat": "glm-5.3-flash",
        "vision": "gemini-4-argon-contributor",
        "utility": "glm-5.3-flash",
    }
