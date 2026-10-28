"""Locates the local voice models. It never downloads anything.

Three model families are needed at boot:

* the Silero VAD graph that turns microphone audio into speech probabilities — small, shipped
  with the repository under ``assets/vad``;
* the faster-whisper CTranslate2 conversion (~1.5 GB, **not** in the repository) — fetched once
  at build time by :mod:`allice_core.voice.prefetch` into the per-user models cache,
  ``%APPDATA%\\Allice\\models\\faster-whisper\\medium``;
* the Kokoro-82M ONNX graph plus its voice styles (~350 MB, **not** in the repository) — fetched
  by the same command into ``%APPDATA%\\Allice\\models\\kokoro``; synthesis never downloads.

Entry into a turn does not need a model at all — it comes from the shell's trigger (global
push-to-talk hotkey, tray toggle, ``POST /voice/listen``) or, in open-mic mode, from the VAD
itself (R-003: there is no wake word).

Resolution order for the VAD graph (first hit wins):

1. ``ALLICE_ASSETS_DIR`` — explicit override for tests and for a relocated install;
2. ``%APPDATA%/Allice/assets`` — the user-writable cache, so swapping in a retuned model is a
   file copy, not an application update;
3. ``<repository>/assets`` — resolved from this file's location, which works both from source
   and from a wheel installed in place;
4. ``./assets`` and ``../assets`` — the fallbacks for an unusual working directory.

The whisper weights and the Kokoro graph have exactly one home each — the models cache — so
there is no ambiguity about which copy the GPU is using; ``ALLICE_MODELS_DIR`` relocates that
cache.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from allice_core.paths import app_base

__all__ = [
    "ASSETS_DIR_ENV",
    "DEFAULT_STT_MODEL_SIZE",
    "KOKORO_DIRNAME",
    "KOKORO_MODEL_FILE",
    "KOKORO_VOICES_FILE",
    "MODELS_DIR_ENV",
    "STT_DIRNAME",
    "STT_MODEL_SIZES",
    "STT_WEIGHTS_FILE",
    "VAD_MODEL_FILE",
    "VoiceAssets",
    "asset_roots",
    "default_stt_model_size",
    "discover_assets",
    "downloaded_stt_sizes",
    "kokoro_model_dir",
    "models_root",
    "resolve_stt_model_size",
    "stt_model_dir",
]

#: Overrides every other location; used by tests and by a development checkout.
ASSETS_DIR_ENV: Final = "ALLICE_ASSETS_DIR"

#: Relocates the downloaded-model cache (whisper weights live here, never in the repository).
MODELS_DIR_ENV: Final = "ALLICE_MODELS_DIR"

VAD_DIRNAME: Final = "vad"

#: Silero VAD v4/v5 graph (16 kHz, 512-sample frames).
VAD_MODEL_FILE: Final = "silero_vad.onnx"

#: ``faster-whisper`` model family directory under the models cache.
STT_DIRNAME: Final = "faster-whisper"


def default_stt_model_size(platform: str | None = None) -> str:
    """The whisper size this platform runs by default.

    ``medium`` is what the sub-plan budgets for on a CUDA GPU. macOS has no GPU path for
    ctranslate2, and on the CPU (measured on an M4, 4 P-cores, int8) ``medium`` takes ~5.4 s per
    short phrase while ``small`` takes ~1.6 s with the same es/en fixture text (PRP 006).
    """
    current: str = sys.platform if platform is None else platform
    return "small" if current == "darwin" else "medium"


#: The size this platform loads and prefetches. ``DEFAULT_MODEL_SIZE`` in ``stt.py`` re-exports it.
DEFAULT_STT_MODEL_SIZE: Final = default_stt_model_size()

#: The sizes ``voice.stt`` may name, fastest first (all published as ``Systran/faster-whisper-*``).
STT_MODEL_SIZES: Final = ("base", "small", "medium", "large-v3")


def resolve_stt_model_size(setting: str, platform: str | None = None) -> str:
    """The whisper size for the ``voice.stt`` setting: a known size, else the platform default."""
    return setting if setting in STT_MODEL_SIZES else default_stt_model_size(platform)


#: The file whose presence means "the prefetch step has run".
STT_WEIGHTS_FILE: Final = "model.bin"

#: Kokoro-82M directory under the models cache.
KOKORO_DIRNAME: Final = "kokoro"

#: The ONNX graph kokoro-onnx loads (v1.0, full precision: the int8/fp16 exports are not
#: interchangeable per voice and CPU inference of 82M at fp32 is already faster than realtime).
KOKORO_MODEL_FILE: Final = "kokoro-v1.0.onnx"

#: The packed voice style vectors (one entry per voice id).
KOKORO_VOICES_FILE: Final = "voices-v1.0.bin"


@dataclass(frozen=True, slots=True)
class VoiceAssets:
    """Absolute paths of the models this run will use, plus what is missing.

    ``missing`` covers the *required* models only (the VAD graph): that is what gates loading the
    speech detector, and the app must stay usable without recognition or synthesis. The whisper
    weights and the Kokoro graph are reported separately through :attr:`stt`/:attr:`tts` so a
    missing download becomes a status error instead of taking the whole voice loop down.
    """

    vad: Path | None
    missing: tuple[str, ...]
    stt: Path | None = None
    tts: Path | None = None
    #: The whisper size these assets were resolved for (``stt`` is its directory when present).
    stt_model: str = DEFAULT_STT_MODEL_SIZE

    @property
    def complete(self) -> bool:
        """True when every model the voice loop needs to *detect* speech is present."""
        return not self.missing

    @property
    def stt_present(self) -> bool:
        """True when the whisper weights are on disk (they may still fail to load)."""
        return self.stt is not None

    @property
    def tts_present(self) -> bool:
        """True when the Kokoro graph and its voices are on disk (they may still fail to load)."""
        return self.tts is not None

    @property
    def signature(self) -> tuple[str, ...]:
        """Identity of the asset set; a change re-triggers the load.

        Both downloaded directories are part of it, so running the prefetch command while the app
        is open is picked up on the next reconcile tick instead of needing a restart.
        """
        return (
            str(self.vad) if self.vad is not None else "",
            self.stt_model,
            str(self.stt or ""),
            str(self.tts or ""),
        )


def _cache_assets_dir() -> Path:
    """The user-writable model cache, next to the settings document."""
    return app_base() / "Allice" / "assets"


def models_root() -> Path:
    """The downloaded-model cache root (``%APPDATA%/Allice/models`` unless overridden)."""
    override = os.environ.get(MODELS_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return app_base() / "Allice" / "models"


def stt_model_dir(model: str = DEFAULT_STT_MODEL_SIZE, *, root: Path | None = None) -> Path:
    """Where the whisper weights for ``model`` are expected (present or not)."""
    return (root if root is not None else models_root()) / STT_DIRNAME / model


def kokoro_model_dir(*, root: Path | None = None) -> Path:
    """Where the Kokoro graph and voice styles are expected (present or not)."""
    return (root if root is not None else models_root()) / KOKORO_DIRNAME


def asset_roots() -> tuple[Path, ...]:
    """Every directory that may hold a ``vad/`` folder, in priority order."""
    roots: list[Path] = []
    override = os.environ.get(ASSETS_DIR_ENV)
    if override:
        roots.append(Path(override).expanduser())
    roots.append(_cache_assets_dir())
    # ``allice_core/voice/assets.py`` -> repository root is three parents up from the package.
    roots.append(Path(__file__).resolve().parents[3] / "assets")
    roots.append(Path.cwd() / "assets")
    roots.append(Path.cwd().parent / "assets")

    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = str(root).lower()
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return tuple(unique)


def _first_existing(subdirectory: str, name: str, roots: tuple[Path, ...]) -> Path | None:
    for root in roots:
        candidate = root / subdirectory / name
        if candidate.is_file():
            return candidate
    return None


def discover_assets(
    roots: tuple[Path, ...] | None = None,
    *,
    stt_root: Path | None = None,
    stt_model: str = DEFAULT_STT_MODEL_SIZE,
) -> VoiceAssets:
    """Find the model files.

    Never raises and never fetches: a missing file is reported in :attr:`VoiceAssets.missing`
    (VAD) or as ``stt``/``tts`` being ``None`` so the caller can fail soft with an actionable
    message.

    Args:
        roots: VAD search roots (tests, relocated installs). Defaults to :func:`asset_roots`.
        stt_root: Models-cache root for the whisper weights and the Kokoro graph. Defaults to
            :func:`models_root`.
        stt_model: The whisper size to look for (see :func:`resolve_stt_model_size`).
    """
    search = roots if roots is not None else asset_roots()

    vad = _first_existing(VAD_DIRNAME, VAD_MODEL_FILE, search)

    missing: list[str] = []
    if vad is None:
        missing.append(f"{VAD_DIRNAME}/{VAD_MODEL_FILE} (speech detection)")

    stt_dir = stt_model_dir(stt_model, root=stt_root)
    stt = stt_dir if (stt_dir / STT_WEIGHTS_FILE).is_file() else None

    tts_dir = kokoro_model_dir(root=stt_root)
    tts = tts_dir if _kokoro_present(tts_dir) else None

    return VoiceAssets(vad=vad, missing=tuple(missing), stt=stt, tts=tts, stt_model=stt_model)


def downloaded_stt_sizes(*, root: Path | None = None) -> tuple[str, ...]:
    """The :data:`STT_MODEL_SIZES` whose weights are on disk, in that order."""
    return tuple(
        size
        for size in STT_MODEL_SIZES
        if (stt_model_dir(size, root=root) / STT_WEIGHTS_FILE).is_file()
    )


def _kokoro_present(directory: Path) -> bool:
    """True when both files kokoro-onnx opens are on disk."""
    return (directory / KOKORO_MODEL_FILE).is_file() and (directory / KOKORO_VOICES_FILE).is_file()
