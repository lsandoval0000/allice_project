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
