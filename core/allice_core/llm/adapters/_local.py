"""Shared plumbing for the local providers (Ollama, LM Studio)."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

import httpx2

__all__ = ["TURN_TIMEOUT", "LocalEndpointError", "checked_root"]

#: A server that is not running should say so within seconds, but loading a cold model into
#: memory can take minutes — so connect fast, read slow, and only for turns.
TURN_TIMEOUT: Final = httpx2.Timeout(300.0, connect=2.0)


class LocalEndpointError(ValueError):
    """The configured base URL is not an ``http(s)://host[:port]`` address."""


def checked_root(base_url: str, *, strip_suffix: str) -> str:
    """``base_url`` without a trailing ``/`` or ``strip_suffix``, after a scheme/host check."""
    parts = urlsplit(base_url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise LocalEndpointError(f"{base_url!r} is not an http(s) address")
    root = base_url.strip().rstrip("/")
    return root.removesuffix(strip_suffix).rstrip("/")
