"""OpenAI directly. ``/v1/models`` lists every model the key can see, chat or not."""

from __future__ import annotations

from typing import Final

import httpx2

from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS

DEFAULT_BASE_URL: Final = PROVIDERS["openai"].default_base_url

#: Families that answer chat completions.
CHAT_PREFIXES: Final = ("gpt-", "chatgpt-", "o1", "o3", "o4", "o5")
#: Variants of those families that do not (audio, images, embeddings, realtime, search).
NON_CHAT_MARKERS: Final = (
    "audio",
    "dall-e",
    "embedding",
    "image",
    "moderation",
    "realtime",
    "search",
    "transcribe",
    "tts",
    "whisper",
)
#: Families documented as accepting images. Advisory, like every modality hint in Allice.
VISION_PREFIXES: Final = (
    "gpt-4o",
    "gpt-4.1",
    "gpt-5",
    "gpt-6",
    "chatgpt-4o",
    "o1",
    "o3",
    "o4",
    "o5",
)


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

    url = base_url or DEFAULT_BASE_URL
    client = AsyncOpenAI(
        base_url=url,
        api_key=key,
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
        provider="openai",
    )


def is_chat_model(model_id: str) -> bool:
    return model_id.startswith(CHAT_PREFIXES) and not any(
        marker in model_id for marker in NON_CHAT_MARKERS
    )


async def list_models(
    *, key: str, base_url: str | None, client: httpx2.AsyncClient
) -> list[ModelInfo]:
    response = await client.get(
        f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/models",
        headers={"Authorization": f"Bearer {key}"},
    )
    response.raise_for_status()
    return [
        ModelInfo(
            id=entry["id"],
            modality="vision" if entry["id"].startswith(VISION_PREFIXES) else "text",
        )
        for entry in response.json()["data"]
        if is_chat_model(entry["id"])
    ]
