"""Per-provider adapters (GR-007): ``build`` a routed model and ``list_models`` for the catalog.

Every adapter builds its SDK client itself with the key it is handed, so no SDK ever falls back
to an ambient ``OPENAI_API_KEY`` / ``GOOGLE_API_KEY``. SDK imports stay inside the functions:
the sidecar must not pay for them at startup.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Final

from allice_core.llm.adapters import anthropic, gemini, lmstudio, ollama, openai, openrouter

if TYPE_CHECKING:
    from allice_core.llm.catalog_fetch import Lister
    from allice_core.llm.opencode import RoutedModel
    from allice_core.llm.providers import ProviderId

__all__ = ["BUILDERS", "LISTERS", "USER_AGENT"]

#: Sent by every adapter; the same product token opencode-go already receives.
USER_AGENT: Final = "allice/1.0"

Builder = Callable[..., "RoutedModel"]

BUILDERS: Final[Mapping[ProviderId, Builder]] = {
    "openrouter": openrouter.build,
    "openai": openai.build,
    "anthropic": anthropic.build,
    "gemini": gemini.build,
    "ollama": ollama.build,
    "lmstudio": lmstudio.build,
}

LISTERS: Final[Mapping[ProviderId, Lister]] = {
    "openrouter": openrouter.list_models,
    "openai": openai.list_models,
    "anthropic": anthropic.list_models,
    "gemini": gemini.list_models,
    "ollama": ollama.list_models,
    "lmstudio": lmstudio.list_models,
}
