"""Lists a provider's models for the Settings window (``GET /providers/{id}/models``).

The core performs the request because it holds the key; the Settings window stores the result
in ``providers.<id>.catalog`` (the core never writes the settings document). Every failure comes
back as :class:`CatalogFetchError` with a detail that is safe to show: keys are redacted and the
response body is never echoed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final

import httpx2

from allice_core.config import Settings
from allice_core.llm import keys
from allice_core.llm.adapters._local import LocalEndpointError
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.providers import PROVIDERS, ProviderId

__all__ = ["FETCH_TIMEOUT", "MAX_MODELS", "CatalogFetchError", "Lister", "fetch_catalog"]

#: Connect fast (a dead endpoint should say so quickly), read a little longer.
FETCH_TIMEOUT: Final = httpx2.Timeout(10.0, connect=3.0)

#: OpenRouter lists hundreds of models; anything beyond this is a malformed answer.
MAX_MODELS: Final = 2000

#: ``list_models(key=..., base_url=..., client=...)`` as every adapter implements it.
Lister = Callable[..., Awaitable[list[ModelInfo]]]


class CatalogFetchError(Exception):
    """A model listing failed. ``status`` is the HTTP status the core answers with."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _base_url(provider: ProviderId, settings: Settings) -> str | None:
    if provider == "opencode":
        return settings.opencode.base_url
    base_url: str | None = getattr(settings.providers, provider).base_url
    return base_url


def _lister(provider: ProviderId) -> Lister:
    # Imported here: each adapter pulls its SDK lazily and the registry must not import them all.
    from allice_core.llm.adapters import LISTERS

    lister = LISTERS.get(provider)
    if lister is None:
        raise CatalogFetchError(
            404, f"{PROVIDERS[provider].label} has no model listing in this version of Allice."
        )
    return lister


async def fetch_catalog(
    provider: ProviderId,
    settings: Settings,
    *,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> list[ModelInfo]:
    """The provider's models, sorted by id and de-duplicated.

    Raises:
        CatalogFetchError: 400 bad local base URL · 401 no/rejected key · 404 no listing ·
            502 provider or network error (for a local provider: "not running at …").
    """
    lister = _lister(provider)
    spec = PROVIDERS[provider]
    try:
        key = keys.get_key(provider)
    except keys.NoKeyError as exc:
        raise CatalogFetchError(401, str(exc)) from exc

    try:
        async with httpx2.AsyncClient(
            timeout=FETCH_TIMEOUT, transport=transport, follow_redirects=False
        ) as client:
            models = await lister(key=key, base_url=_base_url(provider, settings), client=client)
    except httpx2.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise CatalogFetchError(401, f"{spec.label} rejected the key (HTTP {status}).") from exc
        raise CatalogFetchError(502, f"{spec.label} answered HTTP {status}.") from exc
    except httpx2.ConnectError as exc:
        if spec.kind == "local":
            where = _base_url(provider, settings) or spec.default_base_url
            raise CatalogFetchError(
                502, f"{spec.label} is not running at {where} (start it, or fix the base URL)."
            ) from exc
        reason = keys.redact(str(exc).strip() or type(exc).__name__)
        raise CatalogFetchError(502, f"could not reach {spec.label}: {reason}") from exc
    except httpx2.HTTPError as exc:
        reason = keys.redact(str(exc).strip() or type(exc).__name__)
        raise CatalogFetchError(502, f"could not reach {spec.label}: {reason}") from exc
    except LocalEndpointError as exc:
        raise CatalogFetchError(400, f"{spec.label}: {exc}.") from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise CatalogFetchError(502, f"{spec.label} sent a model list Allice cannot read.") from exc

    unique = {model.id: model for model in models}
    return sorted(unique.values(), key=lambda model: model.id)[:MAX_MODELS]
