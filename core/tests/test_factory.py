"""Slot → (provider, model) → routed model. opencode-go must behave exactly as before GR-007."""

from __future__ import annotations

import pytest

from allice_core.config import Settings
from allice_core.llm import adapters, keys
from allice_core.llm.factory import ProviderNotAvailableError, build_model
from allice_core.llm.opencode import DEFAULT_BASE_URL, KEY_ENV_VAR, NoKeyError
from allice_core.llm.resolver import ModelResolver


def _settings(document: dict[str, object]) -> Settings:
    return Settings.model_validate(document)


def test_an_old_document_resolves_every_slot_to_opencode() -> None:
    settings = _settings({"models": {"chat": "glm-5.3"}})
    resolver = ModelResolver(lambda: settings)

    for slot in ("chat", "vision", "utility"):
        resolved = resolver.resolve_slot(slot)
        assert resolved.provider == "opencode"
        assert resolved.info == resolver.resolve(slot)


def test_another_provider_uses_its_own_catalog_entry() -> None:
    settings = _settings(
        {
            "models": {"vision": "llava:13b", "providers": {"vision": "ollama"}},
            "providers": {
                "ollama": {"catalog": {"models": [{"id": "llava:13b", "modality": "vision"}]}}
            },
        }
    )

    resolved = ModelResolver(lambda: settings).resolve_slot("vision")

    assert resolved.provider == "ollama"
    assert resolved.info.id == "llava:13b"
    assert resolved.info.modality == "vision"


def test_an_id_missing_from_the_catalog_is_kept_as_typed() -> None:
    # No silent swap to an opencode default: the provider reports an unknown id itself.
    settings = _settings(
        {"models": {"chat": "openai/gpt-6-luna", "providers": {"chat": "openrouter"}}}
    )

    resolved = ModelResolver(lambda: settings).resolve_slot("chat")

    assert resolved.provider == "openrouter"
    assert resolved.info.id == "openai/gpt-6-luna"


def test_opencode_builds_as_before(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "test-key")
    settings = _settings({"models": {"chat": "glm-5.3"}})

    routed = build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)

    assert routed.info.id == "glm-5.3"
    assert routed.base_url == DEFAULT_BASE_URL
    assert routed.client.api_key == "test-key"


def test_opencode_can_take_its_key_from_the_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)

    class OneKey:
        def get_password(self, service: str, username: str) -> str | None:
            return "chain-key" if username == "opencode" else None

        def set_password(self, service: str, username: str, password: str) -> None: ...

        def delete_password(self, service: str, username: str) -> None: ...

    monkeypatch.setattr(keys, "_backend", OneKey)
    settings = _settings({})

    routed = build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)

    assert routed.client.api_key == "chain-key"


def test_a_provider_without_a_key_fails_with_the_key_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ALLICE_OPENAI_API_KEY", raising=False)
    settings = _settings({"models": {"chat": "gpt-6-luna", "providers": {"chat": "openai"}}})

    with pytest.raises(NoKeyError, match="ALLICE_OPENAI_API_KEY"):
        build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)


def test_a_provider_without_an_adapter_fails_readably(monkeypatch: pytest.MonkeyPatch) -> None:
    # Every registered provider has an adapter today; the guard stays for the next one added.
    monkeypatch.delitem(adapters.BUILDERS, "ollama")
    settings = _settings({"models": {"chat": "qwen3:4b", "providers": {"chat": "ollama"}}})

    with pytest.raises(ProviderNotAvailableError, match="Ollama"):
        build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)


def test_a_cloud_provider_builds_through_its_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLICE_OPENROUTER_API_KEY", "or-key")
    settings = _settings(
        {
            "models": {"chat": "anthropic/claude-haiku-5-5", "providers": {"chat": "openrouter"}},
            "providers": {"openrouter": {"baseUrl": "https://or.example.test/api/v1"}},
        }
    )

    routed = build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)

    assert routed.provider == "openrouter"
    assert routed.base_url == "https://or.example.test/api/v1"
    assert routed.client.api_key == "or-key"
