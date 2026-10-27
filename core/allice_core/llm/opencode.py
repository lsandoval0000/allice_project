"""The opencode-go provider factory — the only way this app talks to a model.

Everything routes through the user's opencode-go subscription: no vendor SDK is used as a
client, only as PydanticAI's transport pointed at opencode-go endpoints.

Wiring rules (GR-002, plan ruling R-003):

* ``DEFAULT_BASE_URL`` is the OpenAI-compatible gateway; Anthropic-style models use
  ``/go/anthropic/v1``; Google-style models are not implemented yet and fall back.
* Model ids are **bare** (``glm-5.3``, never ``opencode-go/glm-5.3``).
* Every request carries ``User-Agent: allice/1.0`` and a stable ``x-opencode-session`` id —
  one uuid4 per sidecar process, so the gateway can route and cache per conversation. The
  SDK clients are built directly (``AsyncOpenAI`` / ``AsyncAnthropic``) because
  ``OpenAIProvider(base_url=…)`` cannot add default headers.
* The endpoint style always comes from catalog metadata (:class:`ModelInfo`), never from a
  hardcoded id list.
"""

from __future__ import annotations

import logging
import os
import uuid
from dataclasses import dataclass, replace
from functools import cache
from typing import TYPE_CHECKING, Any, Final

from pydantic_ai.models import Model

from allice_core.config import MODEL_DEFAULTS
from allice_core.llm.catalog import EndpointStyle, ModelInfo, bundled_model

if TYPE_CHECKING:
    # Never imported at startup: the Anthropic SDK alone is ~5 s of module loading on Windows
    # (it ships ~2500 generated resource modules), which would blow the supervisor's 5 s
    # connect budget. Only the `anthropic-messages` route needs it, so it is imported lazily.
    pass

__all__ = [
    "ANTHROPIC_BASE_URL",
    "DEFAULT_BASE_URL",
    "KEY_ENV_VAR",
    "SESSION_HEADER",
    "USER_AGENT",
    "NoKeyError",
    "RoutedModel",
    "build_model",
    "has_subscription_key",
    "session_id",
    "subscription_key",
]

logger = logging.getLogger(__name__)

#: OpenAI-compatible gateway (``/chat/completions`` + ``/responses``).
DEFAULT_BASE_URL: Final = "https://opencode.ai/inference/go/openai/v1"

#: Anthropic-style gateway (``/messages``).
ANTHROPIC_BASE_URL: Final = "https://opencode.ai/inference/go/anthropic/v1"

USER_AGENT: Final = "allice/1.0"
SESSION_HEADER: Final = "x-opencode-session"

#: The only credential this app understands.
KEY_ENV_VAR: Final = "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY"


class NoKeyError(RuntimeError):
    """Raised when ``ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`` is missing or empty."""


@cache
def session_id() -> str:
    """The process-lifetime ``x-opencode-session`` id (stable per sidecar run)."""
    return str(uuid.uuid4())


def has_subscription_key() -> bool:
    """True when a subscription key is configured — never exposes the value."""
    return bool(os.environ.get(KEY_ENV_VAR, "").strip())


def subscription_key() -> str:
    """The opencode-go subscription key, or :class:`NoKeyError` when unset."""
    key = os.environ.get(KEY_ENV_VAR, "").strip()
    if not key:
        raise NoKeyError(
            f"{KEY_ENV_VAR} is not set: Allice can only reach models through the "
            "opencode-go subscription."
        )
    return key


@dataclass(frozen=True, slots=True)
class RoutedModel:
    """A model instance plus the route it was built for (handy for logs and tests)."""

    info: ModelInfo
    model: Model
    endpoint_style: EndpointStyle
    base_url: str
    #: The SDK client the model talks through: ``AsyncOpenAI``, ``AsyncAnthropic`` or Gemini's
    #: ``google.genai.Client``. Loosely typed on purpose — only diagnostics and tests read it.
    client: Any
    used_fallback: bool = False
    #: Which provider serves the turn; opencode-go unless an adapter says otherwise (GR-007).
    provider: str = "opencode"


def _headers(session: str) -> dict[str, str]:
    return {"User-Agent": USER_AGENT, SESSION_HEADER: session}


def _openai_style(
    info: ModelInfo,
    *,
    base_url: str,
    api_key: str,
    session: str,
) -> RoutedModel:
    # Local imports keep the OpenAI SDK (and pydantic-ai's provider module) off the startup
    # path; see the note on the TYPE_CHECKING block above.
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    client = AsyncOpenAI(
        base_url=base_url,
        api_key=api_key,
        default_headers=_headers(session),
    )
    model = OpenAIChatModel(info.id, provider=OpenAIProvider(openai_client=client))
    return RoutedModel(
        info=info,
        model=model,
        endpoint_style="openai-completions",
        base_url=base_url,
        client=client,
    )


def build_model(
    info: ModelInfo,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    session: str | None = None,
) -> RoutedModel:
    """Build a PydanticAI model for ``info``, routed by its catalog endpoint style.

    Args:
        info: The catalog entry to call (``info.id`` is the bare opencode-go id).
        base_url: ``opencode.baseUrl`` override for the OpenAI-compatible route.
        api_key: Explicit key (tests, tooling); defaults to the env var.
        session: Explicit session id; defaults to the process-lifetime one.

    Raises:
        NoKeyError: when no key is available — before any request is attempted.
    """
    key = api_key if api_key is not None else subscription_key()
    sid = session or session_id()
    openai_base = base_url or DEFAULT_BASE_URL

    if info.endpoint_style == "openai-completions":
        return _openai_style(info, base_url=openai_base, api_key=key, session=sid)

    if info.endpoint_style == "anthropic-messages":
        # The one heavy import this app has: deferred to the first Anthropic-style turn.
        from anthropic import AsyncAnthropic
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        client = AsyncAnthropic(
            base_url=ANTHROPIC_BASE_URL,
            api_key=key,
            default_headers=_headers(sid),
        )
        model = AnthropicModel(info.id, provider=AnthropicProvider(anthropic_client=client))
        return RoutedModel(
            info=info,
            model=model,
            endpoint_style="anthropic-messages",
            base_url=ANTHROPIC_BASE_URL,
            client=client,
        )

    # google (and anything the catalog later adds): no native route implemented yet, so use
    # the default OpenAI-compatible chat model instead of failing the turn.
    fallback_info = bundled_model(MODEL_DEFAULTS["chat"]) or ModelInfo(
        id=MODEL_DEFAULTS["chat"], modality="text", endpoint_style="openai-completions"
    )
    logger.warning(
        "endpoint style %r of model %r is not implemented; routing the turn through %r "
        "(openai-completions) instead",
        info.endpoint_style,
        info.id,
        fallback_info.id,
    )
    routed = _openai_style(fallback_info, base_url=openai_base, api_key=key, session=sid)
    return replace(routed, used_fallback=True)
