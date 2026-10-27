"""Real provider round trips — opt-in: ``uv run pytest -q -m live`` with the provider's key set.

Each test skips itself when its ``ALLICE_*`` key is absent, so ``-m live`` can run with whatever
subset of keys is at hand. Prompts are tiny and capped, but they do spend tokens.
"""

from __future__ import annotations

import os

import pytest
from pydantic_ai import Agent
from pydantic_ai.models import override_allow_model_requests

from allice_core.config import Settings
from allice_core.llm.catalog_fetch import CatalogFetchError, fetch_catalog
from allice_core.llm.factory import build_model
from allice_core.llm.providers import PROVIDERS, ProviderId
from allice_core.llm.resolver import ModelResolver

pytestmark = pytest.mark.live

#: Small, cheap models per provider; override with ALLICE_LIVE_MODEL_<PROVIDER>.
LIVE_MODELS: dict[ProviderId, str] = {
    "openrouter": "openai/gpt-4o-mini",
    "openai": "gpt-4o-mini",
    "anthropic": "claude-haiku-4-5",
    "gemini": "gemini-2.5-flash",
}


def _needs_key(provider: ProviderId) -> None:
    env = PROVIDERS[provider].key_env
    if not env or not os.environ.get(env):
        pytest.skip(f"{env} not set")


@pytest.mark.parametrize("provider", list(LIVE_MODELS))
async def test_the_provider_lists_models(provider: ProviderId) -> None:
    _needs_key(provider)

    models = await fetch_catalog(provider, Settings())

    assert models, f"{provider} returned an empty model list"


@pytest.mark.parametrize("provider", list(LIVE_MODELS))
async def test_the_provider_answers_a_turn(provider: ProviderId) -> None:
    _needs_key(provider)
    model_id = os.environ.get(f"ALLICE_LIVE_MODEL_{provider.upper()}", LIVE_MODELS[provider])
    settings = Settings.model_validate(
        {"models": {"chat": model_id, "providers": {"chat": provider}}}
    )
    routed = build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)

    agent: Agent[None, str] = Agent(routed.model, instructions="Answer with one word.")
    with override_allow_model_requests(True):
        result = await agent.run("Say: ready", model_settings={"max_tokens": 16})

    assert result.output.strip()


#: Local servers: the first installed model is used unless ALLICE_LIVE_MODEL_<PROVIDER> is set.
LOCAL_PROVIDERS: list[ProviderId] = ["ollama", "lmstudio"]


async def _installed(provider: ProviderId) -> list[str]:
    try:
        models = await fetch_catalog(provider, Settings())
    except CatalogFetchError as exc:
        pytest.skip(exc.detail)
    if not models:
        pytest.skip(f"{provider} has no models installed")
    return [model.id for model in models]


@pytest.mark.parametrize("provider", LOCAL_PROVIDERS)
async def test_the_local_server_answers_a_turn(provider: ProviderId) -> None:
    installed = await _installed(provider)
    model_id = os.environ.get(f"ALLICE_LIVE_MODEL_{provider.upper()}", installed[0])
    settings = Settings.model_validate(
        {"models": {"chat": model_id, "providers": {"chat": provider}}}
    )
    routed = build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)

    agent: Agent[None, str] = Agent(routed.model, instructions="Answer with one word.")
    with override_allow_model_requests(True):
        result = await agent.run("Say: ready", model_settings={"max_tokens": 16})

    assert result.output.strip()
