"""faster-whisper speech recognition: the model, the load ladder, and provisional transcripts.

One model, loaded **once** at sidecar boot in a worker thread (never inside the audio loop, never
lazily on the first turn): ``WhisperModel("medium", device="cuda", compute_type="int8")`` reading
the weights from a local directory. Nothing here downloads anything — :mod:`allice_core.voice.
prefetch` puts the files on disk at build time, and a missing directory is a soft, actionable
error (see :class:`SttModelError`) rather than a silent download.

Three layers, deliberately separate:

* :func:`load_whisper` is the **ladder**. ctranslate2 needs a CUDA-12 cuBLAS/cuDNN that matches
  the driver, which is the flakiest part of a Windows GPU install, so the loader tries
  ``int8 → int8_float16 → float16`` and only then CPU, logging which rung won. Every rung is
  *proven* with a real 0.5 s inference (:meth:`WhisperStt.warmup`) — constructing a model can
  succeed while the first encode fails on a missing ``cublas64_12.dll``, which would otherwise
  surface as a broken first turn instead of a reported fallback. A rung that fails *because a CUDA
  library is missing* ends the GPU ladder rather than walking down it: no compute type supplies a
  missing DLL, and on the measured build the next rung hung forever instead of failing (see
  :func:`_is_missing_cuda_library`).
* :class:`WhisperStt` is the **transcribe policy**: ``vad_filter=True`` (faster-whisper's own
  Silero pass trims silence a second time), ``beam_size=BEAM_SIZE`` (greedy — the decoding width is
  a latency term, and the fixtures are diffed when it changes), no
  ``condition_on_previous_text`` (a misheard word must not poison the next segment), and
  automatic language detection so Spanish and English work without a setting. ctranslate2
  sessions are not re-entrant, so calls are serialised with a lock — a partial and a final can
  legitimately overlap.
* :class:`PartialGate` is the **partial-transcript rule**, and it is pure: probabilities in,
  "worth a provisional transcription" out, driven by the VAD's own silence run and the audio
  clock. faster-whisper has no streaming API, so a partial is a re-transcription of everything
  heard so far (bounded by the 10 s utterance cap), published when a pause looks like a phrase
  boundary. It fires at most :data:`PARTIAL_MAX_HZ` times a second, at most once per pause.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, TypeAlias

import numpy as np

from allice_core.voice.assets import DEFAULT_STT_MODEL_SIZE
from allice_core.voice.audio import SAMPLE_RATE, Float32Array
from allice_core.voice.vad import EOU_SILENCE_MS

__all__ = [
    "BEAM_SIZE",
    "COMPUTE_TYPE_LADDER",
    "CPU_COMPUTE_TYPE",
    "CPU_DEVICE",
    "DEFAULT_MODEL_SIZE",
    "GPU_DEVICE",
    "MIN_AUDIO_MS",
    "MIN_SAMPLES",
    "PARTIAL_MAX_HZ",
    "PARTIAL_PAUSE_MS",
    "PREFETCH_COMMAND",
    "ModelFactory",
    "PartialGate",
    "SttBackend",
    "SttModelError",
    "SttSpeechPipeline",
    "Transcription",
    "WhisperStt",
    "default_model_factory",
    "load_whisper",
    "register_cuda_libraries",
]

logger = logging.getLogger(__name__)

#: The size the sub-plan budgets for (≈2.2 GB VRAM int8 on a 12 GB card).
DEFAULT_MODEL_SIZE: Final = DEFAULT_STT_MODEL_SIZE

#: The fallback ladder, best first. ``int8`` is the plan's target: fastest to first token and the
#: smallest VRAM footprint. The other two exist because a wheel/driver mismatch can reject the
#: bare-int8 kernel while a float16 kernel still loads.
COMPUTE_TYPE_LADDER: Final[tuple[str, ...]] = ("int8", "int8_float16", "float16")

GPU_DEVICE: Final = "cuda"

#: CPU is the degraded last resort, reported through ``backend.status`` when it happens.
CPU_DEVICE: Final = "cpu"
CPU_COMPUTE_TYPE: Final = "int8"

#: Below this there is no utterance worth a model pass (a click, a cough).
MIN_AUDIO_MS: Final = 200.0

#: :data:`MIN_AUDIO_MS` in samples, the value the guard compares against.
MIN_SAMPLES: Final = int(SAMPLE_RATE * MIN_AUDIO_MS / 1_000.0)

#: Silence that makes an open utterance worth a provisional transcript. Must stay below the VAD's
#: EOU threshold, otherwise a partial could never happen before the turn closes.
PARTIAL_PAUSE_MS: Final = 600.0

#: Decoding width. Greedy (1) rather than beam 2: beam search re-runs the decoder per surviving
#: hypothesis and the second beam buys nothing measurable on a clean close-mic utterance, while
#: this is one of the terms node 5.3 spends against the latency budget. Changing it means
#: re-transcribing the es/en fixtures and diffing the text — a word-level regression is a stop,
#: not a trade.
BEAM_SIZE: Final = 1

#: Publication ceiling for partials, as the sub-plan specifies.
PARTIAL_MAX_HZ: Final = 3.0

#: The command that puts the weights on disk; quoted in every error message about them.
PREFETCH_COMMAND: Final = "uv run python -m allice_core.voice.prefetch"

#: Files ctranslate2 needs inside the model directory. Checked before a load is attempted.
REQUIRED_WEIGHT_FILES: Final[tuple[str, ...]] = (
    "model.bin",
    "config.json",
    "tokenizer.json",
    "vocabulary.txt",
)

#: 0.5 s of digital silence: enough to run the encoder once and prove the CUDA libs resolve.
WARMUP_SAMPLES: Final = SAMPLE_RATE // 2

#: ``faster_whisper.WhisperModel`` has no type information (there is no ``py.typed``); the call
#: sites below are typed by hand, which is narrower than wrapping the whole library.
TranscriberModel: TypeAlias = Any
ModelFactory: TypeAlias = Callable[..., TranscriberModel]


class SttModelError(RuntimeError):
    """The weights are not installed, or no device/compute type could run them."""


@dataclass(frozen=True, slots=True)
class SttBackend:
    """What actually loaded — the numbers ``/voice/status`` and the logs report."""

    model: str
    device: str
    compute_type: str
    #: CPU: the last resort. Never silent — the status detail says so.
    degraded: bool = False
    #: A later rung of the GPU ladder won (still full quality, more VRAM).
    fallback: bool = False

    @property
    def detail(self) -> str:
        """One human-readable line: model, compute type, device, and how it got there."""
        text = f"whisper {self.model} {self.compute_type} on {self.device}"
        if self.degraded:
            return f"{text} (CPU fallback: degraded)"
        if self.fallback:
            return f"{text} (moved down the fallback ladder)"
        return text


@dataclass(frozen=True, slots=True)
class Transcription:
    """One model pass: the text plus what Whisper thought the language was."""

    text: str = ""
    language: str | None = None
    language_probability: float = 0.0


def register_cuda_libraries() -> tuple[Path, ...]:
    """Make the pip-installed CUDA runtime findable by ctranslate2. Idempotent, Windows-only.

    ctranslate2 links against cuBLAS 12 and cuDNN 9 instead of bundling them, and it loads them
    on the **first encode**, not at import. Windows does not search ``site-packages`` for DLLs, so
    the ``nvidia-*`` wheels' ``bin`` directories have to be registered by hand — adding them to
    ``PATH`` is what a plain ``LoadLibrary("cublas64_12.dll")`` honours, and
    ``os.add_dll_directory`` covers the search-flag variant. Both are done because which one
    matters is a ctranslate2 implementation detail.

    Returns the directories that were registered, for the log line and for diagnostics. An empty
    tuple means "not Windows, or neither the NVIDIA wheels nor the downloaded payload are
    installed" — the ladder then reports whatever the driver gives it.
    """
    global _cuda_registered, _cuda_dirs
    with _cuda_lock:
        if _cuda_registered:
            return _cuda_dirs
        _cuda_registered = True
        if sys.platform != "win32":
            return ()
        locations: list[str] = []
        try:
            spec = importlib.util.find_spec("nvidia")
        except (ImportError, ValueError):  # a half-installed wheel must not break the ladder
            logger.warning("the nvidia package could not be inspected; using the system libraries")
        else:
            if spec is not None:
                locations = list(spec.submodule_search_locations or ())
        # The payload the installer leaves out (SP-8 node 4.2) is a *second* source of the same
        # tree, at the level ``find_spec("nvidia")`` reports — ``<payload>/nvidia`` — so the
        # ``package/leaf`` walk below finds ``<payload>/nvidia/cublas/bin`` with no new rule. A
        # failed ``find_spec`` must not return early any more: the payload is the only CUDA
        # runtime a packaged build has. The import is lazy, exactly like ``faster_whisper``
        # below, so importing this module still costs nothing.
        from allice_core.voice.payload import cuda_roots

        locations += [str(root) for root in cuda_roots()]
        added: list[Path] = []
        for location in locations:
            for package, leaf in _CUDA_DLL_SUBDIRS:
                directory = Path(location) / package / leaf
                if not directory.is_dir():
                    continue
                with contextlib.suppress(OSError):
                    # The handle keeps the directory registered for the process lifetime.
                    _dll_handles.append(os.add_dll_directory(str(directory)))
                os.environ["PATH"] = f"{directory}{os.pathsep}{os.environ.get('PATH', '')}"
                added.append(directory)
        _cuda_dirs = tuple(added)
        if added:
            logger.info("cuda runtime libraries registered from %s", ", ".join(map(str, added)))
        else:
            logger.info("no pip-installed cuda runtime found; relying on the system libraries")
        return _cuda_dirs


#: Where the ``nvidia-*`` wheels keep their DLLs on Windows. The first three are what ctranslate2
#: loads on its first encode; the last three are what ONNX Runtime's CUDA execution provider loads
#: when it builds the Kokoro session (``onnxruntime_providers_cuda.dll`` needs cudart, cuFFT and
#: cuRAND in addition to cuBLAS/cuDNN), so one registry serves both models.
_CUDA_DLL_SUBDIRS: Final[tuple[tuple[str, str], ...]] = (
    ("cublas", "bin"),
    ("cudnn", "bin"),
    ("cuda_nvrtc", "bin"),
    ("cuda_runtime", "bin"),
    ("cufft", "bin"),
    ("curand", "bin"),
)

_cuda_lock = threading.Lock()
_cuda_registered = False
_cuda_dirs: tuple[Path, ...] = ()
#: ``os.add_dll_directory`` handles are valid only while referenced.
_dll_handles: list[Any] = []


def default_model_factory(model_path: str, *, device: str, compute_type: str) -> TranscriberModel:
    """Build a ``faster_whisper.WhisperModel`` from a local directory (imported lazily).

    The import is inside the function on purpose: importing faster-whisper pulls ctranslate2 and
    tokenizers (~3 s here) and the sidecar must answer ``/health`` long before that.
    """
    from faster_whisper import WhisperModel

    return WhisperModel(model_path, device=device, compute_type=compute_type)


class WhisperStt:
    """One loaded model plus the transcribe policy the voice loop relies on."""

    def __init__(self, model: TranscriberModel, *, backend: SttBackend) -> None:
        self._model = model
        self._backend = backend
        # ctranslate2 sessions hold mutable state; a partial and a final can overlap, so the
        # model is used by one thread at a time rather than trusting it to be re-entrant.
        self._lock = threading.Lock()

    @property
    def backend(self) -> SttBackend:
        """What is loaded and on which device."""
        return self._backend

    @property
    def available(self) -> bool:
        """A loaded model can always transcribe."""
        return True

    def transcribe(self, audio: Float32Array, *, language: str | None = None) -> Transcription:
        """Transcribe one utterance (or the utterance so far, for a partial).

        ``language=None`` is auto-detection, which is what makes the es/en fixtures work with one
        model and no setting. The result is empty for audio shorter than
        :data:`MIN_AUDIO_MS` — the model would only hallucinate on it.
        """
        pcm = _as_pcm(audio)
        if pcm.size < MIN_SAMPLES:
            return Transcription()

        started = time.perf_counter()
        with self._lock:
            segments, info = self._model.transcribe(
                pcm,
                vad_filter=True,
                beam_size=BEAM_SIZE,
                condition_on_previous_text=False,
                language=language,
            )
            # ``segments`` is a generator: it has to be consumed while the lock is held.
            text = " ".join(part for part in (segment.text.strip() for segment in segments) if part)
        logger.debug(
            "whisper %s transcribed %.2f s in %.0f ms",
            self._backend.compute_type,
            pcm.size / SAMPLE_RATE,
            (time.perf_counter() - started) * 1_000.0,
        )
        return Transcription(
            text=text,
            language=str(getattr(info, "language", "") or "") or None,
            language_probability=float(getattr(info, "language_probability", 0.0) or 0.0),
        )

    def warmup(self) -> None:
        """Run one real inference so a broken CUDA runtime fails *here*, not on the first turn."""
        self.transcribe(np.zeros(WARMUP_SAMPLES, dtype=np.float32))


def _as_pcm(audio: Float32Array) -> Float32Array:
    """Normalise whatever the loop handed us to a contiguous 1-D float32 array."""
    array = np.asarray(audio, dtype=np.float32)
    return np.ascontiguousarray(array.reshape(-1))


def _require_weights(directory: Path) -> None:
    """Raise an actionable error when the prefetch step has not run."""
    if not directory.is_dir():
        raise SttModelError(
            f"whisper weights are not installed in {directory}: run `{PREFETCH_COMMAND}`"
        )
    missing = [name for name in REQUIRED_WEIGHT_FILES if not (directory / name).is_file()]
    if missing:
        raise SttModelError(
            f"whisper weights in {directory} are incomplete (missing {', '.join(missing)}): "
            f"run `{PREFETCH_COMMAND} --force`"
        )


#: Fragments of the error ctranslate2 (or ONNX Runtime) raises when the CUDA runtime this build
#: links against is not on the machine at all. Matched case-insensitively against the exception.
_MISSING_CUDA_LIBRARY_MARKERS: Final[tuple[str, ...]] = (
    "cublas64_",
    "cudnn64_",
    "cudart64_",
    "cufft64_",
    "curand64_",
    "nvrtc64_",
    "onnxruntime_providers_cuda.dll",
    # Windows' own "the specified module could not be found": a LoadLibrary of a missing DLL.
    "winerror 126",
)


def _is_missing_cuda_library(exc: BaseException) -> bool:
    """True when ``exc`` says the CUDA runtime is absent, not that this kernel was rejected.

    The distinction is the ladder's rule (measured 2026-10-29, R-020). With no ``nvidia`` tree,
    ctranslate2's first encode raises ``Library cublas64_12.dll is not found or cannot be loaded``.
    That is not a "try the next GPU rung" error — no compute type supplies a missing DLL — and in
    the measured build the *next* rung (``cuda/int8_float16``) did not fail at all: it hung forever
    inside ``encode``, which left ``/voice/status`` at ``mode:"loading"`` for 418 s while
    ``/health`` stayed 200. So a missing-library failure ends the GPU ladder and the CPU rung is
    tried instead.
    """
    text = str(exc).lower()
    return any(marker in text for marker in _MISSING_CUDA_LIBRARY_MARKERS)


def _attempt_rung(
    directory: Path,
    *,
    model_size: str,
    factory: ModelFactory,
    device: str,
    compute_type: str,
    preferred: tuple[str, str],
) -> tuple[WhisperStt, float]:
    """Build one rung and prove it with a real inference; return it with the warmup duration."""
    model = factory(str(directory), device=device, compute_type=compute_type)
    backend = SttBackend(
        model=model_size,
        device=device,
        compute_type=compute_type,
        degraded=device != GPU_DEVICE,
        fallback=(device, compute_type) != preferred,
    )
    stt = WhisperStt(model, backend=backend)
    started = time.perf_counter()
    stt.warmup()
    return stt, (time.perf_counter() - started) * 1_000.0


def _log_loaded(stt: WhisperStt, warmup_ms: float, failures: Sequence[str]) -> None:
    """Log which rung won and — in the same line — what pushed the ladder down to it."""
    backend = stt.backend
    logger.info(
        "whisper %s loaded on %s/%s (warmup %.0f ms)",
        backend.model,
        backend.device,
        backend.compute_type,
        warmup_ms,
    )
    if backend.degraded:
        logger.warning(
            "whisper fell back to the CPU (degraded); earlier attempts: %s",
            "; ".join(failures),
        )
    elif backend.fallback:
        logger.warning(
            "whisper fell back to %s (earlier attempts: %s)",
            backend.compute_type,
            "; ".join(failures),
        )


def load_whisper(
    model_path: Path | str,
    *,
    model_size: str = DEFAULT_MODEL_SIZE,
    factory: ModelFactory = default_model_factory,
    compute_types: Sequence[str] = COMPUTE_TYPE_LADDER,
    allow_cpu_fallback: bool = True,
) -> WhisperStt:
    """Load the model down the ``int8 → int8_float16 → float16 → CPU`` ladder.

    Every rung is proven with a warmup inference before it is accepted, and the winner is logged
    — including the failure that pushed the ladder down, so a silent degradation is impossible.

    **The ladder stops early on a missing CUDA runtime.** A rung that fails because a CUDA library
    is not installed is not a reason to try a different compute type — no compute type supplies a
    missing DLL — and on the measured build the second GPU rung hung forever instead of failing.
    That failure therefore ends the GPU ladder and the CPU rung is tried next (reported as
    ``degraded``); a rung that fails for any other reason still walks down to the next one.

    Raises :class:`SttModelError` when nothing works; the runtime turns that into a soft
    ``backend.status`` error and keeps the app usable.

    Args:
        model_path: Directory holding the CTranslate2 conversion (``model.bin`` and friends).
        model_size: Reported model name; it is not used to resolve a path.
        factory: Seam for tests — anything callable like ``WhisperModel(path, device=, ...)``.
        compute_types: The GPU ladder, best first.
        allow_cpu_fallback: Whether CPU may be tried after the whole GPU ladder failed.
    """
    directory = Path(model_path)
    _require_weights(directory)
    register_cuda_libraries()

    preferred = (GPU_DEVICE, compute_types[0] if compute_types else CPU_COMPUTE_TYPE)
    failures: list[str] = []

    for compute_type in compute_types:
        try:
            stt, warmup_ms = _attempt_rung(
                directory,
                model_size=model_size,
                factory=factory,
                device=GPU_DEVICE,
                compute_type=compute_type,
                preferred=preferred,
            )
        except Exception as exc:
            failures.append(f"{GPU_DEVICE}/{compute_type}: {exc}")
            logger.warning("whisper could not run on %s/%s: %s", GPU_DEVICE, compute_type, exc)
            if _is_missing_cuda_library(exc):
                logger.warning(
                    "whisper: the CUDA runtime is not installed (%s); skipping the remaining GPU "
                    "rungs and using the CPU",
                    exc,
                )
                break
            continue
        _log_loaded(stt, warmup_ms, failures)
        return stt

    if allow_cpu_fallback:
        try:
            stt, warmup_ms = _attempt_rung(
                directory,
                model_size=model_size,
                factory=factory,
                device=CPU_DEVICE,
                compute_type=CPU_COMPUTE_TYPE,
                preferred=preferred,
            )
        except Exception as exc:
            failures.append(f"{CPU_DEVICE}/{CPU_COMPUTE_TYPE}: {exc}")
            logger.warning(
                "whisper could not run on %s/%s: %s", CPU_DEVICE, CPU_COMPUTE_TYPE, exc
            )
        else:
            _log_loaded(stt, warmup_ms, failures)
            return stt

    raise SttModelError(
        "whisper could not start on any device ("
        + "; ".join(failures)
        + "). Check the NVIDIA driver and the cuBLAS/cuDNN wheels, or set "
        "voice.stt to a CPU-friendly install."
    )


class PartialGate:
    """When the growing utterance deserves a provisional transcription.

    Input is the VAD's own silence run and the audio clock, so this is as deterministic as the
    VAD gate it follows — no wall clock, no model, no threads.

    The rule is "one partial per pause that reaches :data:`PARTIAL_PAUSE_MS`". The window is
    narrow by construction: :data:`~allice_core.voice.vad.EOU_SILENCE_MS` (700 ms) closes the
    utterance, so a pause between the two thresholds is what yields a partial, while a longer
    pause ends the turn and its *final* transcript covers everything. The constructor refuses a
    pause threshold at or above EOU so that configuration mistake cannot silently disable
    partials.

    The throttle is defensive rather than load-bearing: two consecutive pauses cannot be closer
    than ``pause_ms`` apart, but the sub-plan asks for ≤3 Hz and a rule in one place is easier to
    trust than a comment.
    """

    def __init__(
        self,
        *,
        pause_ms: float = PARTIAL_PAUSE_MS,
        max_hz: float = PARTIAL_MAX_HZ,
        eou_silence_ms: float = EOU_SILENCE_MS,
    ) -> None:
        if pause_ms <= 0:
            raise ValueError("pause_ms must be positive")
        if max_hz <= 0:
            raise ValueError("max_hz must be positive")
        if pause_ms >= eou_silence_ms:
            raise ValueError(
                f"pause_ms ({pause_ms}) must stay below the end-of-utterance silence "
                f"({eou_silence_ms}), otherwise a partial could never fire"
            )
        self.pause_ms = pause_ms
        self.max_hz = max_hz
        self._min_interval_ms = 1_000.0 / max_hz
        self._last_emit_ms: float | None = None
        self._armed = True

    def observe(self, *, timestamp_ms: float, silence_ms: float) -> bool:
        """Feed one frame's state; ``True`` means "re-transcribe what we have so far".

        ``silence_ms`` is the VAD gate's accumulated silence for the utterance in progress and
        ``timestamp_ms`` the audio clock at that frame, so a replayed fixture always produces the
        same partials.
        """
        if silence_ms <= 0.0:
            # Speech resumed: the next pause is a new opportunity.
            self._armed = True
            return False
        if silence_ms < self.pause_ms or not self._armed:
            return False

        self._armed = False
        last = self._last_emit_ms
        if last is not None and timestamp_ms - last < self._min_interval_ms:
            return False
        self._last_emit_ms = timestamp_ms
        return True

    def reset(self) -> None:
        """Forget the previous utterance (the audio clock restarts with it)."""
        self._last_emit_ms = None
        self._armed = True


class SttSpeechPipeline:
    """The ``SpeechPipeline`` seam with recognition filled in and playback still absent.

    ``transcribe`` closes a turn, ``transcribe_partial`` feeds ``transcript.partial``. ``respond``
    and ``speak`` stay no-ops until nodes 4.1/4.2 wire the chat agent and Kokoro in: a recognised
    utterance is published as ``transcript.final`` and the turn ends without a spoken reply,
    which is the honest state of the loop rather than a fake one.
    """

    def __init__(self, stt: WhisperStt) -> None:
        self._stt = stt

    @property
    def stt(self) -> WhisperStt:
        """The loaded model, for status and diagnostics."""
        return self._stt

    @property
    def available(self) -> bool:
        """Recognition is wired, so speech can become text."""
        return self._stt.available

    async def transcribe(self, audio: Float32Array) -> str | None:
        """Transcribe a closed utterance off the event loop."""
        result = await asyncio.to_thread(self._stt.transcribe, audio)
        return result.text or None

    async def transcribe_partial(self, audio: Float32Array) -> str | None:
        """Transcribe the utterance so far (a VAD pause, not the end of the turn)."""
        result = await asyncio.to_thread(self._stt.transcribe, audio)
        return result.text or None

    async def respond(self, text: str, turn_id: str) -> None:
        """No chat turn yet: node 4.2 owns it."""
        return None

    async def speak(self, turn_id: str) -> None:
        """No playback yet: node 4.1 owns it."""
        return None

    async def stop_speaking(self) -> None:
        """Nothing to stop yet."""
        return None
