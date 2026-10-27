"""The model providers Allice can route a turn through (GR-007).

This is the single Python registry; ``src/shared/providers.ts`` mirrors it for the UI. opencode-go
stays the default for every slot, so a settings document written before providers existed keeps
resolving exactly as it did.

Key variables carry an ``ALLICE_`` prefix on purpose: a developer's own ``OPENAI_API_KEY`` must
never be picked up (and billed) by accident.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias, get_args

__all__ = [
    "DEFAULT_PROVIDER",
    "PROVIDERS",
    "PROVIDER_IDS",
    "ProviderId",
    "ProviderKind",
    "ProviderSpec",
    "is_provider_id",
]

ProviderId: TypeAlias = Literal[
    "opencode", "openrouter", "openai", "anthropic", "gemini", "ollama", "lmstudio"
]
ProviderKind: TypeAlias = Literal["cloud", "local"]

PROVIDER_IDS: Final[tuple[ProviderId, ...]] = get_args(ProviderId)
DEFAULT_PROVIDER: Final[ProviderId] = "opencode"


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """Static facts about one provider; nothing here is user-configurable."""

    id: ProviderId
    label: str
    kind: ProviderKind
    #: Environment variable holding the key, or ``None`` when the provider needs no key.
    key_env: str | None
    default_base_url: str

    @property
    def needs_key(self) -> bool:
        return self.key_env is not None


PROVIDERS: Final[Mapping[ProviderId, ProviderSpec]] = {
    spec.id: spec
    for spec in (
        ProviderSpec(
            "opencode",
            "opencode-go",
            "cloud",
            "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY",
            "https://opencode.ai/inference/go/openai/v1",
        ),
        ProviderSpec(
            "openrouter",
            "OpenRouter",
            "cloud",
            "ALLICE_OPENROUTER_API_KEY",
            "https://openrouter.ai/api/v1",
        ),
        ProviderSpec(
            "openai", "OpenAI", "cloud", "ALLICE_OPENAI_API_KEY", "https://api.openai.com/v1"
        ),
        ProviderSpec(
            "anthropic",
            "Anthropic",
            "cloud",
            "ALLICE_ANTHROPIC_API_KEY",
            "https://api.anthropic.com",
        ),
        ProviderSpec(
            "gemini",
            "Google Gemini",
            "cloud",
            "ALLICE_GEMINI_API_KEY",
            "https://generativelanguage.googleapis.com",
        ),
        # Native Ollama API root; the OpenAI-compatible route is this plus ``/v1``.
        ProviderSpec("ollama", "Ollama", "local", None, "http://127.0.0.1:11434"),
        ProviderSpec("lmstudio", "LM Studio", "local", None, "http://127.0.0.1:1234/v1"),
    )
}


def is_provider_id(value: object) -> bool:
    """True when ``value`` names a registered provider."""
    return isinstance(value, str) and value in PROVIDERS
