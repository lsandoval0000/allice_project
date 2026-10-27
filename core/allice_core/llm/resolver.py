"""Maps a modality slot (``models.chat`` / ``vision`` / ``utility``) to a catalog entry.

The resolver is deliberately stateless: it is handed (or fetches) the *current* settings on
every call, so switching the chat model in Settings → Models changes the backend on the very
next turn with no sync protocol. There is no cache to invalidate — by design.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from allice_core.config import MODEL_DEFAULTS, Modality, Settings, SettingsProvider, load_settings
from allice_core.llm.catalog import ModelInfo, active_catalog, bundled_model
from allice_core.llm.providers import ProviderId

__all__ = ["DEFAULT_MODEL", "ModelResolver", "ResolvedModel"]

logger = logging.getLogger(__name__)

#: The openai-completions chat model the provider factory falls back to when a route is
#: unsupported (see :func:`allice_core.llm.opencode.build_model`).
DEFAULT_MODEL: str = MODEL_DEFAULTS["chat"]


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    """A slot's provider plus the catalog entry to call on it."""

    provider: ProviderId
    info: ModelInfo


class ModelResolver:
    """Resolve ``settings.models.<modality>`` to a :class:`ModelInfo` from the active catalog."""

    def __init__(self, settings_provider: SettingsProvider = load_settings) -> None:
        self._settings_provider = settings_provider

    def resolve(self, modality: Modality, settings: Settings | None = None) -> ModelInfo:
        """Return the catalog entry for ``modality``.

        Resolution order:

        1. the id configured for the slot, looked up in the *active* catalog (a non-empty
           synced cache wins over the bundled seed);
        2. the same id from the bundled seed (a synced catalog may be partial — synced entries
           carry no endpoint metadata, so the seed is the better source of truth for ids it
           already knows);
        3. the documented per-modality default, with a warning.
        """
        current = settings if settings is not None else self._settings_provider()
        requested = getattr(current.models, modality)

        for model in active_catalog(current.opencode.catalog.models):
            if model.id == requested:
                return model

        bundled = bundled_model(requested)
        if bundled is not None:
            logger.info(
                "model %r is not in the active catalog; using the bundled metadata (%s)",
                requested,
                bundled.endpoint_style,
            )
            return bundled

        fallback_id = MODEL_DEFAULTS[modality]
        logger.warning(
            "model %r is not a known opencode-go model; falling back to %r for %r",
            requested,
            fallback_id,
            modality,
        )
        fallback = bundled_model(fallback_id)
        if fallback is None:  # pragma: no cover - the bundled seed always contains the default
            return ModelInfo(id=fallback_id, modality="text", endpoint_style="openai-completions")
        return fallback

    def resolve_slot(self, modality: Modality, settings: Settings | None = None) -> ResolvedModel:
        """Return the provider and model for ``modality`` (GR-007).

        opencode-go resolves exactly as :meth:`resolve` always has. Any other provider looks the
        id up in its own synced catalog and otherwise takes it as typed: remote catalogs are
        not exhaustive, and an id the provider does not know fails the turn with that
        provider's own error instead of being swapped for a different model.
        """
        current = settings if settings is not None else self._settings_provider()
        provider = getattr(current.models.providers, modality)
        if provider == "opencode":
            return ResolvedModel(provider, self.resolve(modality, current))

        requested = getattr(current.models, modality)
        for model in getattr(current.providers, provider).catalog.models:
            if model.id == requested:
                return ResolvedModel(provider, model)
        return ResolvedModel(provider, ModelInfo(id=requested))
