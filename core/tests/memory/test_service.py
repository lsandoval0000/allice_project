"""Node 4(c)-(f): the scheduler — bounded, single-flight, cooled down, never in the reply's path.

The extractor is a fake on purpose: these tests are about *when* extraction runs and what
happens when it fails, not about what a model says. Nothing here touches the network.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from allice_core import paths
from allice_core.memory import HashingEmbedder, MemoryService, MemoryStore
from allice_core.memory.db import MemoryUnavailable
from allice_core.memory.embedder import Embedder
from allice_core.memory.extractor import (
    EpisodeDigest,
    EpisodeSummary,
    EpisodeTranscript,
    FactOp,
    MemoryOps,
    TurnSnapshot,
)
from allice_core.memory.service import (
    EXTRACT_COOLDOWN_SECONDS,
    MAX_PENDING_EXTRACTIONS,
    MemoryInvalid,
)


class FakeExtractor:
    """A scripted ``ExtractTurn``: no model, no network, counters for the assertions."""

    def __init__(
        self,
        *,
        ops: MemoryOps | None = None,
        failure: BaseException | None = None,
        delay: float = 0.0,
        summarise: bool = False,
        probe: Callable[[], None] | None = None,
    ) -> None:
        self.ops = ops if ops is not None else MemoryOps()
        self.failure = failure
        self.delay = delay
        self.auto_summarise = summarise
        self.probe = probe
        self.attempts = 0
        self.turns: list[TurnSnapshot] = []
        self.summary_calls: list[tuple[EpisodeTranscript, ...]] = []

    async def extract(self, turn: TurnSnapshot) -> MemoryOps:
        self.attempts += 1
        self.turns.append(turn)
        if self.probe is not None:
            self.probe()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.failure is not None:
            raise self.failure
        return self.ops

    async def summarise(self, episodes: Sequence[EpisodeTranscript]) -> EpisodeDigest:
        self.summary_calls.append(tuple(episodes))
        if not self.auto_summarise:
            return EpisodeDigest()
        return EpisodeDigest(
            summaries=[
                EpisodeSummary(episode_id=item.id, summary=f"Resumen {item.id}.")
                for item in episodes
            ]
        )


@pytest.fixture()
def db_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    return tmp_path / "allice.db"


@pytest.fixture()
def store(db_file: Path) -> Iterator[MemoryStore]:
    opened = MemoryStore.open(db_file)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture()
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


def _service(
    store: MemoryStore,
    embedder: Embedder,
    extractor: FakeExtractor | None = None,
    *,
    enabled: bool = True,
) -> MemoryService:
    return MemoryService(store, embedder, enabled=enabled, extractor=extractor)


def _record(
    service: MemoryService,
    *,
    turn_id: str = "turn-1",
    user: str = "Me llamo Luis.",
    assistant: str = "Encantada, Luis.",
    status: str = "ok",
    modality: str = "chat",
) -> None:
    """Drive the agent's seam exactly as ``ChatAgent.run_turn`` does."""
    service.record_user(turn_id, user, modality=modality)
    service.record_assistant(
        turn_id, assistant, modality=modality, status=status, mood="happy"
    )


async def _settle(service: MemoryService, *, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while service.pending_extractions and time.monotonic() < deadline:
        await asyncio.sleep(0.01)


async def test_a_finished_turn_is_extracted_after_its_rows_are_written(
    store: MemoryStore, embedder: Embedder
) -> None:
    seen: list[int] = []
    extractor = FakeExtractor(
        ops=MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]),
        probe=lambda: seen.append(len(store.messages())),
    )
    service = _service(store, embedder, extractor)

    _record(service)
    await _settle(service)

    # Both rows existed before the extractor was asked, so provenance has something to cite.
    assert seen == [2]
    (fact,) = store.facts()
    assert fact.text == "Se llama Luis."
    assert set(fact.source_msg_ids) <= {row.id for row in store.messages()}


