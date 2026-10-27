"""``fetch_catalog`` and the ``/providers/{id}/models`` + ``/test`` routes: safe errors, no keys."""

from __future__ import annotations

from collections.abc import Callable

import httpx2
import pytest
from httpx import ASGITransport, AsyncClient

from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.llm import catalog_fetch
from allice_core.llm.catalog_fetch import CatalogFetchError, fetch_catalog

Handler = Callable[[httpx2.Request], httpx2.Response]


@pytest.fixture(autouse=True)
def _openrouter_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ALLICE_OPENROUTER_API_KEY", "or-secret")
    monkeypatch.delenv("ALLICE_OPENAI_API_KEY", raising=False)


def _models(*ids: str) -> Handler:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"data": [{"id": i} for i in ids]})

    return handler


async def _fetch(handler: Handler, provider: str = "openrouter") -> list[str]:
    models = await fetch_catalog(
        provider,  # type: ignore[arg-type]  # literal checked by the route in production
        Settings(),
        transport=httpx2.MockTransport(handler),
    )
    return [m.id for m in models]


async def test_models_come_back_sorted_and_unique() -> None:
    assert await _fetch(_models("z/b", "a/a", "z/b")) == ["a/a", "z/b"]


async def test_the_configured_base_url_is_used() -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200, json={"data": []})

    settings = Settings.model_validate(
        {"providers": {"openrouter": {"baseUrl": "https://or.example.test/api/v1/"}}}
    )
    await fetch_catalog("openrouter", settings, transport=httpx2.MockTransport(handler))

    assert seen == ["https://or.example.test/api/v1/models"]


async def test_no_key_is_a_401_naming_the_variable() -> None:
    with pytest.raises(CatalogFetchError) as raised:
        await _fetch(_models(), provider="openai")

    assert raised.value.status == 401
    assert "ALLICE_OPENAI_API_KEY" in raised.value.detail


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, 401), (403, 401), (429, 502), (500, 502)],
)
async def test_http_errors_map_to_safe_statuses(status: int, expected: int) -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, text="upstream says: or-secret is invalid")

    with pytest.raises(CatalogFetchError) as raised:
        await _fetch(handler)

    assert raised.value.status == expected
    assert "or-secret" not in raised.value.detail, "the body (or the key) must never be echoed"


async def test_a_network_failure_is_a_502_with_the_key_redacted() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused while sending Bearer or-secret", request=request)

    with pytest.raises(CatalogFetchError) as raised:
        await _fetch(handler)

    assert raised.value.status == 502
    assert "or-secret" not in raised.value.detail
    assert "OpenRouter" in raised.value.detail


async def test_an_unreadable_payload_is_a_502() -> None:
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"unexpected": True})

    with pytest.raises(CatalogFetchError) as raised:
        await _fetch(handler)

    assert raised.value.status == 502


async def test_a_provider_without_a_listing_is_a_404(monkeypatch: pytest.MonkeyPatch) -> None:
    from allice_core.llm import adapters

    monkeypatch.delitem(adapters.LISTERS, "ollama")
    with pytest.raises(CatalogFetchError) as raised:
        await _fetch(_models(), provider="ollama")

    assert raised.value.status == 404


def _api(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> AsyncClient:
    real = catalog_fetch.fetch_catalog

    async def through_mock(provider, settings, *, transport=None):  # type: ignore[no-untyped-def]
        return await real(provider, settings, transport=httpx2.MockTransport(handler))

    monkeypatch.setattr("allice_core.app.fetch_catalog", through_mock)
    app = create_app(settings_provider=Settings, enable_voice=False)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_the_models_route_returns_the_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _api(monkeypatch, _models("a/one", "b/two")) as client:
        response = await client.get("/providers/openrouter/models")

    assert response.status_code == 200
    body = response.json()
    assert [m["id"] for m in body["models"]] == ["a/one", "b/two"]
    assert body["fetchedAt"].endswith("+00:00")
    assert "or-secret" not in response.text


async def test_the_models_route_reports_failures_with_their_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def rejected(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401)

    async with _api(monkeypatch, rejected) as client:
        response = await client.get("/providers/openrouter/models")
        unknown = await client.get("/providers/mistral/models")

    assert response.status_code == 401
    assert "rejected the key" in response.json()["detail"]
    assert unknown.status_code == 404


async def test_the_test_route_is_a_diagnostic_never_a_5xx(monkeypatch: pytest.MonkeyPatch) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("down", request=request)

    async with _api(monkeypatch, _models("a/one")) as client:
        ok = await client.post("/providers/openrouter/test")
    async with _api(monkeypatch, down) as client:
        failed = await client.post("/providers/openrouter/test")

    assert ok.json() == {"ok": True, "detail": "OpenRouter answered with 1 models."}
    assert failed.status_code == 200
    assert failed.json()["ok"] is False
