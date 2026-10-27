"""The per-user root must match what the Tauri shell resolves, platform by platform."""

from __future__ import annotations

from pathlib import Path

import pytest

from allice_core import paths
from allice_core.config import settings_path


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in (paths.CONFIG_DIR_ENV, "APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")


def test_windows_uses_appdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    assert paths.app_base() == tmp_path / "Roaming"


def test_windows_without_appdata_falls_back_to_roaming(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("sys.platform", "win32")
    assert paths.app_base() == tmp_path / "home" / "AppData" / "Roaming"


def test_macos_matches_tauri_data_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Tauri's data_dir() on macOS; ~/.config would leave the shell and the core on two files.
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert paths.app_base() == tmp_path / "home" / "Library" / "Application Support"


def test_other_unix_follows_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    assert paths.app_base() == tmp_path / "home" / ".config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert paths.app_base() == tmp_path / "xdg"


def test_override_wins_everywhere(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(paths.CONFIG_DIR_ENV, str(tmp_path / "scratch"))
    for platform in ("win32", "darwin", "linux"):
        monkeypatch.setattr("sys.platform", platform)
        assert paths.app_base() == tmp_path / "scratch"


def test_settings_document_sits_in_the_allice_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(paths.CONFIG_DIR_ENV, str(tmp_path))
    assert settings_path() == tmp_path / "Allice" / "settings.json"
