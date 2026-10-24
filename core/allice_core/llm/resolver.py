"""Maps a modality slot (``models.chat`` / ``vision`` / ``utility``) to a catalog entry.

The resolver is deliberately stateless: it is handed (or fetches) the *current* settings on
every call, so switching the chat model in Settings → Models changes the backend on the very
next turn with no sync protocol. There is no cache to invalidate — by design.
"""

from __future__ import annotations

import logging

from allice_core.config import MODEL_DEFAULTS, Modality, Settings, SettingsProvider, load_settings
from allice_core.llm.catalog import ModelInfo, active_catalog, bundled_model

__all__ = ["DEFAULT_MODEL", "ModelResolver"]

logger = logging.getLogger(__name__)

#: The openai-completions chat model the provider factory falls back to when a route is
#: unsupported (see :func:`allice_core.llm.opencode.build_model`).
DEFAULT_MODEL: str = MODEL_DEFAULTS["chat"]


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
