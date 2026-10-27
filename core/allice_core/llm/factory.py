"""Builds the model for a resolved slot, dispatching on its provider (GR-007).

opencode-go goes through :func:`allice_core.llm.opencode.build_model` unchanged (same URLs,
``User-Agent`` and ``x-opencode-session``); the only difference is that its key may now also come
from the system keychain. Providers whose adapter has not landed yet fail the turn with
:class:`ProviderNotAvailableError` — a readable reply error, never a crash.
"""

from __future__ import annotations

from allice_core.config import Settings
from allice_core.llm import keys, opencode
from allice_core.llm.adapters import BUILDERS
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS, ProviderId
from allice_core.llm.resolver import ResolvedModel

__all__ = ["ProviderNotAvailableError", "build_model"]


class ProviderNotAvailableError(RuntimeError):
    """The slot names a provider this build cannot call yet."""

    def __init__(self, provider: ProviderId) -> None:
        super().__init__(
            f"{PROVIDERS[provider].label} is not available in this version of Allice yet; "
            "pick another provider in Settings → Models."
        )
        self.provider = provider


def build_model(resolved: ResolvedModel, settings: Settings) -> RoutedModel:
    """The PydanticAI model for ``resolved``. Raises :class:`keys.NoKeyError` before any request."""
    if resolved.provider == "opencode":
        return opencode.build_model(
            resolved.info,
            base_url=settings.opencode.base_url,
            api_key=keys.get_key("opencode"),
        )
    # Key first: a missing key is the more useful message even before the adapter exists.
    key = keys.get_key(resolved.provider)
    builder = BUILDERS.get(resolved.provider)
    if builder is None:
        raise ProviderNotAvailableError(resolved.provider)
    section = getattr(settings.providers, resolved.provider)
    return builder(resolved.info, key=key, base_url=section.base_url)
