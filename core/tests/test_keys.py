"""Provider registry and key lookup: env first, keychain second, never a secret in a message."""

from __future__ import annotations

import pytest

from allice_core.llm import keys
from allice_core.llm.providers import PROVIDER_IDS, PROVIDERS


class MemoryKeychain:
    """Stands in for ``keyring``: the three calls ``keys`` makes, kept in a dict."""

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if (service, username) not in self.store:
            raise LookupError("nothing stored")
        del self.store[(service, username)]


class BrokenKeychain(MemoryKeychain):
    def get_password(self, service: str, username: str) -> str | None:
        raise RuntimeError("keychain locked")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise RuntimeError("keychain locked")


@pytest.fixture
def keychain(monkeypatch: pytest.MonkeyPatch) -> MemoryKeychain:
    for spec in PROVIDERS.values():
        if spec.key_env:
            monkeypatch.delenv(spec.key_env, raising=False)
    memory = MemoryKeychain()
    monkeypatch.setattr(keys, "_backend", lambda: memory)
    return memory


def test_the_registry_covers_every_provider_once() -> None:
    assert PROVIDER_IDS == (
        "opencode",
        "openrouter",
        "openai",
        "anthropic",
        "gemini",
        "ollama",
        "lmstudio",
    )
    assert set(PROVIDERS) == set(PROVIDER_IDS)
    assert PROVIDERS["opencode"].key_env == "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY"


def test_key_variables_are_prefixed_so_ambient_keys_are_never_used() -> None:
    for spec in PROVIDERS.values():
        if spec.key_env is not None:
            assert spec.key_env.startswith("ALLICE_"), spec.id


def test_local_providers_need_no_key(keychain: MemoryKeychain) -> None:
    for provider in ("ollama", "lmstudio"):
        assert PROVIDERS[provider].kind == "local"
        assert keys.get_key(provider) == ""
        assert keys.key_source(provider) is None


def test_the_environment_wins_over_the_keychain(
    keychain: MemoryKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys.set_key("openrouter", "  stored-key ")
    assert keys.get_key("openrouter") == "stored-key"
    assert keys.key_source("openrouter") == "keychain"

    monkeypatch.setenv("ALLICE_OPENROUTER_API_KEY", "env-key")
    assert keys.get_key("openrouter") == "env-key"
    assert keys.key_source("openrouter") == "env"


def test_a_missing_key_names_the_variable_not_a_value(keychain: MemoryKeychain) -> None:
    with pytest.raises(keys.NoKeyError) as raised:
        keys.get_key("anthropic")

    assert "ALLICE_ANTHROPIC_API_KEY" in str(raised.value)
    assert raised.value.provider == "anthropic"
    assert keys.key_source("anthropic") is None


def test_set_rejects_blank_keys_and_keyless_providers(keychain: MemoryKeychain) -> None:
    with pytest.raises(ValueError):
        keys.set_key("openai", "   ")
    with pytest.raises(ValueError):
        keys.set_key("ollama", "anything")
    assert keychain.store == {}


def test_delete_is_idempotent(keychain: MemoryKeychain) -> None:
    keys.set_key("gemini", "g-key")
    keys.delete_key("gemini")
    keys.delete_key("gemini")
    assert keys.key_source("gemini") is None


def test_a_broken_keychain_degrades_to_environment_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keys, "_backend", lambda: BrokenKeychain())
    monkeypatch.setenv("ALLICE_OPENAI_API_KEY", "env-only")

    assert keys.get_key("openai") == "env-only"
    with pytest.raises(keys.NoKeyError):
        keys.get_key("gemini")
    with pytest.raises(keys.KeychainUnavailableError):
        keys.set_key("gemini", "g-key")


def test_no_keyring_installed_means_environment_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keys, "_backend", lambda: None)
    monkeypatch.delenv("ALLICE_GEMINI_API_KEY", raising=False)

    assert keys.key_source("gemini") is None
    with pytest.raises(keys.KeychainUnavailableError):
        keys.set_key("gemini", "g-key")
    keys.delete_key("gemini")  # nothing to delete, nothing raised


def test_redact_hides_every_loaded_key(
    keychain: MemoryKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY", "oc-secret")
    keys.set_key("openai", "sk-secret")

    text = keys.redact("401 for oc-secret and Bearer sk-secret")

    assert "oc-secret" not in text
    assert "sk-secret" not in text
    assert text == "401 for *** and Bearer ***"