async def test_nothing_is_extracted_until_the_assistant_row_exists(
    store: MemoryStore, embedder: Embedder
) -> None:
    extractor = FakeExtractor()
    service = _service(store, embedder, extractor)

    service.record_user("turn-1", "Me llamo Luis.", modality="chat")
    await asyncio.sleep(0)
    assert extractor.attempts == 0

    service.record_assistant(
        "turn-1", "Encantada.", modality="chat", status="ok", mood="happy"
    )
    await _settle(service)

    assert extractor.attempts == 1


async def test_a_cancelled_or_failed_turn_is_recorded_but_not_extracted(
    store: MemoryStore, embedder: Embedder
) -> None:
    extractor = FakeExtractor()
    service = _service(store, embedder, extractor)

    _record(service, turn_id="turn-cancelled", status="cancelled")
    _record(service, turn_id="turn-error", status="error")
    await _settle(service)

    assert len(store.messages()) == 4
    assert extractor.attempts == 0
    assert store.facts() == []


async def test_a_slow_extractor_never_blocks_the_recording_call(
    store: MemoryStore, embedder: Embedder
) -> None:
    """The reply's ``finally`` returns immediately; the 5 s call runs in the background."""
    extractor = FakeExtractor(delay=5.0)
    service = _service(store, embedder, extractor)

    started = time.monotonic()
    _record(service)
    elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert service.pending_extractions == 1
    assert len(store.messages()) == 2
    await service.aclose()


async def test_a_failure_is_retried_once_then_one_log_line_and_a_cooldown(
    store: MemoryStore, embedder: Embedder, caplog: pytest.LogCaptureFixture
) -> None:
    extractor = FakeExtractor(failure=RuntimeError("utility model is unreachable"))
    service = _service(store, embedder, extractor)

    with caplog.at_level(logging.WARNING, logger="allice_core.memory.service"):
        _record(service, turn_id="turn-1")
        await _settle(service)
        # Inside the cooldown nothing is scheduled at all — not even one attempt.
        _record(service, turn_id="turn-2")
        await _settle(service)

    assert extractor.attempts == 2  # one attempt plus the single retry
    assert service.failed_extractions == 1
    assert store.facts() == []
    logged = [record for record in caplog.records if "extraction failed" in record.getMessage()]
    assert len(logged) == 1
    assert str(int(EXTRACT_COOLDOWN_SECONDS)) in logged[0].getMessage()


async def test_at_most_four_turns_are_pending_and_the_rest_are_dropped(
    store: MemoryStore, embedder: Embedder
) -> None:
    extractor = FakeExtractor(delay=5.0)
    service = _service(store, embedder, extractor)
    snapshot = TurnSnapshot(
        turn_id="turn-1",
        user_text="hola",
        assistant_text="hola",
        modality="chat",
        message_ids=(1, 2),
    )

    for index in range(MAX_PENDING_EXTRACTIONS + 2):
        service.schedule_extraction(
            TurnSnapshot(
                turn_id=f"turn-{index}",
                user_text=snapshot.user_text,
                assistant_text=snapshot.assistant_text,
                modality="chat",
                message_ids=snapshot.message_ids,
            )
        )

    assert service.pending_extractions == MAX_PENDING_EXTRACTIONS
    assert service.dropped_extractions == 2
    assert service.status().dropped == 2
    await service.aclose()


def test_scheduling_outside_an_event_loop_is_a_no_op(
    store: MemoryStore, embedder: Embedder
) -> None:
    """A synchronous caller (a CLI, a test) must not make ``create_task`` raise."""
    service = _service(store, embedder, FakeExtractor())

    service.schedule_extraction(
        TurnSnapshot(
            turn_id="turn-1",
            user_text="hola",
            assistant_text="hola",
            modality="chat",
            message_ids=(1, 2),
        )
    )

    assert service.pending_extractions == 0


async def test_a_disabled_service_records_turns_but_neither_extracts_nor_retrieves(
    store: MemoryStore, embedder: Embedder
) -> None:
    extractor = FakeExtractor(ops=MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]))
    service = _service(store, embedder, extractor, enabled=False)

    _record(service)
    await _settle(service)

    assert len(store.messages()) == 2
    assert extractor.attempts == 0
    assert store.facts() == []
    assert service.context_block("¿cómo me llamo?") == ""


