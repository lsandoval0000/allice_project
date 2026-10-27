"""Catalog parity with ``src/shared/catalog.ts`` and the synced-catalog precedence rule.

The vendored list below is the parity contract: if either the TypeScript catalog or the Python
mirror drifts, this test fails. Keep it in sync with the TS file by hand — that is the point.
"""

from __future__ import annotations

import pytest

from allice_core.llm.catalog import (
    DEFAULT_CATALOG,
    ModelInfo,
    active_catalog,
    bundled_model,
)

VENDORED_CATALOG: tuple[tuple[str, str, str], ...] = (
    ("gpt-6-luna", "vision", "openai-completions"),
    ("claude-haiku-5-5", "vision", "anthropic-messages"),
    ("gemini-4-argon-contributor", "vision", "google"),
    ("kimi-k3.1-pro", "text", "openai-completions"),
    ("glm-5.3", "text", "openai-completions"),
    ("glm-5.3-flash", "text", "openai-completions"),
    ("qwen3.8-max", "text", "openai-completions"),
    ("qwen3.8-flash", "text", "openai-completions"),
    ("minimax-m3.1-flash", "text", "openai-completions"),
    ("deepseek-v4-pro", "text", "openai-completions"),
    ("deepseek-v4.1-flash", "text", "openai-completions"),
    ("grok-4.7", "vision", "openai-completions"),
    ("mimo-v2.6-pro", "text", "openai-completions"),
    ("mimo-v2.6-flash", "text", "openai-completions"),
    ("mimo-v2.5", "text", "openai-completions"),
    ("mimo-v2.5-pro", "text", "openai-completions"),
    ("step-5-preview", "text", "openai-completions"),
    ("kimi-k2.7-code", "text", "openai-completions"),
    ("longcat-2.0", "text", "openai-completions"),
    ("muse-spark-1.3-contributor", "text", "openai-completions"),
    ("hy4-preview", "text", "openai-completions"),
    ("beam-free", "text", "openai-completions"),
    ("qwen3.7-plus", "text", "openai-completions"),
    ("minimax-m3", "text", "openai-completions"),
)


def test_bundled_catalog_mirrors_the_typescript_list() -> None:
    mirrored = tuple((m.id, m.modality, m.endpoint_style) for m in DEFAULT_CATALOG)

    assert len(VENDORED_CATALOG) == 24
    assert mirrored == VENDORED_CATALOG


def test_bundled_ids_are_unique_and_bare() -> None:
    ids = [model.id for model in DEFAULT_CATALOG]

    assert len(ids) == len(set(ids))
    assert all("/" not in model_id for model_id in ids)


def test_every_endpoint_style_is_represented() -> None:
    assert {model.endpoint_style for model in DEFAULT_CATALOG} == {
        "openai-completions",
        "anthropic-messages",
        "google",
    }


def test_bundled_lookup() -> None:
    assert bundled_model("glm-5.3-flash") == ModelInfo(
        id="glm-5.3-flash", modality="text", endpoint_style="openai-completions"
    )
    assert bundled_model("not-a-model") is None


def test_active_catalog_prefers_a_non_empty_synced_cache() -> None:
    synced = [
        ModelInfo(id="house-model", modality="text", endpoint_style="anthropic-messages"),
    ]

    assert active_catalog(synced) == tuple(synced)
    assert active_catalog([]) == DEFAULT_CATALOG


def test_model_info_parses_the_settings_shape() -> None:
    parsed = ModelInfo.model_validate(
        {"id": "house-model", "modality": "vision", "endpointStyle": "anthropic-messages"}
    )

    assert parsed == ModelInfo(
        id="house-model", modality="vision", endpoint_style="anthropic-messages"
    )


@pytest.mark.parametrize(
    ("document", "expected_style", "expected_modality"),
    [
        ({"id": "m", "endpointStyle": "google"}, "google", "text"),
        ({"id": "m", "endpointStyle": "carrier-pigeon"}, "openai-completions", "text"),
        ({"id": "m", "endpointStyle": 7}, "openai-completions", "text"),
        ({"id": "m", "modality": "audio"}, "openai-completions", "text"),
        ({"id": "m"}, "openai-completions", "text"),
    ],
)
def test_model_info_coerces_unknown_metadata(
    document: dict[str, object], expected_style: str, expected_modality: str
) -> None:
    parsed = ModelInfo.model_validate(document)

    assert parsed.endpoint_style == expected_style
    assert parsed.modality == expected_modality
