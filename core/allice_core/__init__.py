"""Allice Python sidecar.

A local-only FastAPI service: the chat IPC surface (``/health``, ``/events``, ``/chat``), the
opencode-go model layer and the streaming chat agent.

Importing this package also silences the pydantic-ai startup banner: the sidecar's stdout is a
protocol channel (the ``ALICE_PORT=<n>`` handshake parsed by the Rust supervisor), so no
third-party banner may land there. ``setdefault`` keeps an explicit user setting.
"""

from __future__ import annotations

import os

__all__ = ["APP_VERSION", "__version__"]

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

__version__ = "0.1.0"
APP_VERSION = __version__
