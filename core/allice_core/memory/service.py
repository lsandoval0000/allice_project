"""``MemoryService``: the one collaborator the chat agent and the HTTP surface talk to.

It owns three things the rest of the sidecar must not know about:

* **The store and the embedder.** Both are created here (or injected) so the app has a single
  object to hand to :class:`~allice_core.agent.ChatAgent` and to the ``/memory/*`` routes.
* **The recording seam.** The agent calls :meth:`record_user` before the model call and
  :meth:`record_assistant` from its ``finally``. Both are synchronous on purpose: the ``finally``
  of a turn may already be cancelled, so it must not await anything. They also never raise —
  memory is a collaborator, not a dependency, and a broken database must not turn a reply into
  an error bubble.
* **The bounded scheduler.** Extraction runs *after* ``reply.done``, one turn at a time
  (``Semaphore(1)``), at most :data:`MAX_PENDING_EXTRACTIONS` queued,
  :data:`EXTRACT_TIMEOUT_SECONDS` per attempt with one retry, and a
  :data:`EXTRACT_COOLDOWN_SECONDS` pause after a failure. A
  fifth turn while four are pending is dropped and counted — never queued without bound. Every
  failure is one log line; nothing here can reach the user.

Extraction is scheduled only for a turn that ended ``ok``: a cancelled or failed turn recorded
what the user actually saw, which is worth keeping as a message but is not a source of facts.

``enabled`` gates extraction and retrieval, not recording: the agent's seam records a turn
whenever it has a collaborator at all (node 2), and the app decides whether that collaborator
exists. With the setting off, ``create_app`` builds no service and nothing is written.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from allice_core.memory import retriever
from allice_core.memory.db import (
    Counts,
    Episode,
    Fact,
    MemoryStore,
    MemoryUnavailable,
    MessageModality,
    MessageStatus,
    ResetReport,
)
from allice_core.memory.embedder import EMBEDDING_MODEL, Embedder, FastEmbedder
from allice_core.memory.episodes import SummaryCandidate
from allice_core.memory.extractor import (
    EPISODE_BATCH,
    EPISODE_MESSAGE_LIMIT,
    MAX_FACT_CHARS,
    MAX_KNOWN_FACTS,
    EpisodeTranscript,
    ExtractTurn,
    MemoryOps,
    TurnSnapshot,
    apply_ops,
    apply_summaries,
)

__all__ = [
    "EXTRACT_COOLDOWN_SECONDS",
    "EXTRACT_RETRY_DELAY_SECONDS",
    "EXTRACT_TIMEOUT_SECONDS",
    "MAX_PENDING_EXTRACTIONS",
    "MemoryInvalid",
    "MemorySearchResult",
    "MemoryService",
    "MemoryStatus",
]

logger = logging.getLogger(__name__)

#: One attempt's budget. A utility model that needs longer than this is not worth the wait.
EXTRACT_TIMEOUT_SECONDS: Final = 20.0

#: One retry, after this pause: a transient gateway hiccup is worth a second ask, a third is not.
EXTRACT_RETRY_DELAY_SECONDS: Final = 2.0

#: After a failure nothing is extracted for this long. Stops a broken utility slot from costing
#: one failing request per turn forever.
EXTRACT_COOLDOWN_SECONDS: Final = 60.0

#: How many turns may wait for extraction. Beyond this the turn is dropped (and counted): the
#: alternative is an unbounded queue growing while the model is slow.
MAX_PENDING_EXTRACTIONS: Final = 4


@dataclass(frozen=True, slots=True)
class MemoryStatus:
    """What ``GET /memory/status`` reports: the counts the Memory tab draws."""

    available: bool
    enabled: bool
    detail: str | None = None
    facts: int = 0
    episodes: int = 0
    messages: int = 0
    embedded: bool = False
    model: str = EMBEDDING_MODEL
    extractor: bool = False
    pending: int = 0
    dropped: int = 0
    failed: int = 0


@dataclass(frozen=True, slots=True)
class MemorySearchResult:
    """One search: matching facts and the episodes whose text mentions the query."""

    query: str
    facts: Sequence[Fact] = ()
    episodes: Sequence[Episode] = ()


@dataclass(slots=True)
class _Schedule:
    """Mutable bookkeeping for the scheduler (kept off the public surface)."""

    pending: set[asyncio.Task[None]] = field(default_factory=set)
    dropped: int = 0
    failed: int = 0
    cooldown_until: float = 0.0


class MemoryInvalid(ValueError):
    """A request that is well-formed JSON but not a usable value (empty fact text)."""


class MemoryService:
    """Memory as one object: recording, retrieval, extraction and the tab's queries."""

    def __init__(
        self,
        store: MemoryStore | None,
        embedder: Embedder,
        *,
        enabled: bool = True,
        extractor: ExtractTurn | None = None,
        detail: str | None = None,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._enabled = enabled
        self._extractor = extractor
        self._detail = detail
        # One slot: extraction is single-flight so a slow model cannot pile concurrent calls.
        self._sem = asyncio.Semaphore(1)
        self._schedule = _Schedule()

    # ------------------------------------------------------------------ construction

    @classmethod
    def open(
        cls,
        path: Path | None = None,
        *,
        enabled: bool = True,
        extractor: ExtractTurn | None = None,
        embedder: Embedder | None = None,
    ) -> MemoryService:
        """Open the database and wrap it.

        An unopenable database degrades to ``available: false`` instead of raising: memory is a
        feature of the app, so a corrupt or locked file must not keep the sidecar — and with it
        chat and voice — from starting at all.
        """
        active_embedder = embedder if embedder is not None else FastEmbedder()
        try:
            store = MemoryStore.open(path)
        except MemoryUnavailable as exc:
            logger.warning("memory is unavailable: %s", exc)
            return cls(None, active_embedder, enabled=enabled, extractor=extractor, detail=str(exc))
        except Exception as exc:  # a corrupt file, a locked one, a failed migration
            logger.warning("the memory database could not be opened: %s", exc)
            return cls(
                None,
                active_embedder,
                enabled=enabled,
                extractor=extractor,
                detail=f"the memory database could not be opened: {exc}",
            )
        return cls(store, active_embedder, enabled=enabled, extractor=extractor)

    # ------------------------------------------------------------------ properties

    @property
    def enabled(self) -> bool:
        """Whether extraction and retrieval run (recording is the agent's call, not this flag)."""
        return self._enabled

    @property
    def available(self) -> bool:
        """True when the database is open and usable."""
        return self._store is not None

    @property
    def detail(self) -> str | None:
        """Why memory is unavailable, when it is."""
        return self._detail

    @property
    def store(self) -> MemoryStore | None:
        """The open store, for tests and tooling; ``None`` when memory is unavailable."""
        return self._store

    @property
    def embedder(self) -> Embedder:
        """The embedding backend (already loaded, or cold until the warm-up runs)."""
        return self._embedder

    @property
    def pending_extractions(self) -> int:
        """Turns currently queued or running."""
        return len(self._schedule.pending)

    @property
    def dropped_extractions(self) -> int:
        """Turns dropped because :data:`MAX_PENDING_EXTRACTIONS` were already pending."""
        return self._schedule.dropped

    @property
    def failed_extractions(self) -> int:
        """Extraction runs that produced nothing after their retry."""
        return self._schedule.failed

    # ------------------------------------------------------------------ TurnMemory seam

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        """Persist the user's message; returns its ``messages.id`` (``0`` on failure)."""
        store = self._store
        if store is None:
            return 0
        try:
            return store.add_message(turn_id, "user", text, modality=_modality(modality))
        except Exception as exc:  # a collaborator never breaks the turn
            logger.warning("memory: user row for turn %s not recorded: %s", turn_id, exc)
            return 0

    def record_assistant(
        self,
        turn_id: str,
        text: str,
        *,
        modality: str,
        status: str,
        mood: str | None,
    ) -> None:
        """Persist the assistant row, then schedule extraction for a turn that ended ``ok``."""
        store = self._store
        if store is None:
            return
        try:
            store.add_message(
                turn_id,
                "assistant",
                text,
                modality=_modality(modality),
                status=_status(status),
                mood=mood,
            )
        except Exception as exc:
            logger.warning("memory: assistant row for turn %s not recorded: %s", turn_id, exc)
            return
        if not self._enabled or status != "ok" or self._extractor is None:
            return
        self.schedule_extraction(self._snapshot(store, turn_id, text, modality))

    def context_block(self, query: str) -> str:
        """The facts worth injecting into this turn; ``""`` when memory is off, empty or unhappy."""
        store = self._store
        if store is None or not self._enabled:
            return ""
        return retriever.context_block(store, self._embedder, query)

    # ------------------------------------------------------------------ scheduling

    def schedule_extraction(self, turn: TurnSnapshot) -> None:
        """Queue one turn for extraction, or drop it when the queue is full.

        Called from the turn's ``finally`` — after ``reply.done`` has been published — so this
        must return immediately and must never raise. A dropped turn is counted, not retried:
        the next turn carries the same conversation forward anyway.
        """
        if not self._enabled or self._extractor is None or self._store is None:
            return
        if self._cooling_down():
            return
        if len(self._schedule.pending) >= MAX_PENDING_EXTRACTIONS:
            self._schedule.dropped += 1
            logger.debug("memory: extraction dropped for turn %s (queue full)", turn.turn_id)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # a synchronous caller (tests, tooling): nothing to schedule onto
            logger.debug("memory: no event loop, extraction skipped for turn %s", turn.turn_id)
            return
        task = loop.create_task(self._extract(turn), name=f"memory-extract-{turn.turn_id}")
        self._schedule.pending.add(task)
        task.add_done_callback(self._schedule.pending.discard)

    async def _extract(self, turn: TurnSnapshot) -> None:
        """One extraction: at most two attempts, then a cooldown and a single log line."""
        extractor = self._extractor
        store = self._store
        if extractor is None or store is None:
            return
        async with self._sem:
            ops = await self._ask(extractor, turn)
            if ops is None:
                return
            try:
                outcome = await asyncio.to_thread(
                    apply_ops, store, self._embedder, ops, turn
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._schedule.failed += 1
                self._cool_down()
                logger.warning(
                    "memory: operations for turn %s were rejected (%s); nothing was written",
                    turn.turn_id,
                    exc,
                )
                return
            if outcome.total:
                logger.debug(
                    "memory: turn %s added %d, updated %d, forgot %d",
                    turn.turn_id,
                    outcome.added,
                    outcome.updated,
                    outcome.forgotten,
                )
            await self._summarise(extractor, store)

    async def _ask(self, extractor: ExtractTurn, turn: TurnSnapshot) -> MemoryOps | None:
        """Ask the extractor, with one retry; ``None`` means "give up and cool down"."""
        detail = "unknown error"
        for attempt in (1, 2):
            try:
                return await asyncio.wait_for(
                    extractor.extract(turn), EXTRACT_TIMEOUT_SECONDS
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                if attempt == 1:
                    await asyncio.sleep(EXTRACT_RETRY_DELAY_SECONDS)
        self._schedule.failed += 1
        self._cool_down()
        logger.warning(
            "memory: extraction failed for turn %s (%s); paused for %d s",
            turn.turn_id,
            detail,
            int(EXTRACT_COOLDOWN_SECONDS),
        )
        return None

    async def _summarise(self, extractor: ExtractTurn, store: MemoryStore) -> None:
        """Give closed episodes a one-line summary (opportunistic; a failure is only logged)."""
        try:
            candidates = await asyncio.to_thread(store.summary_candidates, limit=EPISODE_BATCH)
            if not candidates:
                return
            transcripts = await asyncio.to_thread(_transcripts, store, candidates)
            digest = await asyncio.wait_for(
                extractor.summarise(transcripts), EXTRACT_TIMEOUT_SECONDS
            )
            await asyncio.to_thread(apply_summaries, store, digest, transcripts)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("memory: episode summary failed (%s); the next turn retries", exc)

    def _snapshot(
        self,
        store: MemoryStore,
        turn_id: str,
        assistant_text: str,
        modality: str,
    ) -> TurnSnapshot:
        """The turn as extraction sees it, built from the rows that were just written.

        Provenance comes from the database rather than from bookkeeping here: ``messages.id`` is
        the only thing a fact's ``source_msg_ids`` may name, so reading it back is exact.
        """
        rows = store.messages(turn_id=turn_id)
        user_text = next((row.text for row in rows if row.role == "user"), "")
        facts = store.facts()
        return TurnSnapshot(
            turn_id=turn_id,
            user_text=user_text,
            assistant_text=assistant_text,
            modality=modality,
            message_ids=tuple(row.id for row in rows),
            # The newest facts, which are the ones an update is most likely to target. A semantic
            # pre-filter would have to embed here — inside the turn's `finally`, where a cold
            # model must never be touched.
            known_facts=tuple(facts[-MAX_KNOWN_FACTS:]),
        )

    def _cooling_down(self) -> bool:
        return time.monotonic() < self._schedule.cooldown_until

    def _cool_down(self) -> None:
        self._schedule.cooldown_until = time.monotonic() + EXTRACT_COOLDOWN_SECONDS

    # ------------------------------------------------------------------ warm-up / shutdown

    def warmup(self) -> bool:
        """Load the embedding model now (blocking; the lifespan runs it in a worker thread).

        Returns:
            Whether the embedder is ready. A failure — no model file, no network for the first
            download — is logged and only means "no retrieval yet": chat must keep working, so
            this never raises.
        """
        reload = getattr(self._embedder, "warmup", None)
        if not callable(reload):
            return self._embedder.ready
        try:
            return bool(reload())
        except Exception as exc:
            logger.warning("memory: the embedding model could not be warmed (%s)", exc)
            return False

    async def aclose(self) -> None:
        """Cancel queued extractions (lifespan shutdown). Idempotent."""
        pending = tuple(self._schedule.pending)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._schedule.pending.clear()

    def close(self) -> None:
        """Cancel nothing (that needs the loop) and close the database."""
        if self._store is not None:
            self._store.close()
            self._store = None

    # ------------------------------------------------------------------ HTTP surface

    def status(self) -> MemoryStatus:
        """The counts and flags the Memory tab draws."""
        store = self._store
        if store is None:
            return MemoryStatus(
                available=False,
                enabled=self._enabled,
                detail=self._detail or "memory is unavailable",
                pending=self.pending_extractions,
                dropped=self.dropped_extractions,
                failed=self.failed_extractions,
            )
        try:
            counts: Counts = store.counts()
        except Exception as exc:
            logger.warning("memory: could not read the store status (%s)", exc)
            return MemoryStatus(
                available=False,
                enabled=self._enabled,
                detail=f"the memory database could not be read: {exc}",
                pending=self.pending_extractions,
                dropped=self.dropped_extractions,
                failed=self.failed_extractions,
            )
        return MemoryStatus(
            available=True,
            enabled=self._enabled,
            facts=counts.facts,
            episodes=counts.episodes,
            messages=counts.messages,
            embedded=self._embedder.ready,
            extractor=self._extractor is not None,
            pending=self.pending_extractions,
            dropped=self.dropped_extractions,
            failed=self.failed_extractions,
        )

    def facts(self, *, limit: int = 100, offset: int = 0) -> list[Fact]:
        """Live facts, newest first, for the tab's list."""
        payload = list(reversed(self._require_store().facts()))
        return payload[max(0, offset) : max(0, offset) + max(1, limit)]

    def episodes(self, *, limit: int = 50) -> list[Episode]:
        """Episodes, newest first, with their message counts."""
        return list(reversed(self._require_store().episodes()))[: max(1, limit)]

    def find(self, query: str, *, limit: int = 20) -> MemorySearchResult:
        """Search facts and episodes by text (see ``MemoryStore.find_facts``)."""
        store = self._require_store()
        return MemorySearchResult(
            query=query,
            facts=store.find_facts(query, limit=limit),
            episodes=store.find_episodes(query, limit=limit),
        )

    def edit_fact(self, fact_id: int, text: str) -> Fact | None:
        """Rewrite a fact; ``None`` when no live fact has that id (nothing is written)."""
        store = self._require_store()
        clean = " ".join(text.split())[:MAX_FACT_CHARS]
        if not clean:
            raise MemoryInvalid("a fact needs some text")
        vector = self._embedder.embed([clean])[0]
        if not store.update_fact(fact_id, clean, vector):
            return None
        return store.get_fact(fact_id)

    def forget_fact(self, fact_id: int) -> bool:
        """Soft-delete a fact (its vector row goes with it); ``False`` when it was not live."""
        return self._require_store().forget_fact(fact_id)

    def reset(self) -> ResetReport:
        """Erase everything the Memory tab can see."""
        return self._require_store().reset()

    def rebuild_index(self) -> int:
        """Re-embed every live fact (blocking; call it in a worker thread)."""
        return self._require_store().rebuild_index(self._embedder)

    def _require_store(self) -> MemoryStore:
        store = self._store
        if store is None:
            raise MemoryUnavailable(self._detail or "memory is unavailable")
        return store


def _transcripts(
    store: MemoryStore, candidates: Sequence[SummaryCandidate]
) -> list[EpisodeTranscript]:
    """Read the offered episodes into bounded transcripts for the summariser."""
    return [
        EpisodeTranscript(
            id=candidate.id,
            started_at=candidate.started_at,
            ended_at=candidate.ended_at,
            messages=tuple(
                store.episode_messages(candidate.id, limit=EPISODE_MESSAGE_LIMIT)
            ),
        )
        for candidate in candidates
    ]


def _modality(value: str) -> MessageModality:
    return "voice" if value == "voice" else "chat"


def _status(value: str) -> MessageStatus:
    if value == "ok":
        return "ok"
    return "cancelled" if value == "cancelled" else "error"
