"""Node 6(a)-(d): the ``/memory/*`` surface over ``ASGITransport``.

No network and no model: the app is built with the scripted chat model the rest of the suite
uses, and the memory service is a real one on the test's own database with
:class:`HashingEmbedder`. The extractor is a fake, because these tests are about the HTTP
contract and about extraction *not* being in the reply's path.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from pydantic_ai import Agent as RealAgent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core import agent as agent_module
from allice_core import paths
from allice_core.agent import ModelProvider
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import REPLY_DONE, Event
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.memory import HashingEmbedder, MemoryService, MemoryStore
from allice_core.memory.db import SCHEMA_VERSION
from allice_core.memory.extractor import EpisodeDigest, EpisodeTranscript, FactOp, MemoryOps

#: The eight routes node 6 names, with the verb each one must answer.
MEMORY_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("/memory/status", "GET"),
        ("/memory/search", "GET"),
        ("/memory/facts", "GET"),
        ("/memory/episodes", "GET"),
        ("/memory/facts/{fact_id}", "POST"),
        ("/memory/facts/{fact_id}/forget", "POST"),
        ("/memory/reset", "POST"),
        ("/memory/rebuild", "POST"),
    }
)


class StaticExtractor:
    """A scripted extractor: records the call, writes the canned operations."""

    def __init__(self, ops: MemoryOps | None = None, *, delay: float = 0.0) -> None:
        self.ops = ops if ops is not None else MemoryOps()
        self.delay = delay
        self.started = asyncio.Event()
        self.finished: asyncio.Event = asyncio.Event()
        self.attempts = 0

    async def extract(self, turn: object) -> MemoryOps:
        self.attempts += 1
        self.started.set()
        if self.delay:
            await asyncio.sleep(self.delay)
        self.finished.set()
        return self.ops

    async def summarise(self, episodes: Sequence[EpisodeTranscript]) -> EpisodeDigest:
        return EpisodeDigest()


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
def service(store: MemoryStore) -> MemoryService:
    return MemoryService(store, HashingEmbedder(), extractor=StaticExtractor())


def _scripted(chunks: Sequence[str]) -> Model:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _provider(model: Model) -> ModelProvider:
    routed = RoutedModel(
        info=ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )

    def provide(_modality: str) -> RoutedModel:
        return routed

    return provide


def _app(
    memory: MemoryService | None,
    *,
    settings: Settings | None = None,
    bus: EventBus | None = None,
    model: Model | None = None,
) -> FastAPI:
    provider = _provider(model or _scripted(["Vale. [mood:neutral:0.1]"]))
    return create_app(
        settings_provider=(lambda: settings) if settings is not None else Settings,
        model_provider=provider,
        bus=bus,
        memory=memory,
        enable_voice=False,
    )


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


def _memory_off() -> Settings:
    return Settings.model_validate({"memory": {"enabled": False}})


# ------------------------------------------------------------------ registration and CORS


def test_the_eight_memory_routes_exist_with_the_planned_verbs() -> None:
    app = _app(None, settings=_memory_off())
    registered = {
        (route.path, method)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert registered >= MEMORY_ROUTES


def test_no_route_needs_a_verb_outside_the_cors_allow_list() -> None:
    app = _app(None, settings=_memory_off())
    verbs = {
        method
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert verbs <= {"GET", "POST", "OPTIONS"}
    assert "DELETE" not in verbs
    assert "PATCH" not in verbs


async def test_a_mutation_preflight_is_answered_for_the_app_origin(service: MemoryService) -> None:
    app = _app(service)

    async with _client(app) as client:
        preflight = await client.options(
            "/memory/reset",
            headers={
                "Origin": "http://localhost:1420",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )

    assert preflight.status_code == 200
    assert "POST" in preflight.headers["access-control-allow-methods"]
    assert "DELETE" not in preflight.headers["access-control-allow-methods"]


# ------------------------------------------------------------------ degraded answers


async def test_with_memory_off_every_route_answers_available_false() -> None:
    app = _app(None, settings=_memory_off())

    async with _client(app) as client:
        status = await client.get("/memory/status")
        search = await client.get("/memory/search", params={"q": "hola"})
        facts = await client.get("/memory/facts")
        episodes = await client.get("/memory/episodes")
        edit = await client.post("/memory/facts/1", json={"text": "Se llama Luis."})
        forget = await client.post("/memory/facts/1/forget")
        reset = await client.post("/memory/reset", json={"confirm": "FORGET"})
        rebuild = await client.post("/memory/rebuild")

    for response in (status, search, facts, episodes, edit, forget, reset, rebuild):
        assert response.status_code == 200
        body = response.json()
        assert body["available"] is False
        assert isinstance(body["detail"], str) and body["detail"]
    assert app.state.memory is None


async def test_with_an_unopenable_database_every_route_answers_available_false(
    tmp_path: Path,
) -> None:
    """A directory where the database file should be: the store cannot open, nothing raises."""
    broken = MemoryService.open(tmp_path, embedder=HashingEmbedder())
    app = _app(broken)

    async with _client(app) as client:
        status = await client.get("/memory/status")
        search = await client.get("/memory/search", params={"q": "hola"})
        facts = await client.get("/memory/facts")
        episodes = await client.get("/memory/episodes")
        edit = await client.post("/memory/facts/1", json={"text": "Se llama Luis."})
        forget = await client.post("/memory/facts/1/forget")
        reset = await client.post("/memory/reset", json={"confirm": "FORGET"})
        rebuild = await client.post("/memory/rebuild")

    for response in (status, search, facts, episodes, edit, forget, reset, rebuild):
        assert response.status_code == 200
        assert response.json()["available"] is False


# ------------------------------------------------------------------ the roundtrip


async def test_status_reports_the_counts_the_tab_draws(service: MemoryService) -> None:
    embedder = HashingEmbedder()
    assert service.store is not None
    service.store.add_message("turn-1", "user", "Me llamo Luis.")
    service.store.add_fact("Se llama Luis.", embedder.embed(["Se llama Luis."])[0])
    app = _app(service)

    async with _client(app) as client:
        response = await client.get("/memory/status")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is True
    assert body["enabled"] is True
    assert body["facts"] == 1
    assert body["episodes"] == 1
    assert body["messages"] == 1
    assert body["model"] == "BAAI/bge-small-en-v1.5"
    assert body["pendingExtractions"] == 0
    assert body["droppedExtractions"] == 0
    assert body["failedExtractions"] == 0


async def test_search_then_edit_then_forget_then_reset(service: MemoryService) -> None:
    embedder = HashingEmbedder()
    assert service.store is not None
    service.store.add_message("turn-1", "user", "Me llamo Luis y vivo en Madrid.")
    fact_id = service.store.add_fact(
        "Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0]
    )
    app = _app(service)

    async with _client(app) as client:
        found = await client.get("/memory/search", params={"q": "madrid"})
        assert found.status_code == 200
        body = found.json()
        assert body["available"] is True
        assert [fact["text"] for fact in body["facts"]] == ["Vive en Madrid."]
        # The episode is found through the message text, not only through a summary.
        assert len(body["episodes"]) == 1
        assert body["episodes"][0]["messages"] == 1

        edited = await client.post(
            f"/memory/facts/{fact_id}", json={"text": "Vive en Barcelona."}
        )
        assert edited.status_code == 200
        assert edited.json()["fact"]["text"] == "Vive en Barcelona."
        assert edited.json()["fact"]["sourceMsgIds"] == []

        listed = await client.get("/memory/facts")
        assert [fact["text"] for fact in listed.json()["facts"]] == ["Vive en Barcelona."]

        forgotten = await client.post(f"/memory/facts/{fact_id}/forget")
        assert forgotten.status_code == 200
        assert forgotten.json() == {
            "available": True,
            "detail": None,
            "id": fact_id,
            "forgotten": True,
        }

        assert (await client.get("/memory/facts")).json()["facts"] == []
        assert (await client.get("/memory/search", params={"q": "barcelona"})).json()["facts"] == []

        reset = await client.post("/memory/reset", json={"confirm": "FORGET"})
        assert reset.status_code == 200
        assert reset.json()["available"] is True
        # One fact row was erased: the one this test just soft-deleted.
        assert reset.json()["facts"] == 1


async def test_reset_refuses_without_the_typed_confirmation(service: MemoryService) -> None:
    assert service.store is not None
    service.store.add_message("turn-1", "user", "Me llamo Luis.")
    service.store.add_fact("Se llama Luis.", HashingEmbedder().embed(["Se llama Luis."])[0])
    app = _app(service)

    async with _client(app) as client:
        empty = await client.post("/memory/reset", json={})
        wrong = await client.post("/memory/reset", json={"confirm": "forget"})
        confirmed = await client.post("/memory/reset", json={"confirm": "FORGET"})

    assert empty.status_code == 409
    assert wrong.status_code == 409
    assert confirmed.status_code == 200
    # Nothing was erased by the refused calls: the confirmed one saw the rows still there
    # (one message, one episode, one fact).
    assert confirmed.json()["deleted"] == 3
    assert confirmed.json()["facts"] == 1


async def test_reset_empties_every_table_and_keeps_the_schema_version(
    service: MemoryService,
) -> None:
    assert service.store is not None
    embedder = HashingEmbedder()
    service.store.add_message("turn-1", "user", "hola", ts=1_000.0)
    service.store.add_message("turn-2", "user", "hola otra vez", ts=2_801.0)
    service.store.add_fact("Se llama Luis.", embedder.embed(["Se llama Luis."])[0])
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/memory/reset", json={"confirm": "FORGET"})

    assert response.status_code == 200
    assert service.store.messages() == []
    assert service.store.episodes() == []
    assert service.store.facts() == []
    rows = service.store.connection.execute("SELECT COUNT(*) FROM fact_vecs").fetchone()[0]
    assert rows == 0
    version = service.store.connection.execute("PRAGMA user_version").fetchone()[0]
    assert version == SCHEMA_VERSION


async def test_an_unknown_fact_id_is_a_404(service: MemoryService) -> None:
    app = _app(service)

    async with _client(app) as client:
        edited = await client.post("/memory/facts/999", json={"text": "Inventada."})
        forgotten = await client.post("/memory/facts/999/forget")

    assert edited.status_code == 404
    assert forgotten.status_code == 404


async def test_an_empty_fact_text_is_rejected_before_it_reaches_the_database(
    service: MemoryService,
) -> None:
    assert service.store is not None
    fact_id = service.store.add_fact("Vive en Madrid.", HashingEmbedder().embed(["Madrid"])[0])
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(f"/memory/facts/{fact_id}", json={"text": ""})

    assert response.status_code == 422
    assert service.store.get_fact(fact_id).text == "Vive en Madrid."  # type: ignore[union-attr]


async def test_rebuild_brings_the_vector_index_back(service: MemoryService) -> None:
    assert service.store is not None
    embedder = HashingEmbedder()
    for text in ("Vive en Madrid.", "Odia el café."):
        service.store.add_fact(text, embedder.embed([text])[0])
    service.store.connection.execute("DROP TABLE fact_vecs")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/memory/rebuild")

    assert response.status_code == 200
    assert response.json()["facts"] == 2
    assert service.store.search_facts(embedder.embed(["Madrid"])[0], k=1)[0].fact.text == (
        "Vive en Madrid."
    )


async def test_episodes_are_listed_newest_first_with_their_message_counts(
    service: MemoryService,
) -> None:
    assert service.store is not None
    service.store.add_message("turn-1", "user", "hola", ts=1_000.0)
    service.store.add_message("turn-2", "user", "hola otra vez", ts=2_801.0)
    app = _app(service)

    async with _client(app) as client:
        response = await client.get("/memory/episodes")

    body = response.json()
    assert response.status_code == 200
    assert body["available"] is True
    assert body["total"] == 2
    assert [episode["startedAt"] for episode in body["episodes"]] == [2_801.0, 1_000.0]
    assert [episode["messages"] for episode in body["episodes"]] == [1, 1]


# ------------------------------------------------------------------ extraction is never in the way


async def test_post_chat_returns_and_finishes_the_reply_while_extraction_is_still_sleeping(
    store: MemoryStore,
) -> None:
    """Node 4(d): a 5 s extractor must not delay the accept, the reply or ``reply.done``."""
    extractor = StaticExtractor(
        MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]), delay=5.0
    )
    service = MemoryService(store, HashingEmbedder(), extractor=extractor)
    bus = EventBus()
    app = _app(service, bus=bus)

    started = time.monotonic()
    with bus.subscribe() as queue:
        async with _client(app) as client:
            response = await client.post("/chat", json={"message": "Me llamo Luis."})
        accepted = time.monotonic() - started
        events = await _collect(queue, until=REPLY_DONE)
        replied = time.monotonic() - started
        await _settle(app)

    assert response.status_code == 200
    assert accepted < 1.0
    assert [event.name for event in events][-1] == REPLY_DONE
    assert replied < 2.0
    # The extraction started and has not finished yet: the user already has the whole reply.
    for _ in range(100):
        if extractor.started.is_set():
            break
        await asyncio.sleep(0.01)
    assert extractor.started.is_set()
    assert not extractor.finished.is_set()
    await service.aclose()
    assert store.facts() == []


async def test_with_memory_disabled_a_chat_turn_writes_no_rows(db_file: Path) -> None:
    """Nothing is recorded when the app has no memory collaborator at all."""
    app = _app(None, settings=_memory_off())

    async with _client(app) as client:
        response = await client.post("/chat", json={"message": "Me llamo Luis."})
        await _settle(app)

    assert response.status_code == 200
    assert not db_file.exists()


async def test_a_chat_turn_is_sent_the_remembered_fact(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The end-to-end shape of criterion 2: a stored fact reaches the reply's instructions."""
    embedder = HashingEmbedder()
    store.add_fact("Se llama Luis.", embedder.embed(["Se llama Luis."])[0])
    service = MemoryService(store, embedder)
    recorded: list[object] = []

    def spy(model: Any, **kwargs: Any) -> Any:
        recorded.append(kwargs.get("instructions"))
        return RealAgent(model, **kwargs)

    monkeypatch.setattr(agent_module, "Agent", spy)
    app = _app(service)

    async with _client(app) as client:
        await client.post("/chat", json={"message": "¿cómo me llamo?"})
        await _settle(app)

    assert len(recorded) == 1
    assert "Se llama Luis." in str(recorded[0])
    assert "never mention this list" in str(recorded[0])


