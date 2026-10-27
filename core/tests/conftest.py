"""Shared test fixtures.

Every test in this suite must pass with the network unplugged and with
``ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`` unset. Closing pydantic-ai's global request gate is the
belt-and-braces guarantee: a test that forgets to inject a fake model fails loudly instead of
calling opencode-go for real.

The autouse data-home fixture exists for the same reason one level down: ``Settings`` ships
memory enabled (GR-011), so an app built from the production settings provider opens a memory
database. Redirecting ``ALLICE_DATA_DIR`` at ``tmp_path`` is what keeps a test run from touching
the developer's real ``%APPDATA%\\Allice\\allice.db``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic_ai.models import override_allow_model_requests

from allice_core import paths


@pytest.fixture(autouse=True)
def _forbid_model_requests() -> Iterator[None]:
    with override_allow_model_requests(False):
        yield


@pytest.fixture(autouse=True)
def _isolated_data_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Give every test its own data home under ``tmp_path``."""
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "data-home"))
