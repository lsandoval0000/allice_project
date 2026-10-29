"""Node 3.1 — description matching: route a turn to a skill, or fall through to the model.

Two halves, and both matter:

* **The index** (unit half): a deterministic fake embedder hands out rows the test controls, so
  "cosine 0.62" and "cosine 0.40" are facts rather than hopes. The rebuild is proven to be skipped
  while the ``(name, description)`` set is unchanged and while the embedder is cold, and a query is
  never embedded when there is nothing to compare it with.
* **The wiring** (app half): ``create_app`` builds the index over the memory service's embedder and
  hands the chat agent a router. A matched turn answers ``reply.delta`` + ``reply.done`` under the
  **turn** id and starts a run that announces ``task.started`` under the **runner's** id; a miss
  reaches the fake model; a quarantined match is refused before anything starts.

Nothing real is embedded and no model is contacted: the embedder is a table of vectors and the
"model" is PydanticAI's ``FunctionModel``. The runner runs for real, with a sandbox that starts no
process and answers ``ok`` immediately — the point here is routing, not execution (node 2.2 owns
that proof).
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.control.audit import AuditLog
from allice_core.control.gate import Gate
from allice_core.control.registry import Registry
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_MOOD,
    REPLY_START,
    TASK_DONE,
    TASK_STARTED,
    Event,
)
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.memory.db import MemoryStore
from allice_core.memory.embedder import EMBEDDING_DIM, FloatMatrix, as_batch
from allice_core.memory.service import MemoryService
from allice_core.skills.library import SkillEntry, SkillLibrary
from allice_core.skills.loader import SKILL_FILE_NAME, Skill
from allice_core.skills.matcher import MATCH_THRESHOLD, SkillIndex
from allice_core.skills.runner import _QUARANTINED_DETAIL, SkillRunner
from allice_core.skills.sandbox import Dispatcher, SandboxResult
from allice_core.skills.trust import TrustLevel, TrustStore

# --------------------------------------------------------------------------- the fake embedder

#: A unit row whose cosine with :data:`AXIS` is 1.0, in the store's 384-d space.
AXIS: Sequence[float] = [1.0] + [0.0] * (EMBEDDING_DIM - 1)


def _row(cosine: float) -> list[float]:
    """A unit row whose cosine with :data:`AXIS` is exactly ``cosine``.

    The second axis carries the remainder, so every row is unit length and the dot product with
    :data:`AXIS` is the number the test asked for.
    """
    return [cosine, math.sqrt(max(0.0, 1.0 - cosine * cosine))] + [0.0] * (EMBEDDING_DIM - 2)


class FakeEmbedder:
    """A table of vectors: no model file, no network, and the cosine the test asked for.

    An unlisted text lands on the row **opposite** :data:`AXIS`, which is what makes "an unrelated
    query" a miss rather than an accident of the hash function (a merely orthogonal row would sit at
    0.78 from a row at 0.62, i.e. inside the threshold by accident). Embedding while ``ready`` is
    false is an assertion failure, not a silent answer: the index skips it entirely.

    ``texts`` is every string handed to :meth:`embed`, in order — the rebuild tests read it to prove
    that nothing was embedded.
    """

    def __init__(
        self, vectors: Mapping[str, Sequence[float]] | None = None, *, ready: bool = True
    ) -> None:
        self._vectors = dict(vectors or {})
        self._ready = ready
        self.texts: list[str] = []

    @property
    def dimension(self) -> int:
        return EMBEDDING_DIM

    @property
    def ready(self) -> bool:
        return self._ready

    def warm(self) -> None:
        """Pretend the boot warm-up finished."""
        self._ready = True

    def embed(self, texts: Sequence[str]) -> FloatMatrix:
        items = list(texts)
        self.texts.extend(items)
        assert self._ready, "the index embedded a text while the embedder was not ready"
        return as_batch([self._vectors.get(text, _row(-1.0)) for text in items])


def _entry(name: str, description: str, *, trust: TrustLevel = "draft") -> SkillEntry:
    """One library row, in the shape the index is handed in production."""
    return SkillEntry(
        name=name,
        description=description,
        trust=trust,
        capabilities=(),
        last_run_at=None,
        success_count=0,
        fail_count=0,
        entry=None,
        path=f"C:\\skills\\{name}",
    )


# --------------------------------------------------------------------------- the index (unit)

DOC = "note-writer: Save a note into Notepad."
NOTE = _entry("note-writer", "Save a note into Notepad.")
OTHER = _entry("window-reader", "Read the text of a window.")


def _index(
    vectors: Mapping[str, Sequence[float]] | None = None, *, ready: bool = True
) -> tuple[SkillIndex, FakeEmbedder]:
    embedder = FakeEmbedder(vectors, ready=ready)
    return SkillIndex(embedder), embedder


def test_a_query_above_the_threshold_matches_the_closest_skill() -> None:
    index, _ = _index({DOC: AXIS, "write this down for me": _row(0.62)})
    index.rebuild((NOTE, OTHER))

    match = index.match("write this down for me")

    assert match is not None
    assert match.name == "note-writer"
    assert match.description == "Save a note into Notepad."
    assert match.score == pytest.approx(0.62)


def test_a_query_below_the_threshold_is_a_miss() -> None:
    index, _ = _index({DOC: AXIS, "sounds lovely": _row(0.40)})
    index.rebuild((NOTE,))

    assert index.match("sounds lovely") is None


def test_the_threshold_is_the_documented_provisional_value() -> None:
    assert MATCH_THRESHOLD == 0.55


def test_the_indexed_text_is_the_name_and_the_description() -> None:
    index, embedder = _index()
    index.rebuild((NOTE,))

    assert embedder.texts == [DOC]


def test_rebuild_is_skipped_while_the_library_is_unchanged() -> None:
    index, embedder = _index()
    assert index.rebuild((NOTE, OTHER)) is True
    embedded = len(embedder.texts)

    assert index.rebuild((OTHER, NOTE)) is False  # same set, different order
    assert len(embedder.texts) == embedded


def test_an_edited_description_forces_a_rebuild() -> None:
    index, embedder = _index()
    index.rebuild((NOTE,))
    edited = _entry("note-writer", "Write the user's note somewhere.", trust="draft")

    assert index.rebuild((edited,)) is True
    assert embedder.texts[-1] == "note-writer: Write the user's note somewhere."


def test_the_fingerprint_follows_a_skill_being_added_or_removed() -> None:
    index, _ = _index()
    index.rebuild((NOTE,))

    assert index.rebuild((NOTE, OTHER)) is True
    assert index.size == 2
    assert index.rebuild((NOTE,)) is True
    assert index.size == 1


def test_rebuild_is_skipped_while_the_embedder_is_not_ready() -> None:
    index, embedder = _index({DOC: AXIS}, ready=False)

    assert index.rebuild((NOTE,)) is False
    assert embedder.texts == []
    assert "not loaded" in str(index.detail)
    assert index.match("save my note") is None

    embedder.warm()

    assert index.rebuild((NOTE,)) is True
    assert index.detail is None
    assert index.size == 1


def test_a_blank_query_never_embeds() -> None:
    index, embedder = _index({DOC: AXIS})
    index.rebuild((NOTE,))
    embedded = len(embedder.texts)

    assert index.match("   \n\t ") is None
    assert len(embedder.texts) == embedded


def test_matching_before_any_rebuild_is_a_miss_with_a_reason() -> None:
    index, embedder = _index({DOC: AXIS})

    assert index.ready is False
    assert index.match("save my note") is None
    assert index.detail == "no installed skill is indexed yet"
    assert embedder.texts == []


def test_an_empty_library_is_an_empty_index_and_never_embeds() -> None:
    index, embedder = _index()

    assert index.rebuild(()) is False
    assert index.size == 0
    assert index.match("save my note") is None
    assert embedder.texts == []


# --------------------------------------------------------------------- SkillLibrary.get (b)


@pytest.fixture()
def library(tmp_path: Path) -> Iterator[SkillLibrary]:
    """A real library over a temporary folder and trust table (never ``%APPDATA%``)."""
    store = MemoryStore.open(tmp_path / "allice.db")
    root = tmp_path / "skills"
    root.mkdir()
    written = root / "note-writer"
    written.mkdir()
    (written / SKILL_FILE_NAME).write_text(
        "---\nname: note-writer\ndescription: Save a note into Notepad.\ntrust: draft\n"
        "---\nSave the note.\n",
        encoding="utf-8",
    )
    try:
        yield SkillLibrary(root, TrustStore(store))
    finally:
        store.close()


def test_get_resolves_a_scanned_skill_by_name(library: SkillLibrary) -> None:
    skill = library.get("note-writer")

    assert skill is not None
    assert skill.name == "note-writer"
    assert skill.description == "Save a note into Notepad."


def test_get_answers_none_for_a_name_that_is_not_a_folder(library: SkillLibrary) -> None:
    assert library.get("ghost") is None


def test_get_reads_the_same_folder_as_list(library: SkillLibrary) -> None:
    listed = [entry.name for entry in library.list()]

    assert listed == ["note-writer"]
    assert [skill.name for skill in library.skills()] == listed


# ------------------------------------------------------------------ app wiring (d, e, f)


@dataclass
class Harness:
    """One app wired exactly as production does, with the two expensive seams faked."""

    app: FastAPI
    bus: EventBus
    runner: SkillRunner
    library: SkillLibrary
    root: Path
    sandbox: NoopSandbox
    model_calls: list[str]
    embedder: FakeEmbedder


class NoopSandbox:
    """The sandbox seam without a process: answers ``ok`` at once, runs nothing."""

    def __init__(self) -> None:
        self.started: list[str] = []

    async def run(
        self,
        skill: Skill,
        *,
        allowed_tools: Collection[str],
        dispatch: Dispatcher,
        timeout_s: float | None = None,
        workspace: Path | None = None,
        allowed_paths: Collection[Path] = (),
    ) -> SandboxResult:
        self.started.append(skill.name)
        return SandboxResult(
            status="ok",
            reason="",
            exit_code=0,
            pid=None,
            executable="",
            interpreter_pid=None,
            timed_out=False,
            quarantine_recommended=False,
            tree_kill=True,
            duration_ms=0.0,
            calls=(),
            stderr_tail="",
        )


def _scripted(chunks: Sequence[str]) -> Model:
    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
        for chunk in chunks:
            yield chunk

    return FunctionModel(stream_function=stream)


def _write_skill(root: Path, name: str, description: str, *, trust: str = "trusted") -> None:
    folder = root / name
    (folder / "scripts").mkdir(parents=True)
    (folder / "scripts" / "main.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
    (folder / SKILL_FILE_NAME).write_text(
        f"---\nname: {name}\ndescription: {description}\ntrust: {trust}\n"
        "entry: scripts/main.py\n---\nSave the note.\n",
        encoding="utf-8",
    )


def _harness(
    tmp_path: Path,
    embedder: FakeEmbedder,
    *,
    description: str = "Save a note into Notepad.",
    trust: str = "trusted",
    name: str = "note-writer",
) -> Harness:
    """The production wiring, with the embedder faked and the sandbox an answered stub."""
    root = tmp_path / "skills"
    root.mkdir(parents=True)
    _write_skill(root, name, description, trust=trust)
    store = MemoryStore.open(tmp_path / "allice.db")
    ladder = TrustStore(store)
    library = SkillLibrary(root, ladder)
    bus = EventBus()
    sandbox = NoopSandbox()
    runner = SkillRunner(
        library,
        ladder,
        Gate(Settings),
        Registry(),
        AuditLog(tmp_path / "audit.jsonl"),
        bus,
        Settings,
        sandbox=sandbox,
    )
    model_calls: list[str] = []
    routed = RoutedModel(
        info=ModelInfo(id="glm-5.3-flash", modality="text", endpoint_style="openai-completions"),
        model=_scripted(["Hola desde el modelo. ", "[mood:neutral:0.1]"]),
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )

    def provide(modality: str) -> RoutedModel:
        model_calls.append(modality)
        return routed

    app = create_app(
        settings_provider=Settings,
        model_provider=provide,
        bus=bus,
        memory=MemoryService(None, embedder),
        skills=library,
        skill_runner=runner,
        enable_voice=False,
    )
    return Harness(
        app=app,
        bus=bus,
        runner=runner,
        library=library,
        root=root,
        sandbox=sandbox,
        model_calls=model_calls,
        embedder=embedder,
    )


async def _collect(
    queue: asyncio.Queue[Event], until: str, timeout: float = 10.0
) -> list[Event]:
    """Every event up to and including the first ``until`` (a bounded wait: a hang is a failure)."""
    events: list[Event] = []
    while True:
        event = await asyncio.wait_for(queue.get(), timeout=timeout)
        events.append(event)
        if event.name == until:
            return events


def _drain(queue: asyncio.Queue[Event]) -> list[Event]:
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


async def _turn(
    client: AsyncClient, harness: Harness, message: str, *, until: str = REPLY_DONE
) -> tuple[str, list[Event]]:
    """POST one turn, then read everything it caused (the run's events included)."""
    with harness.bus.subscribe() as queue:
        response = await client.post("/chat", json={"message": message})
        assert response.status_code == 200
        turn_id = response.json()["turnId"]
        events = await _collect(queue, until)
        await harness.runner.wait()
        await asyncio.sleep(0)
        events.extend(_drain(queue))
    return turn_id, events


async def test_a_matched_turn_answers_and_starts_the_skill_on_two_ids(tmp_path: Path) -> None:
    embedder = FakeEmbedder({DOC: AXIS, "write this down for me": _row(0.62)})
    harness = _harness(tmp_path, embedder)
    transport = ASGITransport(app=harness.app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        turn_id, events = await _turn(client, harness, "write this down for me")

    names = [event.name for event in events]
    deltas = [event for event in events if event.name == REPLY_DELTA]
    done = [event for event in events if event.name == REPLY_DONE]
    started = [event for event in events if event.name == TASK_STARTED]

    # The bubble: exactly one line, on the turn id, then done. No model answered, so no reply.start.
    assert REPLY_START not in names
    assert len(deltas) == 1 and deltas[0].payload["turnId"] == turn_id
    assert "note-writer" in str(deltas[0].payload["text"])
    assert "task panel" in str(deltas[0].payload["text"])
    assert [event.payload["turnId"] for event in done] == [turn_id]

    # The run: the runner's own id, announced by the runner (two ids, one turn).
    assert len(started) == 1
    assert str(started[0].payload["taskId"]).startswith("skill-note-writer-")
    assert "note-writer" in str(started[0].payload["text"])
    assert TASK_DONE in names

    assert harness.sandbox.started == ["note-writer"]
    assert harness.model_calls == []


async def test_an_unrelated_query_falls_through_to_the_model(tmp_path: Path) -> None:
    embedder = FakeEmbedder({DOC: AXIS, "tell me a joke": _row(0.10)})
    harness = _harness(tmp_path, embedder)
    transport = ASGITransport(app=harness.app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        _turn_id, events = await _turn(
            client, harness, "tell me a joke", until=REPLY_MOOD
        )

    deltas = "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
    assert deltas == "Hola desde el modelo. "
    assert REPLY_START in [event.name for event in events]
    assert harness.model_calls == ["chat"]
    assert harness.sandbox.started == []


async def test_a_cold_embedder_leaves_the_turn_exactly_as_it_was(tmp_path: Path) -> None:
    embedder = FakeEmbedder({DOC: AXIS, "write this down for me": _row(0.99)}, ready=False)
    harness = _harness(tmp_path, embedder)
    transport = ASGITransport(app=harness.app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        _turn_id, events = await _turn(client, harness, "write this down for me", until=REPLY_MOOD)

    deltas = "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
    assert deltas == "Hola desde el modelo. "
    assert harness.model_calls == ["chat"]
    assert harness.sandbox.started == []
    assert embedder.texts == []


async def test_a_quarantined_match_is_refused_before_anything_starts(tmp_path: Path) -> None:
    embedder = FakeEmbedder({DOC: AXIS, "write this down for me": _row(0.62)})
    harness = _harness(tmp_path, embedder, trust="quarantined")
    transport = ASGITransport(app=harness.app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        _turn_id, events = await _turn(client, harness, "write this down for me")

    deltas = "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)
    assert deltas == _QUARANTINED_DETAIL.format(name="note-writer")
    assert TASK_STARTED not in [event.name for event in events]
    assert harness.sandbox.started == []
    assert harness.model_calls == []


async def test_the_index_rebuilds_when_the_skill_set_changes(tmp_path: Path) -> None:
    embedder = FakeEmbedder(
        {
            DOC: AXIS,
            "window-reader: Read a window.": _row(0.62),
            "write this down for me": _row(0.62),
        }
    )
    harness = _harness(tmp_path, embedder)
    transport = ASGITransport(app=harness.app)

    async with AsyncClient(transport=transport, base_url="http://sidecar.test") as client:
        _first, first_events = await _turn(client, harness, "write this down for me")
        # A skill the index has never seen, whose description is an exact match for the query. The
        # same turn now has to route to it: the per-turn rebuild is what notices the new folder.
        _write_skill(harness.root, "window-reader", "Read a window.")
        _second, second_events = await _turn(client, harness, "write this down for me")

    def routed(events: Sequence[Event]) -> str:
        started = [event for event in events if event.name == TASK_STARTED]
        assert len(started) == 1, [event.name for event in events]
        return str(started[0].payload["taskId"])

    assert routed(first_events).startswith("skill-note-writer-")
    assert routed(second_events).startswith("skill-window-reader-")
