"""Node 1.3 (b) — the ``/skills/*`` surface over ``ASGITransport``.

The app is built the way the sidecar builds it — memory injected on the test's own database, so
``create_app`` constructs the library from ``paths.skills_dir()`` inside the isolated data home —
and the assertions are about what a client sees:

* ``GET /skills`` is the documented four-key body, rescanned on every request, and says whether a
  runner was built (``runner: true``), so the tab draws Run Now only where it can work;
* a legal rung is applied and visible on the next ``GET``;
* every illegal transition is a **409 whose body names the pair and says why**, not a silent no-op
  and not a 500 — including ``quarantined → draft``, which comes back only through the re-arm;
* an unknown skill is a 404;
* ``POST /skills/{name}/run`` answers ``{available, detail, taskId, runner}`` and the run's own
  ``task.*`` events land on the bus under that ``taskId`` — the chat panel's contract, not a second
  renderer;
* with no memory database (trust has nowhere to live) or an unreadable one, every route answers
  ``available: false`` with a truthful detail.

``os.startfile`` is replaced by a recorder in the reveal test: the sidecar must hand the shell
exactly the folder it computed, and a test must never open a window. The run test uses a skill with
**no entry script**, so the runner never starts a process: what it measures is the route, the
``taskId`` and the event pair, not the sandbox (which has its own suite).
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

from allice_core import paths
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.control.audit import AuditLog
from allice_core.control.gate import Gate
from allice_core.control.registry import Registry
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import TASK_ERROR, TASK_STARTED, Event
from allice_core.memory import HashingEmbedder, MemoryService, MemoryStore
from allice_core.skills.library import SkillLibrary
from allice_core.skills.loader import SKILL_FILE_NAME
from allice_core.skills.runner import SkillRunner
from allice_core.skills.trust import TrustStore

#: The five routes node 1.3 and 2.2 add, with the verb each one must answer (GET/POST only: the
#: CORS allow-list has no DELETE/PATCH).
SKILL_ROUTES: frozenset[tuple[str, str]] = frozenset(
    {
        ("/skills", "GET"),
        ("/skills/{name}/trust", "POST"),
        ("/skills/{name}/rearm", "POST"),
        ("/skills/reveal", "POST"),
        ("/skills/{name}/run", "POST"),
    }
)

#: The ``skill-<name>-<hex8>`` id the panel keys on.
RUN_TASK_ID = re.compile(r"^skill-(?P<name>[a-z0-9-]+)-(?P<hex>[0-9a-f]{8})$")

#: The keys ``GET /skills`` must carry — no more (the tab draws exactly these).
SKILLS_KEYS = {"available", "detail", "skills", "runner"}

#: The keys one row must carry.
SKILL_KEYS = {
    "name",
    "description",
    "trust",
    "capabilities",
    "lastRunAt",
    "successCount",
    "failCount",
    "entry",
    "path",
    # GR-035 / node 8.2: the dry-run rule's verdict on the proposal that created the skill.
    "dryRunBlocked",
    "blockedReason",
}


def _write(name: str, *, trust: str = "draft", body: str = "Do the thing.") -> Path:
    """Write one skill folder into the (isolated) skills root."""
    folder = paths.skills_dir() / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / SKILL_FILE_NAME).write_text(
        f"---\nname: {name}\ndescription: {name} does one thing.\ntrust: {trust}\n"
        f"---\n{body}\n",
        encoding="utf-8",
    )
    return folder


@pytest.fixture()
def store() -> Iterator[MemoryStore]:
    """The memory database in the test's own data home (``ALLICE_DATA_DIR``)."""
    opened = MemoryStore.open()
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture()
def service(store: MemoryStore) -> MemoryService:
    return MemoryService(store, HashingEmbedder())


def _app(
    memory: MemoryService | None,
    *,
    settings: Settings | None = None,
    skills: SkillLibrary | None = None,
) -> FastAPI:
    document = settings if settings is not None else Settings()
    return create_app(
        settings_provider=lambda: document,
        memory=memory,
        skills=skills,
        enable_voice=False,
    )


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


