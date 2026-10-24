"""Resolver: settings preference, synced-catalog precedence, fallback and freshness."""

from __future__ import annotations

import logging

import pytest

from allice_core.config import MODEL_DEFAULTS, Settings
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.resolver import ModelResolver


def _settings(document: dict[str, object] | None = None) -> Settings:
    return Settings.model_validate(document or {})


def test_resolves_the_configured_model_with_its_catalog_metadata() -> None:
    settings = _settings(
        {"models": {"chat": "deepseek-v4.1-flash", "vision": "gpt-6-luna", "utility": "glm-5.3"}}
    )
    resolver = ModelResolver(lambda: settings)

    assert resolver.resolve("chat") == ModelInfo(
        id="deepseek-v4.1-flash", modality="text", endpoint_style="openai-completions"
    )
    assert resolver.resolve("vision").id == "gpt-6-luna"
    assert resolver.resolve("utility").id == "glm-5.3"


def test_a_synced_catalog_takes_precedence_for_metadata() -> None:
    settings = _settings(
        {
            "models": {"chat": "house-model"},
            "opencode": {
                "catalog": {
                    "models": [{"id": "house-model", "modality": "text", "endpointStyle": "google"}]
                }
            },
        }
    )

    resolved = ModelResolver(lambda: settings).resolve("chat")

    assert resolved.id == "house-model"
    assert resolved.endpoint_style == "google"


def test_a_partial_synced_catalog_falls_back_to_bundled_metadata(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings(
        {
            "models": {"chat": "glm-5.3"},
            "opencode": {
                "catalog": {
                    "models": [{"id": "house-model", "modality": "text", "endpointStyle": "google"}]
                }
            },
        }
    )

    with caplog.at_level(logging.INFO, logger="allice_core.llm.resolver"):
        resolved = ModelResolver(lambda: settings).resolve("chat")

    assert resolved.id == "glm-5.3"
    assert resolved.endpoint_style == "openai-completions"
    assert any("bundled metadata" in record.message for record in caplog.records)


def test_an_unknown_id_falls_back_to_the_modality_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = _settings({"models": {"vision": "gpt-9-imaginary"}})

    with caplog.at_level(logging.WARNING, logger="allice_core.llm.resolver"):
        resolved = ModelResolver(lambda: settings).resolve("vision")

    assert resolved.id == MODEL_DEFAULTS["vision"]
    assert resolved.id == "gemini-4-argon-contributor"
    assert any("falling back" in record.message for record in caplog.records)


@pytest.mark.parametrize("modality", ["chat", "vision", "utility"])
def test_every_modality_falls_back_to_its_own_default(modality: str) -> None:
    settings = _settings({"models": {"chat": "nope", "vision": "nope", "utility": "nope"}})
    resolver = ModelResolver(lambda: settings)

    resolved = resolver.resolve(modality)  # type: ignore[arg-type]  # parametrized literal

    assert resolved.id == MODEL_DEFAULTS[modality]


def test_settings_are_re_read_on_every_call() -> None:
    calls: list[int] = []
    models = ["glm-5.3", "deepseek-v4-pro"]

    def provider() -> Settings:
        calls.append(len(calls))
        selected = models[min(len(calls) - 1, len(models) - 1)]
        return _settings({"models": {"chat": selected}})

    resolver = ModelResolver(provider)

    assert resolver.resolve("chat").id == "glm-5.3"
    assert resolver.resolve("chat").id == "deepseek-v4-pro"
    assert len(calls) == 2


def test_an_explicit_settings_document_is_used_without_reading_the_file() -> None:
    def provider() -> Settings:  # pragma: no cover - must not be called
        raise AssertionError("the resolver must not reload settings when they are passed in")

    resolver = ModelResolver(provider)

    assert resolver.resolve("chat", _settings({"models": {"chat": "glm-5.3"}})).id == "glm-5.3"
