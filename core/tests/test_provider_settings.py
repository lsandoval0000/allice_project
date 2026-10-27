"""``models.providers`` and ``providers.<id>`` (GR-007): additive, and never fatal when mistyped."""

from __future__ import annotations

import json
from pathlib import Path

from allice_core.config import Settings, load_settings


def _load(tmp_path: Path, document: dict[str, object]) -> Settings:
    target = tmp_path / "settings.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    return load_settings(target)


def test_a_slot_can_name_another_provider(tmp_path: Path) -> None:
    settings = _load(
        tmp_path,
        {
            "models": {
                "chat": "anthropic/claude-haiku-5-5",
                "providers": {"chat": "openrouter", "vision": "ollama"},
            },
            "providers": {
                "openrouter": {
                    "enabled": True,
                    "catalog": {"models": [{"id": "anthropic/claude-haiku-5-5"}]},
                },
                "ollama": {"enabled": True, "baseUrl": " http://192.168.1.20:11434 "},
            },
        },
    )

    assert settings.models.chat == "anthropic/claude-haiku-5-5"
    assert settings.models.providers.chat == "openrouter"
    assert settings.models.providers.vision == "ollama"
    assert settings.models.providers.utility == "opencode"
    assert settings.providers.openrouter.enabled is True
    assert [m.id for m in settings.providers.openrouter.catalog.models] == [
        "anthropic/claude-haiku-5-5"
    ]
    assert settings.providers.ollama.base_url == "http://192.168.1.20:11434"
    assert settings.providers.openai.enabled is False


def test_an_unknown_provider_falls_back_to_opencode(tmp_path: Path) -> None:
    settings = _load(
        tmp_path,
        {"models": {"chat": "glm-5.3", "providers": {"chat": "mistral", "vision": 7}}},
    )

    assert settings.models.chat == "glm-5.3", "the rest of the section must survive"
    assert settings.models.providers.chat == "opencode"
    assert settings.models.providers.vision == "opencode"


def test_mistyped_sections_are_repaired_not_fatal(tmp_path: Path) -> None:
    settings = _load(
        tmp_path,
        {
            "models": {"chat": "glm-5.3", "providers": "openrouter"},
            "providers": {"openai": "yes", "gemini": {"enabled": "true", "catalog": 3}},
            "voice": {"enabled": True},
        },
    )

    # One bad provider section must not reset the model picker or the voice tab to defaults.
    assert settings.models.chat == "glm-5.3"
    assert settings.voice.enabled is True
    assert settings.providers.openai.enabled is False
    assert settings.providers.gemini.enabled is False
    assert settings.providers.gemini.catalog.models == ()


def test_a_non_object_providers_section_reads_as_empty(tmp_path: Path) -> None:
    settings = _load(tmp_path, {"models": {"chat": "glm-5.3"}, "providers": [1, 2]})

    assert settings.models.chat == "glm-5.3"
    assert settings.providers.lmstudio.base_url is None
