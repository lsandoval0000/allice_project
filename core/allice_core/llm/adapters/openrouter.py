"""OpenRouter: one key, hundreds of upstream models addressed as ``vendor/model``."""

from __future__ import annotations

from typing import Final

import httpx2

from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS

DEFAULT_BASE_URL: Final = PROVIDERS["openrouter"].default_base_url

#: OpenRouter's app attribution header; harmless and lets the user find Allice in their activity.
APP_TITLE: Final = "Allice"


def build(
    info: ModelInfo,
    *,
    key: str,
    base_url: str | None,
    http_client: httpx2.AsyncClient | None = None,
) -> RoutedModel:
    from openai import AsyncOpenAI
    from pydantic_ai.models.openrouter import OpenRouterModel
    from pydantic_ai.providers.openrouter import OpenRouterProvider

    from allice_core.llm.adapters import USER_AGENT

    url = base_url or DEFAULT_BASE_URL
    client = AsyncOpenAI(
        base_url=url,
        api_key=key,
        default_headers={"User-Agent": USER_AGENT, "X-Title": APP_TITLE},
        http_client=http_client,
    )
    model = OpenRouterModel(info.id, provider=OpenRouterProvider(openai_client=client))
    return RoutedModel(
        info=info,
        model=model,
        endpoint_style="openai-completions",
        base_url=url,
        client=client,
        provider="openrouter",
    )


async def list_models(
    *, key: str, base_url: str | None, client: httpx2.AsyncClient
) -> list[ModelInfo]:
    response = await client.get(
        f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/models",
        headers={"Authorization": f"Bearer {key}"},
    )
    response.raise_for_status()
    models: list[ModelInfo] = []
    for entry in response.json()["data"]:
        inputs = (entry.get("architecture") or {}).get("input_modalities") or []
        models.append(ModelInfo(id=entry["id"], modality="vision" if "image" in inputs else "text"))
    return models