async def test_the_lifespan_warms_the_embedder(store: MemoryStore) -> None:
    warmed: list[bool] = []

    class CountingEmbedder(HashingEmbedder):
        def warmup(self) -> bool:
            warmed.append(True)
            return True

    app = _app(MemoryService(store, CountingEmbedder()))

    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.05)

    assert warmed == [True]


async def test_a_failing_warmup_does_not_fail_startup(store: MemoryStore) -> None:
    class NoModel(HashingEmbedder):
        def warmup(self) -> bool:
            raise RuntimeError("no model file and no network")

    app = _app(MemoryService(store, NoModel()))

    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.05)

    # Memory merely stays cold: the app started, and chat is unaffected.
    assert app.state.memory.status().available is True


async def test_with_memory_off_the_lifespan_starts_no_warmup() -> None:
    app = _app(None, settings=_memory_off())

    async with app.router.lifespan_context(app):
        await asyncio.sleep(0.01)

    assert app.state.memory is None


async def _collect(
    queue: asyncio.Queue[Event], *, until: str, timeout: float = 5.0
) -> list[Event]:
    events: list[Event] = []

    async def pump() -> None:
        while True:
            event = await queue.get()
            events.append(event)
            if event.name == until:
                return

    await asyncio.wait_for(pump(), timeout=timeout)
    return events


async def _settle(app: FastAPI) -> None:
    """Await the app's in-flight turns so no task outlives the test's event loop."""
    pending: set[asyncio.Task[None]] = app.state.pending_turns
    if pending:
        await asyncio.gather(*tuple(pending), return_exceptions=True)
    await asyncio.sleep(0)
