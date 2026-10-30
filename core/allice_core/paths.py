"""The one place the per-user data home is computed.

Every durable file the sidecar touches — the settings document shared with the shell
(``settings.json``), the downloaded voice models and asset cache, the memory database, the skill
library and the recorded webcam clips — lives under ``%APPDATA%\\Allice``
(``$XDG_CONFIG_HOME/Allice`` elsewhere). Before this module each of those computed the root
itself; a fourth copy is how two processes end up disagreeing about where a user's data is, so
:func:`app_base`, :func:`data_dir`, :func:`db_path`, :func:`skills_dir`, :func:`proposals_dir` and
:func:`clips_dir` are the only computation in the Python tree.

:data:`DATA_DIR_ENV` relocates the whole home, for **tests and tooling**. It is one rule shared with
the Rust shell, which reads the same variable in ``settings::data_home_in``, so the two processes
resolve ``settings.json`` in the same place: a non-empty value is the home itself (no ``Allice``
appended), anything else is ``<app base>/Allice``. The release spawn sets it for neither process,
which is what keeps an installed run on the default home. Two divergences are recorded rather than
hidden: a **whitespace-only** value is "unset" to Rust but a directory named a space to Python's
``if override:``, and a **relative** value is resolved against each process's current directory —
two directories when the two are started differently — so absolute is the supported form.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Final

__all__ = [
    "CLIPS_DIR_NAME",
    "DATA_DIR_ENV",
    "DB_FILE_NAME",
    "PROPOSALS_DIR_NAME",
    "SKILLS_DIR_NAME",
    "app_base",
    "clips_dir",
    "data_dir",
    "db_path",
    "proposals_dir",
    "skills_dir",
]

#: Test/tooling override for the whole data home. Never set it for the spawned sidecar.
DATA_DIR_ENV: Final = "ALLICE_DATA_DIR"

#: The single memory database (WAL sidecars live beside it).
DB_FILE_NAME: Final = "allice.db"

#: Folder under the data home that holds the skill library (one folder per skill).
SKILLS_DIR_NAME: Final = "skills"

#: Folder under the data home that holds generated-but-unaccepted proposals (SP-7 node 4.1).
PROPOSALS_DIR_NAME: Final = "proposals"

#: Folder under the data home that holds webcam clips (SP-7 node 5.1).
CLIPS_DIR_NAME: Final = "clips"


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


def skills_dir() -> Path:
    """The skill library root (``<data home>/skills``), one folder per skill.

    Computed, never created: a fresh install has no skills yet, and creating the folder here
    would make every read-only caller (the tests, ``skills.loader.scan``) write to
    ``%APPDATA%`` as a side effect. The library's own git initialisation creates it on the first
    accepted skill.
    """
    return data_dir() / SKILLS_DIR_NAME


def proposals_dir() -> Path:
    """Where generated skill proposals wait for review (``<data home>/proposals``).

    Deliberately a **sibling** of :func:`skills_dir`, never a folder inside it: a proposal is a
    candidate, and anything under the library root would be scanned, listed and (once trusted)
    runnable before a person ever looked at it. Each proposal owns one hex-named folder with the
    ``SKILL.md``/script it would become, so accepting one is a move rather than a rewrite.

    Computed, never created — the same rule as the library root: a person who has never had a
    proposal must not find an empty folder in ``%APPDATA%`` because they opened a settings tab.
    """
    return data_dir() / PROPOSALS_DIR_NAME


def clips_dir() -> Path:
    """Where recorded webcam clips are written (``<data home>/clips``).

    Computed, never created: a person who has never recorded a clip must not find an empty folder
    in their data home because the sidecar booted. :class:`allice_core.vision.webcam.WebcamService`
    creates it at the moment it has a clip to save, which is the only writer in the tree.
    """
    return data_dir() / CLIPS_DIR_NAME
