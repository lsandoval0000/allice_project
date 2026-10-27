"""The one place the per-user data home is computed.

Every durable file the sidecar touches — the settings document shared with the shell
(``settings.json``), the downloaded voice models and asset cache, and the memory database —
lives under ``%APPDATA%\\Allice`` (``$XDG_CONFIG_HOME/Allice`` elsewhere). Before this module
each of those computed the root itself; a fourth copy is how two processes end up disagreeing
about where a user's data is, so :func:`app_base`, :func:`data_dir` and :func:`db_path` are the
only computation in the Python tree.

:data:`DATA_DIR_ENV` relocates the whole home. It exists for **tests and tooling** only: the Rust
shell still computes ``%APPDATA%\\Allice`` itself, so setting it for the spawned sidecar would
make the two processes read different settings documents.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

__all__ = [
    "DATA_DIR_ENV",
    "DB_FILE_NAME",
    "app_base",
    "data_dir",
    "db_path",
]

#: Test/tooling override for the whole data home. Never set it for the spawned sidecar.
DATA_DIR_ENV: Final = "ALLICE_DATA_DIR"

#: The single memory database (WAL sidecars live beside it).
DB_FILE_NAME: Final = "allice.db"


def app_base() -> Path:
    """Per-user configuration root: ``%APPDATA%`` on Windows, XDG elsewhere.

    A missing ``APPDATA`` (a stripped-down service context) falls back to the documented
    ``~/AppData/Roaming`` location rather than to the current working directory.
    """
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base


def data_dir() -> Path:
    """The application's data home (``<app_base>/Allice`` unless :data:`DATA_DIR_ENV` is set)."""
    override = os.environ.get(DATA_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return app_base() / "Allice"


def db_path() -> Path:
    """Location of the memory database."""
    return data_dir() / DB_FILE_NAME
