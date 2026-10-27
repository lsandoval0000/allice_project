"""Local adapters (PRP 004): Ollama and LM Studio over a simulated server, no network."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models import Model, override_allow_model_requests

from allice_core.config import Settings
from allice_core.llm.adapters import lmstudio, ollama
from allice_core.llm.adapters._local import TURN_TIMEOUT, LocalEndpointError
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.catalog_fetch import CatalogFetchError, fetch_catalog
from allice_core.llm.factory import build_model
from allice_core.llm.resolver import ModelResolver

Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def _chat_stream() -> bytes:
    def chunk(delta: dict[str, object], finish: str | None = None) -> str:
        frame = {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "local",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(frame)}\n\n"

    body = chunk({"role": "assistant", "content": "Hola"}) + chunk({}, "stop") + "data: [DONE]\n\n"
    return body.encode()


async def _stream_text(model: Model) -> str:
    agent: Agent[None, str] = Agent(model, instructions="test")
    with override_allow_model_requests(True):
        async with agent.run_stream("hi") as result:
            return await result.get_output()


# --- Ollama -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        (None, "http://127.0.0.1:11434/v1/chat/completions"),
        ("http://192.168.1.20:11434/", "http://192.168.1.20:11434/v1/chat/completions"),
        # A pasted OpenAI-style URL is tolerated, not doubled into /v1/v1.
        ("http://192.168.1.20:11434/v1", "http://192.168.1.20:11434/v1/chat/completions"),
    ],
)
async def test_ollama_streams_through_its_openai_route(base_url: str | None, expected: str) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=_chat_stream())

    routed = ollama.build(
        ModelInfo(id="qwen3:4b"), key="", base_url=base_url, http_client=_client(handler)
    )

    assert await _stream_text(routed.model) == "Hola"
    assert str(seen[0].url) == expected
    assert routed.provider == "ollama"


def test_ollama_turns_wait_for_a_cold_model_but_connect_fast() -> None:
    routed = ollama.build(ModelInfo(id="qwen3:4b"), key="", base_url=None)

    assert routed.client.timeout == TURN_TIMEOUT
    assert TURN_TIMEOUT.connect is not None and TURN_TIMEOUT.connect <= 2.0
    assert TURN_TIMEOUT.read is not None and TURN_TIMEOUT.read >= 120.0


def test_a_non_http_base_url_is_refused() -> None:
    with pytest.raises(LocalEndpointError):
        ollama.build(ModelInfo(id="qwen3:4b"), key="", base_url="file:///etc/passwd")


async def test_ollama_lists_installed_models_with_capabilities() -> None:
    capabilities = {
        "llava:13b": ["completion", "vision"],
        "qwen3:4b": ["completion", "tools"],
        "nomic-embed-text:latest": ["embedding"],
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/tags":
            names = [*capabilities, "broken:1b"]
            return httpx2.Response(200, json={"models": [{"name": n} for n in names]})
        name = json.loads(request.content)["model"]
        if name == "broken:1b":
            return httpx2.Response(500)
        return httpx2.Response(200, json={"capabilities": capabilities[name]})

    async with _client(handler) as client:
        models = await ollama.list_models(key="", base_url=None, client=client)

    assert [(m.id, m.modality) for m in models] == [
        ("llava:13b", "vision"),
        ("qwen3:4b", "text"),
        ("broken:1b", "text"),  # /api/show failed: still offered, as text
    ]


async def test_a_stopped_ollama_says_where_it_was_expected() -> None:
    def refused(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    with pytest.raises(CatalogFetchError) as raised:
        await fetch_catalog("ollama", Settings(), transport=httpx2.MockTransport(refused))

    assert raised.value.status == 502
    assert raised.value.detail == (
        "Ollama is not running at http://127.0.0.1:11434 (start it, or fix the base URL)."
    )


async def test_a_bad_local_base_url_is_a_400() -> None:
    settings = Settings.model_validate({"providers": {"ollama": {"baseUrl": "localhost:11434"}}})

    def unreachable(_: httpx2.Request) -> httpx2.Response:
        raise AssertionError("a bad base URL must be refused before any request")

    with pytest.raises(CatalogFetchError) as raised:
        await fetch_catalog("ollama", settings, transport=httpx2.MockTransport(unreachable))

    assert raised.value.status == 400


def test_local_providers_build_without_any_key(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings.model_validate(
        {"models": {"chat": "qwen3:4b", "providers": {"chat": "ollama"}}}
    )

    routed = build_model(ModelResolver(lambda: settings).resolve_slot("chat"), settings)

    assert routed.client.api_key == ollama.PLACEHOLDER_KEY


# --- LM Studio --------------------------------------------------------------------------------


async def test_lmstudio_streams_through_v1() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=_chat_stream())

    routed = lmstudio.build(
        ModelInfo(id="qwen2.5-7b-instruct"), key="", base_url=None, http_client=_client(handler)
    )

    assert await _stream_text(routed.model) == "Hola"
    assert str(seen[0].url) == "http://127.0.0.1:1234/v1/chat/completions"
    assert routed.client.timeout == TURN_TIMEOUT


async def test_lmstudio_lists_llms_and_vlms_but_not_embeddings() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v0/models"
        return httpx2.Response(
            200,
            json={
                "data": [
                    {"id": "qwen2.5-7b-instruct", "type": "llm"},
                    {"id": "qwen2-vl-7b", "type": "vlm"},
                    {"id": "text-embedding-nomic", "type": "embeddings"},
                ]
            },
        )

    async with _client(handler) as client:
        models = await lmstudio.list_models(key="", base_url=None, client=client)

    assert [(m.id, m.modality) for m in models] == [
        ("qwen2.5-7b-instruct", "text"),
        ("qwen2-vl-7b", "vision"),
    ]


async def test_lmstudio_without_the_rest_api_falls_back_to_v1_models() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/v0/models":
            return httpx2.Response(404)
        return httpx2.Response(
            200, json={"data": [{"id": "llama-3.2-3b"}, {"id": "text-embedding-nomic"}]}
        )

    async with _client(handler) as client:
        models = await lmstudio.list_models(key="", base_url="http://pc.lan:1234/v1", client=client)

    assert [m.id for m in models] == ["llama-3.2-3b"]