async def test_a_closed_episode_gets_its_summary_on_the_next_turn(
    store: MemoryStore, embedder: Embedder
) -> None:
    store.add_message("old-1", "user", "hola", ts=1_000.0)
    store.add_message("old-2", "assistant", "hola", ts=1_000.0 + 1_801.0)  # closes episode 1
    (closed,) = store.summary_candidates()
    extractor = FakeExtractor(summarise=True)
    service = _service(store, embedder, extractor)

    _record(service)
    await _settle(service)

    assert len(extractor.summary_calls) == 1
    assert extractor.summary_calls[0][0].id == closed.id
    assert store.episodes()[0].summary == f"Resumen {closed.id}."


async def test_a_summary_failure_does_not_fail_the_turn_or_cool_extraction_down(
    store: MemoryStore, embedder: Embedder, caplog: pytest.LogCaptureFixture
) -> None:
    class BrokenSummary(FakeExtractor):
        async def summarise(self, episodes: Sequence[EpisodeTranscript]) -> EpisodeDigest:
            raise RuntimeError("summary model unavailable")

    store.add_message("old-1", "user", "hola", ts=1_000.0)
    store.add_message("old-2", "assistant", "hola", ts=2_801.0)
    extractor = BrokenSummary(ops=MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]))
    service = _service(store, embedder, extractor)

    with caplog.at_level(logging.WARNING, logger="allice_core.memory.service"):
        _record(service, turn_id="turn-1")
        await _settle(service)
        _record(service, turn_id="turn-2")
        await _settle(service)

    assert extractor.attempts == 2  # the second turn still extracted: no cooldown
    assert len(store.facts()) == 1 or len(store.facts()) == 2


async def test_an_unopenable_database_degrades_instead_of_raising(
    tmp_path: Path, embedder: Embedder
) -> None:
    service = MemoryService.open(tmp_path, embedder=embedder)  # a directory, not a file

    assert service.available is False
    assert service.detail is not None
    assert service.status().available is False
    assert service.record_user("turn-1", "hola", modality="chat") == 0
    assert service.context_block("hola") == ""
    with pytest.raises(MemoryUnavailable):
        service.find("hola")


async def test_a_corrupt_database_file_degrades_instead_of_failing_boot(
    tmp_path: Path, embedder: Embedder
) -> None:
    """A file that is not SQLite must not keep the sidecar from starting."""
    target = tmp_path / "allice.db"
    target.write_bytes(b"this is not a database")

    service = MemoryService.open(target, embedder=embedder)

    assert service.available is False
    assert service.detail is not None
    assert service.status().available is False
    assert service.context_block("hola") == ""


async def test_the_warmup_never_raises(store: MemoryStore) -> None:
    class NoModel(HashingEmbedder):
        def warmup(self) -> bool:
            raise RuntimeError("no model file and no network")

    service = MemoryService(store, NoModel())

    assert service.warmup() is False


async def test_a_hashing_embedder_is_always_warm(store: MemoryStore, embedder: Embedder) -> None:
    service = MemoryService(store, embedder)

    assert service.warmup() is True
    assert service.status().embedded is True


async def test_the_edit_path_rejects_empty_text(store: MemoryStore, embedder: Embedder) -> None:
    fact_id = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    service = MemoryService(store, embedder)

    with pytest.raises(MemoryInvalid):
        service.edit_fact(fact_id, "   ")

    assert store.get_fact(fact_id) is not None


async def test_editing_re_embeds_and_editing_an_unknown_fact_returns_none(
    store: MemoryStore, embedder: Embedder
) -> None:
    fact_id = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    service = MemoryService(store, embedder)

    edited = service.edit_fact(fact_id, "  Vive en Barcelona.  ")
    missing = service.edit_fact(9_999, "Inventada.")

    assert edited is not None
    assert edited.text == "Vive en Barcelona."
    assert missing is None
    hits = store.search_facts(embedder.embed(["Barcelona"])[0], k=1)
    assert [match.fact.text for match in hits] == ["Vive en Barcelona."]
