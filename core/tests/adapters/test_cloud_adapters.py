"""Cloud adapters (PRP 003) against a simulated HTTP transport: no network, real SDK code paths.

Each provider is driven end to end — PydanticAI model → SDK client → HTTP request → streamed
response — so the tests catch a wrong URL, a key in the wrong place, or a stream the SDK cannot
parse, not just a wrong constructor call.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.models import Model, override_allow_model_requests

from allice_core.llm.adapters import anthropic, gemini, openai, openrouter
from allice_core.llm.catalog import ModelInfo

Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


def _sse(frames: list[dict[str, object]], *, named: bool = False, done: bool = False) -> bytes:
    lines: list[str] = []
    for frame in frames:
        if named:
            lines.append(f"event: {frame['type']}")
        lines.append(f"data: {json.dumps(frame)}")
        lines.append("")
    if done:
        lines += ["data: [DONE]", ""]
    return ("\n".join(lines) + "\n").encode()


def _openai_stream(model: str) -> bytes:
    def chunk(delta: dict[str, object], finish: str | None = None) -> dict[str, object]:
        return {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    return _sse(
        [
            chunk({"role": "assistant", "content": "Hola"}),
            chunk({"content": " mundo [mood:happy:0.6]"}),
            chunk({}, "stop"),
        ],
        done=True,
    )


async def _stream_text(model: Model) -> str:
    agent: Agent[None, str] = Agent(model, instructions="test")
    with override_allow_model_requests(True):
        async with agent.run_stream("hi") as result:
            return await result.get_output()


@pytest.fixture(autouse=True)
def _ambient_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ambient vendor keys must never be used instead of the one Allice hands the adapter."""
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "ambient-should-not-be-used")
    monkeypatch.setenv("OPENROUTER_API_KEY", "ambient-should-not-be-used")


# --- OpenRouter -------------------------------------------------------------------------------


async def test_openrouter_streams_with_the_given_key_and_app_title() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=_openai_stream("anthropic/claude-haiku-5-5"))

    routed = openrouter.build(
        ModelInfo(id="anthropic/claude-haiku-5-5"),
        key="or-key",
        base_url=None,
        http_client=_client(handler),
    )

    assert await _stream_text(routed.model) == "Hola mundo [mood:happy:0.6]"
    request = seen[0]
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer or-key"
    assert request.headers["x-title"] == "Allice"
    assert json.loads(request.content)["model"] == "anthropic/claude-haiku-5-5"
    assert routed.provider == "openrouter"


async def test_openrouter_lists_models_with_vision_from_input_modalities() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/v1/models"
        return httpx2.Response(
            200,
            json={
                "data": [
                    {
                        "id": "openai/gpt-6-luna",
                        "architecture": {"input_modalities": ["text", "image"]},
                    },
                    {"id": "deepseek/deepseek-v4", "architecture": {"input_modalities": ["text"]}},
                    {"id": "odd/no-architecture"},
                ]
            },
        )

    async with _client(handler) as client:
        models = await openrouter.list_models(key="k", base_url=None, client=client)

    assert [(m.id, m.modality) for m in models] == [
        ("openai/gpt-6-luna", "vision"),
        ("deepseek/deepseek-v4", "text"),
        ("odd/no-architecture", "text"),
    ]


# --- OpenAI -----------------------------------------------------------------------------------


async def test_openai_streams_through_the_configured_base_url() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=_openai_stream("gpt-6-luna"))

    routed = openai.build(
        ModelInfo(id="gpt-6-luna"),
        key="sk-test",
        base_url="https://proxy.example.test/v1",
        http_client=_client(handler),
    )

    assert await _stream_text(routed.model) == "Hola mundo [mood:happy:0.6]"
    assert str(seen[0].url) == "https://proxy.example.test/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer sk-test"


async def test_openai_listing_keeps_only_chat_models() -> None:
    ids = [
        "gpt-6-luna",
        "gpt-4o-mini",
        "o4-mini",
        "text-embedding-3-large",
        "gpt-4o-realtime-preview",
        "gpt-4o-mini-tts",
        "whisper-1",
        "dall-e-3",
        "gpt-image-1",
        "omni-moderation-latest",
        "babbage-002",
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"data": [{"id": model_id} for model_id in ids]})

    async with _client(handler) as client:
        models = await openai.list_models(key="k", base_url=None, client=client)

    assert [m.id for m in models] == ["gpt-6-luna", "gpt-4o-mini", "o4-mini"]
    assert all(m.modality == "vision" for m in models)


# --- Anthropic --------------------------------------------------------------------------------


