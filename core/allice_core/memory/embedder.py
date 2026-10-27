"""Local CPU embeddings for the memory store.

Two implementations of one :class:`Embedder` protocol:

* :class:`FastEmbedder` — the shipped one. ``fastembed``'s ONNX ``bge-small-en-v1.5`` on the
  **CPU execution provider**, cached under ``<data_dir>/models/fastembed`` so a Windows temp
  cleanup cannot delete a 130 MB download.
* :class:`HashingEmbedder` — deterministic, dependency-free, no model file. Every test uses it,
  so the default gate never downloads anything and never needs a network.

:data:`EMBEDDING_DIM` is the single spelling of the width: ``schema.sql``'s ``float[N]`` is
templated from it, and :class:`~allice_core.memory.db.MemoryStore` rejects a vector of any other
length before it reaches SQLite.

Why the CPU provider is pinned: ``fastembed``'s default device resolution picks CUDA in this venv
and would run a second ONNX session on the same GPU as Kokoro (TTS). Embedding is one short text
at a time — the CPU is the right place for it, and it keeps the voice loop's latency budget safe.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Final, Protocol, TypeAlias

import numpy as np
from numpy.typing import NDArray

from allice_core import paths

if TYPE_CHECKING:  # pragma: no cover - imported lazily so `import allice_core.memory` stays cheap
    from fastembed import TextEmbedding

__all__ = [
    "EMBEDDING_DIM",
    "EMBEDDING_MODEL",
    "Embedder",
    "EmbeddingDimensionError",
    "FastEmbedder",
    "HashingEmbedder",
    "embedding_cache_dir",
]

logger = logging.getLogger(__name__)

#: The shipped embedding model. fastembed resolves it to its ONNX conversion
#: (``Qdrant/bge-small-en-v1.5-onnx-Q``) and downloads that on first use.
EMBEDDING_MODEL: Final = "BAAI/bge-small-en-v1.5"

#: Width of every vector in the store; compiled into the ``vec0`` table definition.
EMBEDDING_DIM: Final = 384

#: Row-major batch of unit-length vectors, one row per input text.
FloatMatrix = NDArray[np.float32]

#: Guards against a division by zero for an all-zero row (kept non-zero instead).
_MIN_NORM: Final = 1e-12

#: One embedding row: a plain float sequence or the float32 row an embedder returns.
VectorRow: TypeAlias = Sequence[float] | NDArray[np.float32]

#: Word characters in any script — enough for the deterministic test embedding.
_TOKEN = re.compile(r"\w+", re.UNICODE)


class EmbeddingDimensionError(ValueError):
    """A vector's length is not :data:`EMBEDDING_DIM`; nothing was written."""


class Embedder(Protocol):
    """What the store, the retriever and the extractor need from an embedding backend."""

    @property
    def dimension(self) -> int:
        """Number of floats in one vector (always :data:`EMBEDDING_DIM`)."""
        ...

    @property
    def ready(self) -> bool:
        """True when :meth:`embed` can run without loading anything first."""
        ...

    def embed(self, texts: Sequence[str]) -> FloatMatrix:
        """Embed ``texts`` into a ``(len(texts), dimension)`` float32 matrix."""
        ...


def embedding_cache_dir() -> Path:
    """Where the ONNX model is cached: ``<data_dir>/models/fastembed``.

    Not :func:`allice_core.voice.assets.models_root`: the accept criterion pins this path, and the
    voice cache is separately relocatable (``ALLICE_MODELS_DIR``) for hardware setups that keep
    models on another drive.
    """
    return paths.data_dir() / "models" / "fastembed"


