"""Provider keys: read from the environment first, then from the system keychain.

The core is the only component that touches the keychain (Windows Credential Manager / macOS
Keychain, through ``keyring``); the Settings window can *write* a key through
``PUT /providers/{id}/key`` but nothing ever reads one back out of this process. An environment
variable always wins, so a launch-time key keeps working exactly as before GR-007.

A missing or broken keychain backend is never fatal: keys then come from the environment only.
That includes ``keyring`` not being installed at all — it is imported lazily through
:func:`_backend`, which tests replace with an in-memory store.
"""

from __future__ import annotations

import logging
import os
from typing import Final, Literal, Protocol, TypeAlias, cast

from allice_core.llm.opencode import NoKeyError as _OpenCodeNoKeyError
from allice_core.llm.providers import PROVIDERS, ProviderId

__all__ = [
    "KEYRING_SERVICE",
    "KeySource",
    "Keychain",
    "KeychainUnavailableError",
    "NoKeyError",
    "delete_key",
    "get_key",
    "key_source",
    "redact",
    "set_key",
]

logger = logging.getLogger(__name__)

#: Keychain service name; the account is the provider id.
KEYRING_SERVICE: Final = "Allice"

KeySource: TypeAlias = Literal["env", "keychain"]


class KeychainUnavailableError(RuntimeError):
    """No usable keychain backend (``keyring`` missing, or the OS store refused)."""


class Keychain(Protocol):
    """The three ``keyring`` calls this module uses."""

    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


def _backend() -> Keychain | None:
    """The ``keyring`` module, or ``None`` when it is not installed."""
    try:
        import keyring
    except ImportError:
        return None
    return cast(Keychain, keyring)


class NoKeyError(_OpenCodeNoKeyError):
    """The provider needs a key and none is configured. The message never contains a key.

    A subclass of the opencode error so every ``except NoKeyError`` written before GR-007 (the
    agent's turn guard) also catches the other providers' missing keys.
    """

    def __init__(self, provider: ProviderId) -> None:
        spec = PROVIDERS[provider]
        super().__init__(
            f"{spec.key_env} is not set: {spec.label} is unavailable until its key is configured "
            "(environment variable or Settings → Providers)."
        )
        self.provider = provider


def _env_key(provider: ProviderId) -> str:
    env = PROVIDERS[provider].key_env
    return os.environ.get(env, "").strip() if env else ""


def _keychain_key(provider: ProviderId) -> str:
    backend = _backend()
    if backend is None:
        return ""
    try:
        stored = backend.get_password(KEYRING_SERVICE, provider)
    except Exception as exc:  # any backend failure degrades to env-only, never crashes a turn
        logger.warning("system keychain unavailable (%s); using environment keys only", exc)
        return ""
    return stored.strip() if stored else ""


def key_source(provider: ProviderId) -> KeySource | None:
    """Where the provider's key would come from, or ``None`` when it has none."""
    if not PROVIDERS[provider].needs_key:
        return None
    if _env_key(provider):
        return "env"
    if _keychain_key(provider):
        return "keychain"
    return None


def get_key(provider: ProviderId) -> str:
    """The provider's key (``""`` for keyless providers). Raises :class:`NoKeyError`."""
    if not PROVIDERS[provider].needs_key:
        return ""
    key = _env_key(provider) or _keychain_key(provider)
    if not key:
        raise NoKeyError(provider)
    return key


def set_key(provider: ProviderId, value: str) -> None:
    """Store a key in the keychain.

    Raises:
        ValueError: blank key, or a provider that does not use one.
        KeychainUnavailableError: no keychain backend could store it.
    """
    if not PROVIDERS[provider].needs_key:
        raise ValueError(f"{PROVIDERS[provider].label} does not use a key")
    key = value.strip()
    if not key:
        raise ValueError("the key is empty")
    backend = _backend()
    if backend is None:
        raise KeychainUnavailableError("the system keychain is not available (keyring missing)")
    try:
        backend.set_password(KEYRING_SERVICE, provider, key)
    except Exception as exc:
        raise KeychainUnavailableError(f"the system keychain refused the key: {exc}") from exc


def delete_key(provider: ProviderId) -> None:
    """Remove the stored key; a key that was never stored is not an error."""
    backend = _backend()
    if backend is None:
        return
    try:
        backend.delete_password(KEYRING_SERVICE, provider)
    except Exception as exc:  # PasswordDeleteError (nothing stored) or a backend failure
        logger.info("no stored key removed for %s (%s)", provider, type(exc).__name__)


def redact(text: str) -> str:
    """Replace every configured key in ``text`` with ``***`` (errors, logs, event details)."""
    for provider, spec in PROVIDERS.items():
        if not spec.needs_key:
            continue
        for key in (_env_key(provider), _keychain_key(provider)):
            if key:
                text = text.replace(key, "***")
    return text
