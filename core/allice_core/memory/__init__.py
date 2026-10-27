"""Persistent memory: one SQLite database, a sqlite-vec index and local CPU embeddings.

Import surface for the rest of the sidecar. Nothing here imports the agent, so the dependency
graph stays acyclic::

    agent.py  →  (TurnMemory protocol, injectable)  ←  memory.service
    memory.service  →  memory.db  →  memory.episodes
                    →  memory.embedder  →  allice_core.paths
                    →  memory.extractor  →  allice_core.llm.opencode
                    →  memory.retriever  →  memory.db
"""

from __future__ import annotations

from allice_core.memory.db import (
    MemoryStore,
    MemoryUnavailable,
    open_db,
)
from allice_core.memory.embedder import (
    EMBEDDING_DIM,
    EMBEDDING_MODEL,
    Embedder,
    EmbeddingDimensionError,
    FastEmbedder,
    HashingEmbedder,
    embedding_cache_dir,
)
from allice_core.memory.extractor import (
    EpisodeDigest,
    EpisodeSummary,
    ExtractTurn,
    FactOp,
    MemoryOpRejected,
    MemoryOps,
    TurnSnapshot,
    UtilityExtractor,
    apply_ops,
)
from allice_core.memory.service import MemoryService, MemoryStatus

__all__ = [
    "EMBEDDING_DIM",
    "EMBEDDING_MODEL",
    "Embedder",
    "EmbeddingDimensionError",
    "EpisodeDigest",
    "EpisodeSummary",
    "ExtractTurn",
    "FactOp",
    "FastEmbedder",
    "HashingEmbedder",
    "MemoryOpRejected",
    "MemoryOps",
    "MemoryService",
    "MemoryStatus",
    "MemoryStore",
    "MemoryUnavailable",
    "TurnSnapshot",
    "UtilityExtractor",
    "apply_ops",
    "embedding_cache_dir",
    "open_db",
]
