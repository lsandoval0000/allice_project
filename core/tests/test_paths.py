"""Node 1: one data home — ``settings.json``, the models cache and ``allice.db`` share a root.

The Rust shell computes ``%APPDATA%\\Allice`` itself, so the Python side may compute it exactly
once: a second copy is how the sidecar and the shell end up reading different documents. These
tests pin the resolved paths, the ``ALLICE_DATA_DIR`` override (test/tooling only) and the fact
that ``paths.py`` is the only such computation left in the tree.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from allice_core import config, paths
from allice_core.voice import assets

#: A standalone ``"Allice"`` literal — the shape a fourth path computation would take.
_ALLICE_LITERAL = re.compile(r"""["']Allice["']""")


def _clear_home_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ambient override may leak into a path assertion."""
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    monkeypatch.delenv(assets.MODELS_DIR_ENV, raising=False)
    monkeypatch.delenv(assets.ASSETS_DIR_ENV, raising=False)


def test_the_default_home_is_the_per_user_appdata_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_home_env(monkeypatch)
    if sys.platform == "win32":
        base = tmp_path / "Roaming"
        monkeypatch.setenv("APPDATA", str(base))
    else:
        base = tmp_path / "config"
        monkeypatch.setenv("XDG_CONFIG_HOME", str(base))

    assert paths.app_base() == base
    assert paths.data_dir() == base / "Allice"


def test_settings_models_and_the_database_share_one_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_home_env(monkeypatch)
    home = tmp_path / "Roaming" / "Allice"
    if sys.platform == "win32":
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "Roaming"))

    assert config.settings_path().parent == paths.data_dir() == home
    assert assets.models_root() == home / "models"
    assert assets._cache_assets_dir() == home / "assets"
    assert paths.db_path() == home / "allice.db"
    # The invariant the shell's own computation depends on: one root, three consumers.
    assert {
        config.settings_path().parent,
        assets.models_root().parent,
        paths.db_path().parent,
    } == {home}


def test_the_data_dir_override_moves_every_path_together(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _clear_home_env(monkeypatch)
    moved = tmp_path / "sandbox" / "Allice"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(moved))
    # A real %APPDATA% must not leak through when the override is set.
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "Roaming"))

    assert paths.data_dir() == moved
    assert config.settings_path() == moved / "settings.json"
    assert assets.models_root() == moved / "models"
    assert assets._cache_assets_dir() == moved / "assets"
    assert paths.db_path() == moved / "allice.db"


def test_the_models_cache_keeps_its_own_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``ALLICE_MODELS_DIR`` still wins over the data home for the voice weights."""
    _clear_home_env(monkeypatch)
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "home"))
    monkeypatch.setenv(assets.MODELS_DIR_ENV, str(tmp_path / "another-drive" / "models"))

    assert assets.models_root() == tmp_path / "another-drive" / "models"
    # The database is not affected by the models override.
    assert paths.db_path() == tmp_path / "home" / "allice.db"


def test_an_empty_data_dir_variable_falls_back_to_the_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An exported-but-empty variable (a common Windows shell artifact) is not a relocation."""
    _clear_home_env(monkeypatch)
    monkeypatch.setenv(paths.DATA_DIR_ENV, "")
    if sys.platform == "win32":
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "Roaming"))

    assert paths.data_dir() == tmp_path / "Roaming" / "Allice"


def test_paths_py_is_the_only_allice_path_computation() -> None:
    """No module may spell the application directory itself again."""
    package = Path(paths.__file__).resolve().parent
    offenders = sorted(
        module.relative_to(package).as_posix()
        for module in package.rglob("*.py")
        if module.name != "paths.py"
        and _ALLICE_LITERAL.search(module.read_text(encoding="utf-8")) is not None
    )

    assert offenders == []