async def test_anthropic_streams_messages_with_the_key_header() -> None:
    seen: list[httpx2.Request] = []
    frames: list[dict[str, object]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-5-5",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 3, "output_tokens": 0},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "Hola"},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": " mundo"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 2},
        },
        {"type": "message_stop"},
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, content=_sse(frames, named=True), headers={"content-type": "text/event-stream"}
        )

    routed = anthropic.build(
        ModelInfo(id="claude-haiku-5-5"), key="ak-test", base_url=None, http_client=_client(handler)
    )

    assert await _stream_text(routed.model) == "Hola mundo"
    assert str(seen[0].url) == "https://api.anthropic.com/v1/messages"
    # The SDK owns the auth scheme (anthropic 2.x sends a bearer token); the key must be there.
    auth = seen[0].headers.get("x-api-key") or seen[0].headers.get("authorization") or ""
    assert auth.endswith("ak-test")
    assert routed.endpoint_style == "anthropic-messages"


async def test_anthropic_listing_follows_pagination() -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if "after_id" not in request.url.params:
            return httpx2.Response(
                200,
                json={"data": [{"id": "claude-opus-5-5"}], "has_more": True, "last_id": "p1"},
            )
        return httpx2.Response(200, json={"data": [{"id": "claude-haiku-5-5"}], "has_more": False})

    async with _client(handler) as client:
        models = await anthropic.list_models(key="ak", base_url=None, client=client)

    assert [m.id for m in models] == ["claude-opus-5-5", "claude-haiku-5-5"]
    assert calls[1].url.params["after_id"] == "p1"
    assert all(call.headers["anthropic-version"] == anthropic.API_VERSION for call in calls)
    assert all(call.headers["x-api-key"] == "ak" for call in calls)


# --- Gemini -----------------------------------------------------------------------------------


async def test_gemini_streams_with_the_key_in_a_header_never_the_url() -> None:
    seen: list[httpx2.Request] = []

    def chunk(text: str, finish: str | None = None) -> dict[str, object]:
        candidate: dict[str, object] = {
            "content": {"parts": [{"text": text}], "role": "model"},
            "index": 0,
        }
        if finish:
            candidate["finishReason"] = finish
        return {
            "candidates": [candidate],
            "modelVersion": "gemini-4-argon",
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2},
        }

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        body = _sse([chunk("Hola"), chunk(" mundo", "STOP")])
        return httpx2.Response(200, content=body, headers={"content-type": "text/event-stream"})

    routed = gemini.build(
        ModelInfo(id="gemini-4-argon"), key="g-secret", base_url=None, http_client=_client(handler)
    )

    assert await _stream_text(routed.model) == "Hola mundo"
    request = seen[0]
    assert "g-secret" not in str(request.url)
    assert request.headers["x-goog-api-key"] == "g-secret"
    assert "gemini-4-argon:streamGenerateContent" in request.url.path
    assert routed.provider == "gemini"


async def test_gemini_listing_strips_the_prefix_and_skips_non_chat_models() -> None:
    calls: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if "pageToken" not in request.url.params:
            return httpx2.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-4-argon",
                            "supportedGenerationMethods": ["generateContent", "countTokens"],
                        },
                        {
                            "name": "models/text-embedding-005",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ],
                    "nextPageToken": "next",
                },
            )
        return httpx2.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemma-4-27b",
                        "supportedGenerationMethods": ["generateContent"],
                    }
                ]
            },
        )

    async with _client(handler) as client:
        models = await gemini.list_models(key="g-secret", base_url=None, client=client)

    assert [(m.id, m.modality) for m in models] == [
        ("gemini-4-argon", "vision"),
        ("gemma-4-27b", "text"),
    ]
    assert all("g-secret" not in str(call.url) for call in calls)


@pytest.mark.parametrize(
    ("model_id", "chat"),
    [
        ("gemini-3.8-flash", True),
        ("gemini-3.5-flash-lite", True),
        ("gemini-flash-latest", True),
        ("gemma-4-31b-it", True),
        ("gemini-3.1-flash-image", False),
        ("gemini-3.8-flash-tts", False),
        ("gemini-3.5-transcribe", False),
        ("gemini-3.1-pro-preview-customtools", False),
        ("gemini-2.5-computer-use-preview-10-2025", False),
        ("gemini-robotics-er-2-preview", False),
        ("deep-research-preview-04-2026", False),
        ("antigravity-preview-latest", False),
        ("lyria-3.5", False),
        ("nano-banana-pro-preview", False),
    ],
)
def test_gemini_keeps_only_conversational_models(model_id: str, chat: bool) -> None:
    assert gemini.is_chat_model(model_id) is chat
