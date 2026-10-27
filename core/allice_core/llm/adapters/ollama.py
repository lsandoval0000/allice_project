"""Ollama: models served from the user's own machine (or LAN), no key.

Ollama has two APIs on one port: the native one (``/api/tags``, ``/api/show``) that knows which
models are installed and what they can do, and an OpenAI-compatible one under ``/v1`` that
turns use. Settings store the native root; ``/v1`` is derived (a pasted ``…/v1`` is tolerated).
"""

from __future__ import annotations

import asyncio
from typing import Final

import httpx2

from allice_core.llm.adapters._local import TURN_TIMEOUT, checked_root
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS

DEFAULT_BASE_URL: Final = PROVIDERS["ollama"].default_base_url

#: The OpenAI client insists on a key; Ollama ignores it.
PLACEHOLDER_KEY: Final = "ollama"

#: ``/api/show`` is one request per model; keep a big local library from flooding the server.
SHOW_CONCURRENCY: Final = 4


def native_root(base_url: str | None) -> str:
    return checked_root(base_url or DEFAULT_BASE_URL, strip_suffix="/v1")


def build(
    info: ModelInfo,
    *,
    key: str,
    base_url: str | None,
    http_client: httpx2.AsyncClient | None = None,
) -> RoutedModel:
    from openai import AsyncOpenAI
    from pydantic_ai.models.ollama import OllamaModel
    from pydantic_ai.providers.ollama import OllamaProvider

    from allice_core.llm.adapters import USER_AGENT

    url = f"{native_root(base_url)}/v1"
    client = AsyncOpenAI(
        base_url=url,
        api_key=key or PLACEHOLDER_KEY,
        timeout=TURN_TIMEOUT,
        default_headers={"User-Agent": USER_AGENT},
        http_client=http_client,
    )
    model = OllamaModel(info.id, provider=OllamaProvider(openai_client=client))
    return RoutedModel(
        info=info,
        model=model,
        endpoint_style="openai-completions",
        base_url=url,
        client=client,
        provider="ollama",
    )


async def _describe(
    client: httpx2.AsyncClient, root: str, name: str, gate: asyncio.Semaphore
) -> ModelInfo | None:
    """One installed model, or ``None`` for an embedding-only model. Never raises."""
    async with gate:
        try:
            response = await client.post(f"{root}/api/show", json={"model": name})
            response.raise_for_status()
            capabilities = response.json().get("capabilities") or []
        except (httpx2.HTTPError, ValueError):
            capabilities = []  # unknown: offer it as a text model
    if "embedding" in capabilities and "completion" not in capabilities:
        return None
    return ModelInfo(id=name, modality="vision" if "vision" in capabilities else "text")


async def list_models(
    *, key: str, base_url: str | None, client: httpx2.AsyncClient
) -> list[ModelInfo]:
    root = native_root(base_url)
    response = await client.get(f"{root}/api/tags")
    response.raise_for_status()
    names = [entry["name"] for entry in response.json()["models"]]
    gate = asyncio.Semaphore(SHOW_CONCURRENCY)
    described = await asyncio.gather(*(_describe(client, root, name, gate) for name in names))
    return [model for model in described if model is not None]
