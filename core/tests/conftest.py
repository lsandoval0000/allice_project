"""Shared test fixtures.

Every test in this suite must pass with the network unplugged and with
``ALLICE_OPEN_CODE_SUBSCRIPTION_KEY`` unset. Closing pydantic-ai's global request gate is the
belt-and-braces guarantee: a test that forgets to inject a fake model fails loudly instead of
calling opencode-go for real.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from pydantic_ai.models import override_allow_model_requests


@pytest.fixture(autouse=True)
def _forbid_model_requests() -> Iterator[None]:
    with override_allow_model_requests(False):
        yield


@pytest.fixture(autouse=True)
def _no_system_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never read or write the developer's real keychain: keys come from the environment only.

    Tests that exercise the keychain path install their own in-memory backend over this one.
    """
    from allice_core.llm import keys

    monkeypatch.setattr(keys, "_backend", lambda: None)
