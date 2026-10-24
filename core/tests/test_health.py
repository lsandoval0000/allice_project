"""Contract test for the sidecar probe.

``/health`` used to be exactly ``{"ok": true}``; it is now a superset that also reports the
version and the three selected model ids. The assertions below pin the *contract* (keys and
types), not one particular settings document, so a user's own model choices cannot break them.
"""

from __future__ import annotations

from httpx import ASGITransport, AsyncClient

from allice_core import __version__
from allice_core.app import create_app
from allice_core.config import Settings, SettingsProvider


async def _health(settings_provider: SettingsProvider | None = None) -> dict[str, object]:
    app = (
        create_app()
        if settings_provider is None
        else create_app(settings_provider=settings_provider)
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, dict)
    return body


async def test_health_reports_ok_version_and_model_slots() -> None:
    body = await _health()

    assert body["ok"] is True
    assert body["version"] == __version__
    models = body["models"]
    assert isinstance(models, dict)
    assert set(models) == {"chat", "vision", "utility"}
    assert all(isinstance(value, str) and value for value in models.values())


async def test_health_reports_the_configured_model_ids() -> None:
    settings = Settings.model_validate(
        {"models": {"chat": "deepseek-v4.1-flash", "vision": "gpt-6-luna", "utility": "glm-5.3"}}
    )

    body = await _health(lambda: settings)

    assert body["models"] == {
        "chat": "deepseek-v4.1-flash",
        "vision": "gpt-6-luna",
        "utility": "glm-5.3",
    }


async def test_health_falls_back_to_defaults_when_settings_are_empty() -> None:
    body = await _health(Settings)

    assert body["models"] == {
        "chat": "glm-5.3-flash",
        "vision": "gemini-4-argon-contributor",
        "utility": "glm-5.3-flash",
    }
