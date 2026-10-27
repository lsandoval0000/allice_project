"""Anthropic directly (Messages API)."""

from __future__ import annotations

from typing import Final

import httpx2

from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS

DEFAULT_BASE_URL: Final = PROVIDERS["anthropic"].default_base_url
API_VERSION: Final = "2023-06-01"
#: The listing is paginated; this bounds a misbehaving cursor.
MAX_PAGES: Final = 20


def build(
    info: ModelInfo,
    *,
    key: str,
    base_url: str | None,
    http_client: httpx2.AsyncClient | None = None,
) -> RoutedModel:
    from anthropic import AsyncAnthropic
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.providers.anthropic import AnthropicProvider

    from allice_core.llm.adapters import USER_AGENT

    url = base_url or DEFAULT_BASE_URL
    client = AsyncAnthropic(
        base_url=url,
        api_key=key,
        default_headers={"User-Agent": USER_AGENT},
        http_client=http_client,
    )
    model = AnthropicModel(info.id, provider=AnthropicProvider(anthropic_client=client))
    return RoutedModel(
        info=info,
        model=model,
        endpoint_style="anthropic-messages",
        base_url=url,
        client=client,
        provider="anthropic",
    )


async def list_models(
    *, key: str, base_url: str | None, client: httpx2.AsyncClient
) -> list[ModelInfo]:
    url = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/v1/models"
    headers = {"x-api-key": key, "anthropic-version": API_VERSION}
    params: dict[str, str | int] = {"limit": 1000}
    models: list[ModelInfo] = []
    for _ in range(MAX_PAGES):
        response = await client.get(url, headers=headers, params=params)
        response.raise_for_status()
        page = response.json()
        # Every current Claude model accepts images.
        models.extend(
            ModelInfo(id=entry["id"], modality="vision", endpoint_style="anthropic-messages")
            for entry in page["data"]
        )
        if not page.get("has_more") or not page.get("last_id"):
            break
        params = {"limit": 1000, "after_id": page["last_id"]}
    return models