def _memory_off() -> Settings:
    return Settings.model_validate({"memory": {"enabled": False}})


# ------------------------------------------------------------------ registration


def test_the_five_skills_routes_exist_with_the_planned_verbs(service: MemoryService) -> None:
    app = _app(service)

    registered = {
        (route.path, method)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert registered >= SKILL_ROUTES
    assert {method for _, method in registered} <= {"GET", "POST", "OPTIONS"}


# ------------------------------------------------------------------ the list


async def test_get_skills_returns_the_documented_shape(service: MemoryService) -> None:
    _write("note-writer", trust="reviewed")
    app = _app(service)

    async with _client(app) as client:
        response = await client.get("/skills")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == SKILLS_KEYS
    assert body["available"] is True
    assert body["detail"] is None
    # This app was built from an injected memory service, so the factory also built the runner:
    # the tab can offer Run Now, and the run route below is live.
    assert body["runner"] is True
    assert [skill["name"] for skill in body["skills"]] == ["note-writer"]
    skill = body["skills"][0]
    assert set(skill) == SKILL_KEYS
    assert skill["trust"] == "reviewed"
    assert skill["description"] == "note-writer does one thing."
    assert skill["capabilities"] == []
    assert skill["lastRunAt"] is None
    assert (skill["successCount"], skill["failCount"]) == (0, 0)
    assert skill["entry"] is None
    assert skill["path"] == str((paths.skills_dir() / "note-writer").resolve())


async def test_get_skills_rescans_on_every_request(service: MemoryService) -> None:
    _write("first")
    app = _app(service)

    async with _client(app) as client:
        before = await client.get("/skills")
        _write("second")
        after = await client.get("/skills")

    assert [skill["name"] for skill in before.json()["skills"]] == ["first"]
    assert [skill["name"] for skill in after.json()["skills"]] == ["first", "second"]


async def test_the_level_in_force_is_the_row_not_the_front_matter(
    service: MemoryService,
) -> None:
    _write("grown", trust="reviewed")
    app = _app(service)

    async with _client(app) as client:
        await client.get("/skills")  # seeds the row from the declaration
        promoted = await client.post("/skills/grown/trust", json={"trust": "trusted"})
        listed = await client.get("/skills")

    assert promoted.status_code == 200
    assert promoted.json()["skill"]["trust"] == "trusted"
    assert listed.json()["skills"][0]["trust"] == "trusted"


# ------------------------------------------------------------------ the ladder over HTTP


async def test_a_legal_rung_is_applied_and_visible_on_the_next_get(
    service: MemoryService,
) -> None:
    _write("promoted")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/promoted/trust", json={"trust": "reviewed"})
        listed = await client.get("/skills")

    assert response.status_code == 200
    assert response.json()["available"] is True
    assert response.json()["detail"] is None
    assert response.json()["skill"]["trust"] == "reviewed"
    assert listed.json()["skills"][0]["trust"] == "reviewed"


async def test_an_illegal_transition_is_a_409_that_names_the_pair(
    service: MemoryService,
) -> None:
    _write("skippy")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/skippy/trust", json={"trust": "trusted"})
        unchanged = await client.get("/skills")

    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "may not go from 'draft' to 'trusted'" in detail
    assert "from 'draft' only quarantined, reviewed is allowed" in detail
    # A refused transition writes nothing.
    assert unchanged.json()["skills"][0]["trust"] == "draft"


async def test_quarantined_to_draft_is_refused_by_trust_and_taken_by_rearm(
    service: MemoryService,
) -> None:
    """GR-028 over the wire: the ordinary action cannot lift a quarantine; the re-arm can."""
    _write("burned", trust="reviewed")
    app = _app(service)

    async with _client(app) as client:
        await client.get("/skills")
        quarantined = await client.post("/skills/burned/trust", json={"trust": "quarantined"})
        refused = await client.post("/skills/burned/trust", json={"trust": "draft"})
        rearmed = await client.post("/skills/burned/rearm")
        listed = await client.get("/skills")

    assert quarantined.json()["skill"]["trust"] == "quarantined"
    assert refused.status_code == 409
    assert "may not go from 'quarantined' to 'draft'" in refused.json()["detail"]
    assert "nothing is allowed from 'quarantined'" in refused.json()["detail"]
    assert "explicit re-arm" in refused.json()["detail"]
    assert rearmed.status_code == 200
    assert rearmed.json()["skill"]["trust"] == "draft"
    assert listed.json()["skills"][0]["trust"] == "draft"


async def test_rearm_refuses_a_skill_that_is_not_quarantined(service: MemoryService) -> None:
    _write("healthy", trust="reviewed")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/healthy/rearm")

    assert response.status_code == 409
    assert "may not go from 'reviewed' to 'draft'" in response.json()["detail"]


@pytest.mark.parametrize(
    ("verb", "path"),
    [("trust", "/skills/ghost/trust"), ("rearm", "/skills/ghost/rearm")],
)
async def test_an_unknown_skill_is_a_404(service: MemoryService, verb: str, path: str) -> None:
    app = _app(service)

    async with _client(app) as client:
        response = await client.post(path, json={"trust": "reviewed"} if verb == "trust" else None)

    assert response.status_code == 404
    assert "does not exist" in response.json()["detail"]


async def test_a_word_that_is_not_a_level_is_refused_before_the_ladder(
    service: MemoryService,
) -> None:
    _write("typo")
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/typo/trust", json={"trust": "truested"})

    assert response.status_code == 422


# ------------------------------------------------------------------ reveal


async def test_reveal_opens_the_library_root(
    service: MemoryService, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    app = _app(service)

    async with _client(app) as client:
        response = await client.post("/skills/reveal")

    assert response.status_code == 200
    body = response.json()
    assert body["available"] is True
    assert body["detail"] is None
    assert body["path"] == str(paths.skills_dir())
    assert paths.skills_dir().is_dir()
    assert opened == [str(paths.skills_dir())]


# ------------------------------------------------------------------ running a skill

#: What ``POST /skills/{name}/run`` must answer — no more (the tab reads exactly these).
RUN_KEYS = {"available", "detail", "taskId", "runner"}


def _runner_app(
    store: MemoryStore,
    service: MemoryService,
    bus: EventBus,
    *,
    settings: Settings | None = None,
) -> FastAPI:
    """An app wired with a real runner whose skills carry **no entry script**.

    That is the point: the sandbox's "this skill has no entry script" path returns before any
    process is created, so the route, the ``taskId`` and the event pair are measured without a child
    process and without a capability call. The gate is real but is never asked: the skill is
    ``reviewed`` and the document opts into silent runs.
    """
    document = settings if settings is not None else Settings(skills={"allowTrustedSilent": True})
    trust = TrustStore(store)
    library = SkillLibrary(paths.skills_dir(), trust)
    runner = SkillRunner(
        library,
        trust,
        Gate(lambda: document, audit=AuditLog(paths.data_dir() / "gate-audit.jsonl"), timeout=1.0),
        Registry(),
        AuditLog(paths.data_dir() / "audit.jsonl"),
        bus,
        lambda: document,
    )
    return create_app(
        settings_provider=lambda: document,
        memory=service,
        bus=bus,
        skill_runner=runner,
        enable_voice=False,
    )


async def _next_event(queue: asyncio.Queue[Event]) -> Event:
    """The next bus event, or a failure instead of a hung test."""
    return await asyncio.wait_for(queue.get(), 5.0)


async def test_run_starts_a_run_and_its_events_reach_the_panel(
    store: MemoryStore, service: MemoryService
) -> None:
    """The Run Now contract: an accepted run, its ``taskId``, and the ``task.*`` pair on the bus."""
    _write("note-writer", trust="reviewed")
    bus = EventBus()
    app = _runner_app(store, service, bus)

    with bus.subscribe() as queue:
        async with _client(app) as client:
            response = await client.post("/skills/note-writer/run")

            assert response.status_code == 200
            body = response.json()
            assert set(body) == RUN_KEYS
            assert body["available"] is True
            assert body["detail"] is None
            assert body["runner"] is True
            task_id = body["taskId"]
            assert isinstance(task_id, str)
            assert RUN_TASK_ID.match(task_id) is not None

            started = await _next_event(queue)
            ended = await _next_event(queue)

    assert started.name == TASK_STARTED
    assert set(started.payload) == {"taskId", "text"}
    assert started.payload["taskId"] == task_id
    assert "note-writer" in str(started.payload["text"])
    # No entry script: the run ends with the honest reason, not with a success it did not earn.
    assert ended.name == TASK_ERROR
    assert ended.payload["taskId"] == task_id
    assert "no entry script" in str(ended.payload["detail"])


async def test_run_counts_the_finished_run_in_the_listing(
    store: MemoryStore, service: MemoryService
) -> None:
    """The tab's "Last run … 0 succeeded, 1 failed" comes from the same store the run writes."""
    _write("note-writer", trust="reviewed")
    bus = EventBus()
    app = _runner_app(store, service, bus)

    with bus.subscribe() as queue:
        async with _client(app) as client:
            await client.post("/skills/note-writer/run")
            await _next_event(queue)  # task.started
            await _next_event(queue)  # task.error
            # The counter is written in the run task's `finally`, one turn after the terminal event.
            await asyncio.sleep(0.05)
            listed = await client.get("/skills")

    skill = listed.json()["skills"][0]
    assert skill["failCount"] == 1
    assert skill["successCount"] == 0
    assert skill["lastRunAt"] is not None


async def test_run_of_an_unknown_skill_is_a_404(store: MemoryStore, service: MemoryService) -> None:
    app = _runner_app(store, service, EventBus())

    async with _client(app) as client:
        response = await client.post("/skills/ghost/run")

    assert response.status_code == 404
    assert "does not exist" in response.json()["detail"]


async def test_run_without_a_runner_answers_why_and_starts_nothing(
    store: MemoryStore, service: MemoryService
) -> None:
    """An injected library has no store the factory can see, so no runner exists — say so."""
    _write("note-writer", trust="trusted")
    app = _app(service, skills=SkillLibrary(paths.skills_dir(), TrustStore(store)))

    async with _client(app) as client:
        listed = await client.get("/skills")
        response = await client.post("/skills/note-writer/run")

    assert listed.json()["runner"] is False
    body = response.json()
    assert set(body) == RUN_KEYS
    assert body["available"] is False
    assert body["runner"] is False
    assert body["taskId"] is None
    assert "no skill runner" in body["detail"]


# ------------------------------------------------------------------ degraded answers


async def test_with_no_memory_database_every_route_answers_available_false() -> None:
    """Trust lives in the memory database; with no memory process there is nowhere to keep it."""
    app = _app(None, settings=_memory_off())

    async with _client(app) as client:
        listed = await client.get("/skills")
        trust = await client.post("/skills/anything/trust", json={"trust": "reviewed"})
        rearm = await client.post("/skills/anything/rearm")
        reveal = await client.post("/skills/reveal")

    assert app.state.skills is None
    for response in (listed, trust, rearm, reveal):
        assert response.status_code == 200
        body = response.json()
        assert body["available"] is False
        assert isinstance(body["detail"], str) and body["detail"]
    assert listed.json()["skills"] == []
    assert listed.json()["runner"] is False
    assert trust.json()["skill"] is None
    assert reveal.json()["path"] is None


async def test_an_unreadable_trust_table_degrades_instead_of_a_500(
    service: MemoryService,
) -> None:
    """A closed database is a state the tab draws, not an unhandled exception."""
    broken = MemoryStore.open(paths.data_dir() / "broken.db")
    broken.close()
    app = _app(service, skills=SkillLibrary(paths.skills_dir(), TrustStore(broken)))

    async with _client(app) as client:
        listed = await client.get("/skills")
        trust = await client.post("/skills/anything/trust", json={"trust": "reviewed"})

    assert listed.status_code == 200
    assert listed.json()["available"] is False
    assert "trust table" in listed.json()["detail"]
    assert trust.status_code == 200
    assert trust.json()["available"] is False
    assert "trust table" in trust.json()["detail"]