def as_batch(vectors: Sequence[VectorRow]) -> FloatMatrix:
    """Stack ``vectors`` into a validated, L2-normalized float32 matrix.

    Raises:
        EmbeddingDimensionError: a vector's length is not :data:`EMBEDDING_DIM`.
    """
    matrix = np.asarray([list(vector) for vector in vectors], dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[1] != EMBEDDING_DIM:
        width = matrix.shape[1] if matrix.ndim == 2 else 0
        raise EmbeddingDimensionError(
            f"embedding has {width} values per vector; the index expects {EMBEDDING_DIM}"
        )
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return np.asarray(matrix / np.maximum(norms, _MIN_NORM), dtype=np.float32)


class FastEmbedder:
    """``fastembed`` on CPU, loaded lazily and cached under the data home.

    Construction touches nothing: the ONNX session is built on the first :meth:`embed` or
    :meth:`warmup`. A boot warm-up is therefore a background task that can fail without failing
    startup — memory degrades to :attr:`ready` ``False`` and retrieval returns nothing.
    """

    def __init__(
        self,
        *,
        model_name: str = EMBEDDING_MODEL,
        cache_dir: Path | None = None,
    ) -> None:
        self._model_name = model_name
        self._cache_dir = cache_dir.expanduser() if cache_dir is not None else embedding_cache_dir()
        self._lock = threading.Lock()
        self._model: TextEmbedding | None = None

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIM

    @property
    def ready(self) -> bool:
        """True once the ONNX session exists (a warm-up or a first embed has run)."""
        return self._model is not None

    @property
    def cache_dir(self) -> Path:
        """The directory the model files live in."""
        return self._cache_dir

    def warmup(self) -> bool:
        """Load the model now. Blocking; run it via ``asyncio.to_thread`` from a lifespan.

        Returns:
            Whether the embedder is ready. A failure is logged, never raised: chat must keep
            working when the model is missing or the first download cannot reach the network.
        """
        try:
            self._load()
        except Exception as exc:
            logger.warning(
                "embedding model %s could not be loaded (%s); memory retrieval stays off",
                self._model_name,
                exc,
            )
            return False
        logger.info("embedding model %s ready on CPU", self._model_name)
        return True

    def embed(self, texts: Sequence[str]) -> FloatMatrix:
        """Embed ``texts``; the first call pays for the model load.

        Raises:
            ImportError: ``fastembed`` is not installed.
            Exception: the model file is missing and could not be downloaded.
        """
        items = list(texts)
        if not items:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        model = self._load()
        vectors = [np.asarray(vector, dtype=np.float32) for vector in model.embed(items)]
        return as_batch(vectors)

    def _load(self) -> TextEmbedding:
        """Build the ONNX session once (double-checked under a lock: warm-up races retrieval)."""
        loaded = self._model
        if loaded is not None:
            return loaded
        with self._lock:
            if self._model is None:
                from fastembed import TextEmbedding

                local_only = self._cached()
                self._cache_dir.mkdir(parents=True, exist_ok=True)
                self._model = TextEmbedding(
                    model_name=self._model_name,
                    cache_dir=str(self._cache_dir),
                    # Default device resolution picks CUDA here; the voice loop owns the GPU.
                    providers=["CPUExecutionProvider"],
                    # Once the cache is populated an offline start must not wait on a timeout.
                    local_files_only=local_only,
                )
        return self._model

    def _cached(self) -> bool:
        """True when the cache directory already holds model files."""
        try:
            return self._cache_dir.is_dir() and any(self._cache_dir.iterdir())
        except OSError:
            return False


class HashingEmbedder:
    """Deterministic 384-d vectors from token hashes — no model, no download, no network.

    This is what every test uses (and the only embedder the default gate ever constructs). It is
    a signed feature-hashing bag of words: identical text gives identical vectors, a
    near-identical text shares almost all of its coordinates, and a shared token always lands on
    the same coordinate. It is *not* semantic — it exists to exercise the plumbing, not quality.
    """

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIM

    @property
    def ready(self) -> bool:
        return True

    def embed(self, texts: Sequence[str]) -> FloatMatrix:
        """Embed ``texts`` (L2-normalized, ``(n, 384)`` float32)."""
        items = list(texts)
        if not items:
            return np.zeros((0, EMBEDDING_DIM), dtype=np.float32)
        matrix = np.zeros((len(items), EMBEDDING_DIM), dtype=np.float32)
        for row, text in enumerate(items):
            tokens = _TOKEN.findall(text.lower())
            if not tokens:
                # Never leave a zero row: cosine distance is undefined for it.
                matrix[row, _bucket(text, salt=b"")[0]] = 1.0
                continue
            for token in tokens:
                index, sign = _bucket(token, salt=b"t")
                matrix[row, index] += sign
        return as_batch(list(matrix))


def _bucket(token: str, *, salt: bytes) -> tuple[int, float]:
    """Stable ``(coordinate, sign)`` for ``token`` (``hash()`` is salted per process)."""
    digest = hashlib.blake2b(salt + token.encode("utf-8"), digest_size=8).digest()
    value = int.from_bytes(digest, "big")
    return value % EMBEDDING_DIM, 1.0 if (value >> 63) & 1 else -1.0
