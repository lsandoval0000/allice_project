"""Description matching: which installed skill, if any, a chat turn is asking for.

A skill's ``description`` is written *for* this module (``"Save text into Notepad. Use when the user
asks to write a note."``), so the obvious router is a similarity test between the turn's text and
each description. :class:`SkillIndex` keeps one vector per skill — the text is
``"<name>: <description>"`` — and answers the closest one whose cosine reaches
:data:`MATCH_THRESHOLD`.

Three properties make it safe to sit in the chat path:

* **Advisory, never load-bearing.** :meth:`SkillIndex.match` answers ``None`` for every reason it
  cannot decide — the embedder is not warm, nothing is indexed, the query is blank — and the caller
  answers that turn with the model instead. A cold model or a broken library costs a fallback reply,
  never an error and never a hang (the caller runs this off the event loop, and the app bounds it).
* **Rebuilds only when the library changed.** :meth:`SkillIndex.rebuild` fingerprints the
  ``(name, description)`` set first, so the per-turn attempt over an unchanged library costs one
  digest and no embedding. A folder added, removed, renamed or re-described changes the fingerprint
  and forces a fresh batch; the order of the scan does not.
* **Cosine, not distance.** Both embedders in :mod:`allice_core.memory.embedder` answer
  L2-normalised rows (``as_batch``), so the similarity is a dot product — there is no second
  normalisation here.

:data:`MATCH_THRESHOLD` is **provisional**. 0.55 is a guess fitted to the shape of the embedding
space, not a measurement: node 6.2 records the scores real descriptions answer and the value is
revised from that evidence. Being wrong in the low direction costs a model answer, which is the safe
side to fail on.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Protocol

import numpy as np

from allice_core.memory.embedder import Embedder, FloatMatrix

__all__ = [
    "MATCH_THRESHOLD",
    "SkillDocument",
    "SkillIndex",
    "SkillMatch",
]

#: The cosine a description has to reach before a turn is routed to it.
#:
#: **Provisional** (node 3.1): chosen from the shape of the embedding space, not measured. Node 6.2
#: records the scores the shipped descriptions answer and this value is revised from that evidence.
MATCH_THRESHOLD: Final = 0.55


class SkillDocument(Protocol):
    """The two fields matching reads — ``library.SkillEntry`` and ``loader.Skill`` both have them.

    Structural on purpose: the index has no opinion about trust, paths or entry scripts, so it can
    be handed either the tab's read model or the loader's object without importing either.
    Read-only properties because both records are frozen: a writable-attribute protocol would
    reject them under mypy's strict mode.
    """

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str: ...


@dataclass(frozen=True, slots=True)
class SkillMatch:
    """The best description for one query, and how close it came.

    ``name`` is the routed identity (what the runner starts); ``description`` is kept because it is
    the text the score was measured against, which is what makes a match explainable.
    """

    name: str
    description: str
    score: float


class SkillIndex:
    """One vector per installed skill, refreshed only when the ``(name, description)`` set changes.

    Thread-safe: the chat path calls :meth:`rebuild` and :meth:`match` from worker threads
    (``asyncio.to_thread``), so a lock guards the swapped pair of documents and vectors. The query
    is embedded *outside* that lock — a slow model must not serialise two turns' lookups — and the
    snapshot taken under it stays consistent because the pair is only ever replaced together.

    Args:
        embedder: The memory service's embedder. Matching is off while ``embedder.ready`` is false
            and turns themselves on after the boot warm-up, with no re-wiring.
    """

    def __init__(self, embedder: Embedder) -> None:
        self._embedder = embedder
        self._lock = threading.Lock()
        self._fingerprint: bytes | None = None
        self._documents: tuple[SkillDocument, ...] = ()
        self._vectors: FloatMatrix | None = None

    # ------------------------------------------------------------------ state

    @property
    def ready(self) -> bool:
        """Whether :meth:`match` can answer (``False`` ⇒ it answers ``None``)."""
        return self._embedder.ready and self._vectors is not None and self._vectors.shape[0] > 0

    @property
    def detail(self) -> str | None:
        """Why :meth:`match` answers ``None``; ``None`` when the index can match.

        The report exists so "no skill matched" and "matching is off" are distinguishable in a log
        line instead of both reading as a plain miss.
        """
        if not self._embedder.ready:
            return "the embedding model is not loaded yet, so skill matching is off"
        if self._vectors is None or self._vectors.shape[0] == 0:
            return "no installed skill is indexed yet"
        return None

    @property
    def size(self) -> int:
        """How many skills are indexed (a test seam and a log line)."""
        return len(self._documents)

    # ------------------------------------------------------------------ index

    def rebuild(self, skills: Sequence[SkillDocument]) -> bool:
        """Index ``skills``; answer whether embedding actually ran.

        Cheap when nothing changed: the ``(name, description)`` fingerprint is compared before
        anything is embedded, so the once-per-turn call over a stable library is one digest. A
        not-ready embedder also answers ``False`` *without* embedding — the fingerprint is
        deliberately not recorded, so the next turn retries once the warm-up has finished.
        """
        wanted = tuple(sorted(skills, key=lambda skill: skill.name))
        fingerprint = _fingerprint(wanted)
        with self._lock:
            if fingerprint == self._fingerprint:
                return False
            if not wanted:
                # An empty library is a valid index: nothing to match, and no embedder call.
                self._documents = ()
                self._vectors = None
                self._fingerprint = fingerprint
                return False
            if not self._embedder.ready:
                return False
            vectors = self._embedder.embed([_document(skill) for skill in wanted])
            self._documents = wanted
            self._vectors = np.asarray(vectors, dtype=np.float32)
            self._fingerprint = fingerprint
            return True

    def match(self, query: str) -> SkillMatch | None:
        """The closest indexed skill at or above :data:`MATCH_THRESHOLD`, or ``None``.

        ``None`` is the answer for a blank query, an index that has never been built, and an
        embedder that is not ready — the caller treats all of them the same way (the model
        answers), and :attr:`detail` says which one it was.
        """
        text = " ".join(query.split())
        if not text:
            return None
        with self._lock:
            documents = self._documents
            vectors = self._vectors
        if vectors is None or not documents or not self._embedder.ready:
            return None
        row = np.asarray(self._embedder.embed([text])[0], dtype=np.float32)
        # Rows are unit length out of every embedder (``as_batch``), so the dot is the cosine.
        scores = vectors @ row
        best = int(np.argmax(scores))
        score = float(scores[best])
        if score < MATCH_THRESHOLD:
            return None
        document = documents[best]
        return SkillMatch(name=document.name, description=document.description, score=score)


# ---------------------------------------------------------------------- helpers


def _document(skill: SkillDocument) -> str:
    """What one skill is embedded as: its name and the description written for matching."""
    return f"{skill.name}: {skill.description}"


def _fingerprint(skills: Sequence[SkillDocument]) -> bytes:
    """A stable digest of the ``(name, description)`` set (order-independent by construction).

    ``blake2b`` rather than the built-in ``hash()``: the latter is salted per process, and a
    fingerprint that changes on every restart would re-embed the whole library at every boot.
    """
    digest = hashlib.blake2b(digest_size=16)
    for skill in sorted(skills, key=lambda item: item.name):
        digest.update(skill.name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(skill.description.encode("utf-8"))
        digest.update(b"\x00")
    return digest.digest()
