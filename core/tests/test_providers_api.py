"""``/providers`` routes: status without secrets, write-only keys, status re-published."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest
from httpx import ASGITransport, AsyncClient

from allice_core.app import _status_snapshot, create_app
from allice_core.config import Settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import BACKEND_STATUS
from allice_core.llm import keys
from allice_core.llm.providers import PROVIDERS


class MemoryKeychain:
    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


@pytest.fixture
def keychain(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeychain]:
    for spec in PROVIDERS.values():
        if spec.key_env:
            monkeypatch.delenv(spec.key_env, raising=False)
    memory = MemoryKeychain()
    monkeypatch.setattr(keys, "_backend", lambda: memory)
    yield memory


def _client(settings: Settings, bus: EventBus | None = None) -> AsyncClient:
    app = create_app(settings_provider=lambda: settings, bus=bus, enable_voice=False)
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_the_listing_reports_every_provider_and_no_secret(
    keychain: MemoryKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY", "oc-secret-value")
    settings = Settings.model_validate({"providers": {"ollama": {"enabled": True}}})

    async with _client(settings) as client:
        response = await client.get("/providers")

    assert response.status_code == 200
    assert "oc-secret-value" not in response.text
    rows = {row["id"]: row for row in response.json()["providers"]}
    assert list(rows) == list(PROVIDERS)
    assert rows["opencode"]["configured"] is True
    assert rows["opencode"]["keySource"] == "env"
    assert rows["openai"]["configured"] is False
    assert rows["ollama"] == {
        "id": "ollama",
        "label": "Ollama",
        "kind": "local",
        "enabled": True,
        "needsKey": False,
        "configured": True,
        "keySource": None,
        "baseUrl": "http://127.0.0.1:11434",
    }


async def test_a_key_is_stored_never_echoed_and_can_be_forgotten(
    keychain: MemoryKeychain,
) -> None:
    async with _client(Settings()) as client:
        stored = await client.put("/providers/openrouter/key", json={"key": " or-secret "})
        assert stored.status_code == 200
        assert "or-secret" not in stored.text
        assert stored.json()["keySource"] == "keychain"
        assert keychain.store == {("Allice", "openrouter"): "or-secret"}

        forgotten = await client.delete("/providers/openrouter/key")
        assert forgotten.json()["configured"] is False
        assert keychain.store == {}


async def test_bad_key_requests_are_rejected_without_quoting_them(
    keychain: MemoryKeychain,
) -> None:
    async with _client(Settings()) as client:
        blank = await client.put("/providers/openai/key", json={"key": "   "})
        keyless = await client.put("/providers/ollama/key", json={"key": "local-secret"})
        unknown = await client.put("/providers/mistral/key", json={"key": "m-secret"})

    assert blank.status_code == 422
    assert keyless.status_code == 422
    assert "local-secret" not in keyless.text
    assert unknown.status_code == 404
    assert "m-secret" not in unknown.text
    assert keychain.store == {}


async def test_no_keychain_is_a_503_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keys, "_backend", lambda: None)

    async with _client(Settings()) as client:
        response = await client.put("/providers/gemini/key", json={"key": "g-secret"})

    assert response.status_code == 503
    assert "g-secret" not in response.text


async def test_storing_the_chat_providers_key_republishes_a_ready_status(
    keychain: MemoryKeychain,
) -> None:
    bus = EventBus()
    settings = Settings.model_validate(
        {"models": {"chat": "anthropic/claude-haiku-5-5", "providers": {"chat": "openrouter"}}}
    )
    assert _status_snapshot(settings)[0] == "error"

    with bus.subscribe() as queue:
        async with _client(settings, bus) as client:
            await client.put("/providers/openrouter/key", json={"key": "or-secret"})
        event = queue.get_nowait()

    assert event.name == BACKEND_STATUS
    assert event.payload["state"] == "ready"


def test_the_status_names_the_chat_providers_variable(keychain: MemoryKeychain) -> None:
    settings = Settings.model_validate({"models": {"providers": {"chat": "anthropic"}}})

    state, detail = _status_snapshot(settings)

    assert state == "error"
    assert "ALLICE_ANTHROPIC_API_KEY" in detail
    assert "Anthropic" in detail


def test_a_local_chat_provider_is_ready_without_any_key(keychain: MemoryKeychain) -> None:
    settings = Settings.model_validate({"models": {"providers": {"chat": "lmstudio"}}})

    assert _status_snapshot(settings)[0] == "ready"


async def test_switching_the_chat_provider_republishes_the_status_without_a_restart(
    keychain: MemoryKeychain,
) -> None:
    """The Settings window writes the document directly; the watcher must notice."""
    keychain.set_password(keys.KEYRING_SERVICE, "gemini", "gm-secret-value")
    current = [Settings()]
    bus = EventBus()
    app = create_app(
        settings_provider=lambda: current[0],
        bus=bus,
        enable_voice=False,
        status_poll_seconds=0.01,
    )

    with bus.subscribe() as queue:
        async with app.router.lifespan_context(app):
            first = await asyncio.wait_for(queue.get(), timeout=1)
            assert first.payload["state"] == "error"
            assert "ALLICE_OPEN_CODE_SUBSCRIPTION_KEY" in str(first.payload["detail"])

            current[0] = Settings.model_validate(
                {"models": {"chat": "gemini-3.8-flash", "providers": {"chat": "gemini"}}}
            )
            second = await asyncio.wait_for(queue.get(), timeout=1)
            assert second.name == BACKEND_STATUS
            assert second.payload["state"] == "ready"
            assert "gm-secret-value" not in str(second.payload)

            # Unchanged settings publish nothing more.
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(queue.get(), timeout=0.1)
