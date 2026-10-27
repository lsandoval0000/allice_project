"""Per-user directory shared with the Tauri shell.

The shell resolves its data home with Tauri's ``data_dir()`` (``src-tauri/src/settings.rs``), so
this module has to land on the same root on every platform or the two sides read different
``settings.json`` files: ``%APPDATA%`` on Windows, ``~/Library/Application Support`` on macOS,
``$XDG_CONFIG_HOME`` (or ``~/.config``) elsewhere.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

__all__ = ["CONFIG_DIR_ENV", "app_base"]

#: Overrides the per-user root for tests and tooling; the app itself never sets it.
CONFIG_DIR_ENV: Final = "ALLICE_CONFIG_DIR"


def app_base() -> Path:
    """Per-user root that holds the ``Allice`` directory (settings, model cache)."""
    override = os.environ.get(CONFIG_DIR_ENV)
    if override:
        return Path(override)
    # Read into a plain ``str`` so mypy checks every branch on every host instead of pruning the
    # ones that do not match the platform it runs on.
    platform: str = sys.platform
    if platform == "win32":
        appdata = os.environ.get("APPDATA")
        return Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
