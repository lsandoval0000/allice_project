"""The bundled opencode-go model catalog.

Python mirror of ``src/shared/catalog.ts`` — one source per language, same 24 entries, same
order, same metadata. ``tests/test_catalog.py`` vendors the ids and asserts parity, so a drift
in either file fails the build instead of silently routing a model to the wrong wire protocol.

``endpointStyle`` is *metadata about how to call the model*, not a hint: the provider factory
switches on it (see :mod:`allice_core.llm.opencode`). Model ids are always the bare
opencode-go ids — never prefixed with a provider namespace.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "DEFAULT_CATALOG",
    "ENDPOINT_STYLES",
    "MODALITIES",
    "EndpointStyle",
    "ModelInfo",
    "ModelModality",
    "active_catalog",
    "bundled_model",
]

EndpointStyle: TypeAlias = Literal["openai-completions", "anthropic-messages", "google"]

ModelModality: TypeAlias = Literal["text", "vision"]

ENDPOINT_STYLES: tuple[EndpointStyle, ...] = (
    "openai-completions",
    "anthropic-messages",
    "google",
)
MODALITIES: tuple[ModelModality, ...] = ("text", "vision")


class ModelInfo(BaseModel):
    """One catalog entry.

    Parsed from the settings document (``opencode.catalog.models``) with the same field names
    the TypeScript side writes, so ``endpointStyle`` arrives camelCased. Construction from
    Python code uses the snake_case name.
    """

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    id: str = Field(min_length=1)
    modality: ModelModality = "text"
    endpoint_style: EndpointStyle = Field(default="openai-completions", alias="endpointStyle")

    @field_validator("modality", mode="before")
    @classmethod
    def _coerce_modality(cls, value: object) -> object:
        """A hand-edited file must never crash the sidecar: unknown modalities mean "text"."""
        return value if value in MODALITIES else "text"

    @field_validator("endpoint_style", mode="before")
    @classmethod
    def _coerce_style(cls, value: object) -> object:
        """Unknown styles degrade to the default route instead of raising."""
        return value if value in ENDPOINT_STYLES else "openai-completions"


#: Offline seed: the 24 approved opencode-go models (frozen, never written to).
DEFAULT_CATALOG: tuple[ModelInfo, ...] = (
    # Anthropic-style models speak ``.../go/anthropic/v1/messages``, Google-style ones have a
    # native endpoint; everything else speaks OpenAI chat completions.
    ModelInfo(id="gpt-6-luna", modality="vision", endpoint_style="openai-completions"),
    ModelInfo(id="claude-haiku-5-5", modality="vision", endpoint_style="anthropic-messages"),
    ModelInfo(id="gemini-4-argon-contributor", modality="vision", endpoint_style="google"),
    ModelInfo(id="kimi-k3.1-pro", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="glm-5.3", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="glm-5.3-flash", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="qwen3.8-max", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="qwen3.8-flash", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="minimax-m3.1-flash", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="deepseek-v4-pro", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="deepseek-v4.1-flash", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="grok-4.7", modality="vision", endpoint_style="openai-completions"),
    ModelInfo(id="mimo-v2.6-pro", modality="text", endpoint_style="openai-completions"),
    # ``text``, not ``vision``: the endpoint publishes no capabilities and no recorded request has
    # sent an image to this id. ``modality`` only drives a badge and a caption in the picker —
    # nothing routes or filters on it — so ``vision`` would assert a capability we cannot verify.
    ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="mimo-v2.5", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="mimo-v2.5-pro", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="step-5-preview", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="kimi-k2.7-code", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="longcat-2.0", modality="text", endpoint_style="openai-completions"),
    ModelInfo(
        id="muse-spark-1.3-contributor", modality="text", endpoint_style="openai-completions"
    ),
    ModelInfo(id="hy4-preview", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="beam-free", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="qwen3.7-plus", modality="text", endpoint_style="openai-completions"),
    ModelInfo(id="minimax-m3", modality="text", endpoint_style="openai-completions"),
)

_BUNDLED_BY_ID: dict[str, ModelInfo] = {model.id: model for model in DEFAULT_CATALOG}


def bundled_model(model_id: str) -> ModelInfo | None:
    """Look a model up in the bundled list (used to enrich synced entries)."""
    return _BUNDLED_BY_ID.get(model_id)


def active_catalog(synced: Sequence[ModelInfo]) -> Sequence[ModelInfo]:
    """The catalog the resolver must use: a non-empty synced cache wins over the seed.

    Mirrors ``activeCatalog()`` in ``src/shared/catalog.ts`` — the precedence is decided here
    only, so the picker and the backend can never disagree.
    """
    return tuple(synced) if synced else DEFAULT_CATALOG
