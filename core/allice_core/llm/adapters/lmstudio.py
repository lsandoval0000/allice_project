"""LM Studio's local server: OpenAI-compatible under ``/v1``, no key.

Its REST API (``/api/v0/models``) says which models are LLMs, VLMs or embeddings; the plain
``/v1/models`` does not, so it is only the fallback for builds without the REST API.
"""

from __future__ import annotations

from typing import Final

import httpx2

from allice_core.llm.adapters._local import TURN_TIMEOUT, checked_root
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS

DEFAULT_BASE_URL: Final = PROVIDERS["lmstudio"].default_base_url
PLACEHOLDER_KEY: Final = "lm-studio"


def server_root(base_url: str | None) -> str:
    """The server root without ``/v1`` (users usually paste the ``…/v1`` URL LM Studio shows)."""
    return checked_root(base_url or DEFAULT_BASE_URL, strip_suffix="/v1")


def build(
    info: ModelInfo,
    *,
    key: str,
    base_url: str | None,
    http_client: httpx2.AsyncClient | None = None,
) -> RoutedModel:
    from openai import AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.openai import OpenAIProvider

    from allice_core.llm.adapters import USER_AGENT

    url = f"{server_root(base_url)}/v1"
    client = AsyncOpenAI(
        base_url=url,
        api_key=key or PLACEHOLDER_KEY,
        timeout=TURN_TIMEOUT,
        default_headers={"User-Agent": USER_AGENT},
        http_client=http_client,
    )
    model = OpenAIChatModel(info.id, provider=OpenAIProvider(openai_client=client))
    return RoutedModel(
        info=info,
        model=model,
        endpoint_style="openai-completions",
        base_url=url,
        client=client,
        provider="lmstudio",
    )


async def list_models(
    *, key: str, base_url: str | None, client: httpx2.AsyncClient
) -> list[ModelInfo]:
    root = server_root(base_url)
    response = await client.get(f"{root}/api/v0/models")
    if response.status_code == 404:
        fallback = await client.get(f"{root}/v1/models")
        fallback.raise_for_status()
        return [
            ModelInfo(id=entry["id"])
            for entry in fallback.json()["data"]
            if "embed" not in entry["id"]
        ]
    response.raise_for_status()
    return [
        ModelInfo(id=entry["id"], modality="vision" if entry.get("type") == "vlm" else "text")
        for entry in response.json()["data"]
        if entry.get("type") != "embeddings"
    ]
