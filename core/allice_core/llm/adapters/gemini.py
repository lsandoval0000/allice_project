"""Google Gemini (Gemini API, not Vertex). The key always travels in a header, never in a URL."""

from __future__ import annotations

from typing import Final

import httpx2

from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.llm.providers import PROVIDERS

DEFAULT_BASE_URL: Final = PROVIDERS["gemini"].default_base_url
MAX_PAGES: Final = 20


def build(
    info: ModelInfo,
    *,
    key: str,
    base_url: str | None,
    http_client: httpx2.AsyncClient | None = None,
) -> RoutedModel:
    from pydantic_ai.models.google import GoogleModel
    from pydantic_ai.providers.google import GoogleProvider

    url = base_url or DEFAULT_BASE_URL
    provider = GoogleProvider(api_key=key, base_url=base_url, http_client=http_client)
    model = GoogleModel(info.id, provider=provider)
    return RoutedModel(
        info=info,
        model=model,
        endpoint_style="google",
        base_url=url,
        client=provider.client,
        provider="gemini",
    )


# Google flags image, speech, music and agent models with ``generateContent`` too, so the method
# alone does not mean "can hold a conversation". These name fragments mark the ones that cannot.
NON_CHAT_MARKERS: Final = (
    "-image",
    "-tts",
    "-transcribe",
    "customtools",
    "computer-use",
    "robotics",
    "deep-research",
    "antigravity",
    "lyria",
    "nano-banana",
    "imagen",
    "veo",
    "embedding",
    "aqa",
)


def is_chat_model(model_id: str) -> bool:
    """True when ``model_id`` (without ``models/``) is a conversational text model."""
    return not any(marker in model_id for marker in NON_CHAT_MARKERS)


async def list_models(
    *, key: str, base_url: str | None, client: httpx2.AsyncClient
) -> list[ModelInfo]:
    url = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/v1beta/models"
    headers = {"x-goog-api-key": key}
    params: dict[str, str | int] = {"pageSize": 1000}
    models: list[ModelInfo] = []
    for _ in range(MAX_PAGES):
        response = await client.get(url, headers=headers, params=params)
        response.raise_for_status()
        page = response.json()
        for entry in page.get("models", []):
            if "generateContent" not in entry.get("supportedGenerationMethods", []):
                continue
            model_id = entry["name"].removeprefix("models/")
            if not is_chat_model(model_id):
                continue
            models.append(
                ModelInfo(
                    id=model_id,
                    modality="vision" if model_id.startswith("gemini") else "text",
                    endpoint_style="google",
                )
            )
        token = page.get("nextPageToken")
        if not token:
            break
        params = {"pageSize": 1000, "pageToken": token}
    return models
