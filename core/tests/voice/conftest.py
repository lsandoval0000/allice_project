"""Shared fixtures for the voice tests.

No test in this package opens a microphone, a speaker, a socket or the network. Hardware and
model-file access are behind seams (:class:`~allice_core.voice.capture.FrameSource`,
:class:`~allice_core.voice.capture.DeviceBackend`, ``model_loader``) and every test injects a WAV
fixture or a fake.

The VAD graph, however, is the real shipped file: the VAD tests run the actual ONNX model,
because a wrapper that is never executed against its model is not evidence. Nothing here loads a
second model — entry into a turn is the shell's trigger or open-mic VAD, both of which run on
this one graph (R-003: no wake word).
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest

from allice_core.voice.assets import VoiceAssets, discover_assets
from allice_core.voice.audio import Float32Array, read_wav
from allice_core.voice.vad import SileroVad

FIXTURES: Final = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def assets() -> VoiceAssets:
    """The model files shipped in ``assets/``; skips (with the reason) when they are absent."""
    found = discover_assets()
    if not found.complete:
        pytest.skip(f"voice models are not installed: {found.missing}")
    return found


@pytest.fixture(scope="session")
def clips() -> dict[str, Float32Array]:
    """Every fixture WAV, keyed by file name, already converted to 16 kHz mono float32."""
    return {path.name: read_wav(path)[0] for path in sorted(FIXTURES.glob("*.wav"))}


@pytest.fixture
def silero(assets: VoiceAssets) -> SileroVad:
    """A fresh Silero VAD (recurrent state must not leak between tests)."""
    assert assets.vad is not None  # guaranteed by the ``assets`` fixture
    return SileroVad(assets.vad)
