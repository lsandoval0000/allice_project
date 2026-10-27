"""The opencode-go provider factory: constants, headers, auth and endpoint-style routing."""

from __future__ import annotations

import logging
import re

import pytest
from anthropic import AsyncAnthropic
from openai import AsyncOpenAI
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel

from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import (
    ANTHROPIC_BASE_URL,
    DEFAULT_BASE_URL,
    KEY_ENV_VAR,
    SESSION_HEADER,
    USER_AGENT,
    NoKeyError,
    build_model,
    has_subscription_key,
    session_id,
    subscription_key,
)


def test_documented_constants() -> None:
    assert DEFAULT_BASE_URL == "https://opencode.ai/inference/go/openai/v1"
    assert ANTHROPIC_BASE_URL == "https://opencode.ai/inference/go/anthropic/v1"
    assert KEY_ENV_VAR == "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY"
    assert USER_AGENT == "allice/1.0"


def test_the_default_base_url_only_points_at_opencode() -> None:
    assert DEFAULT_BASE_URL.startswith("https://opencode.ai/inference/go/")
    assert ANTHROPIC_BASE_URL.startswith("https://opencode.ai/inference/go/")


def test_session_id_is_stable_and_a_uuid() -> None:
    first = session_id()

    assert first == session_id()
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", first
    )


def test_openai_style_model_carries_the_required_headers() -> None:
    routed = build_model(
        ModelInfo(id="glm-5.3", modality="text", endpoint_style="openai-completions"),
        api_key="test-key",
    )

    assert isinstance(routed.model, OpenAIChatModel)
    assert isinstance(routed.client, AsyncOpenAI)
    assert routed.info.id == "glm-5.3"
    assert routed.endpoint_style == "openai-completions"
    assert routed.base_url == DEFAULT_BASE_URL
    assert routed.used_fallback is False
    assert routed.client.default_headers[SESSION_HEADER] == session_id()
    assert routed.client.default_headers["User-Agent"] == USER_AGENT
    assert str(routed.client.base_url).rstrip("/") == DEFAULT_BASE_URL


def test_an_explicit_session_is_reused() -> None:
    routed = build_model(
        ModelInfo(id="glm-5.3", endpoint_style="openai-completions"),
        api_key="test-key",
        session="session-123",
    )

    assert routed.client.default_headers[SESSION_HEADER] == "session-123"


def test_the_base_url_override_is_honoured() -> None:
    routed = build_model(
        ModelInfo(id="glm-5.3", endpoint_style="openai-completions"),
        api_key="test-key",
        base_url="https://gateway.example.test/openai/v1",
    )

    assert routed.base_url == "https://gateway.example.test/openai/v1"
    assert str(routed.client.base_url).rstrip("/") == "https://gateway.example.test/openai/v1"


def test_anthropic_style_model_uses_the_anthropic_route_and_same_headers() -> None:
    routed = build_model(
        ModelInfo(id="claude-haiku-5-5", modality="vision", endpoint_style="anthropic-messages"),
        api_key="test-key",
    )

    assert isinstance(routed.model, AnthropicModel)
    assert isinstance(routed.client, AsyncAnthropic)
    assert routed.info.id == "claude-haiku-5-5"
    assert routed.base_url == ANTHROPIC_BASE_URL
    assert routed.used_fallback is False
    assert routed.client.default_headers[SESSION_HEADER] == session_id()
    assert routed.client.default_headers["User-Agent"] == USER_AGENT
    assert routed.client.auth_headers["Authorization"] == "Bearer test-key"


@pytest.mark.parametrize(
    ("style", "expected_model", "expected_base"),
    [
        ("openai-completions", OpenAIChatModel, DEFAULT_BASE_URL),
        ("anthropic-messages", AnthropicModel, ANTHROPIC_BASE_URL),
    ],
)
def test_supported_styles_route_to_their_wire_protocol(
    style: str, expected_model: type[object], expected_base: str
) -> None:
    info = ModelInfo.model_validate({"id": "some-model", "endpointStyle": style})

    routed = build_model(info, api_key="test-key")

    assert isinstance(routed.model, expected_model)
    assert routed.endpoint_style == style
    assert routed.base_url == expected_base
    assert routed.info.id == "some-model"


def test_google_style_falls_back_to_the_default_chat_model(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="allice_core.llm.opencode"):
        routed = build_model(
            ModelInfo(id="gemini-4-argon-contributor", modality="vision", endpoint_style="google"),
            api_key="test-key",
        )

    assert isinstance(routed.model, OpenAIChatModel)
    assert routed.endpoint_style == "openai-completions"
    assert routed.info.id == "mimo-v2.6-flash"
    assert routed.used_fallback is True
    assert routed.base_url == DEFAULT_BASE_URL
    assert any("not implemented" in record.message for record in caplog.records)


def test_an_unsupported_style_never_leaks_the_requested_id() -> None:
    # A future catalog value the enum doesn't know yet: coercion keeps the shape valid and the
    # dispatcher falls back instead of raising.
    info = ModelInfo.model_validate({"id": "mystery", "endpointStyle": "carrier-pigeon"})

    routed = build_model(info, api_key="test-key")

    assert routed.endpoint_style == "openai-completions"
    assert routed.used_fallback is False


def test_a_missing_key_raises_before_any_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)

    with pytest.raises(NoKeyError, match=KEY_ENV_VAR):
        build_model(ModelInfo(id="glm-5.3", endpoint_style="openai-completions"))


@pytest.mark.parametrize("value", ["", "   "])
def test_a_blank_key_is_treated_as_missing(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, value)

    assert has_subscription_key() is False
    with pytest.raises(NoKeyError):
        subscription_key()


def test_the_anthropic_route_also_requires_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)

    with pytest.raises(NoKeyError):
        build_model(ModelInfo(id="claude-haiku-5-5", endpoint_style="anthropic-messages"))


def test_the_key_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_ENV_VAR, "  secret-value  ")

    assert has_subscription_key() is True
    assert subscription_key() == "secret-value"
    routed = build_model(ModelInfo(id="glm-5.3", endpoint_style="openai-completions"))
    assert routed.client.api_key == "secret-value"
