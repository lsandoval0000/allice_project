"""SP-8 node 3.1 — one offline journey over the app's own seams.

The journey is **causal**, and each step feeds the next, in this order:

1. a chat turn states a fact; the memory service extracts it (the ``utility`` slot is a fake);
2. the *next* chat turn retrieves that same fact — asserted on the instructions the chat model
   was actually given, not on the HTTP body;
3. a control task runs three tool calls and ends ``task.done``, which hands the finished task to
   the real :class:`~allice_core.skills.proposer.SkillProposer`; the announcement is asserted as
   ``skill.proposal`` on the bus;
4. that proposal is accepted over HTTP and the *accepted* skill is run under the real
   :class:`~allice_core.skills.runner.SkillRunner` — the sandbox records the script the loader
   read off disk, so "the skill that ran" is the folder the accept wrote;
5. a sight phrase captures exactly one frame through a fake ``cv2`` module and answers on the
   ordinary ``reply.*`` events;
6. a **new app instance** is built over the same data home (the old one is shut down and its
   database closed), and finds the same fact row — same id, same provenance — and the same
   accepted skill.

Memory publishes no bus event of its own (``EVENT_NAMES`` has none), so its half of the journey is
asserted where it is observable instead: the ``semantic_facts`` row, the ``messages`` rows with
their provenance, the HTTP search, and the instructions the chat model was actually handed. Every
event the journey *does* rely on — ``reply.start``/``reply.delta``/``reply.done``/``reply.mood``,
``task.started``/``task.step``/``task.done`` and ``skill.proposal`` — is captured off the real
``EventBus`` and asserted by name and payload.

Only three kinds of boundary are faked, each one the app itself already owns:

* **the models** — PydanticAI ``FunctionModel`` stubs on the chat/vision/utility slots, plus a
  content-driven extractor (``NameExtractor``, the shape of ``test_api.py``'s ``StaticExtractor``),
  so no request can leave the process (``conftest``'s closed request gate is asserted below too);
* **the camera** — a ``cv2`` module stand-in, the wiring from
  ``core/tests/vision/test_vision_turn.py`` (``FakeCamera``), which is what lets the *real*
  :class:`~allice_core.vision.webcam.WebcamService` read the switch, open, read and encode;
* **the machine** — the control tool callables and the sandbox child. A journey may not click a
  real window or start a real PowerShell: ``_fake_registry`` mirrors ``test_planner.py``'s, and
  ``RecordingSandbox`` mirrors ``test_runner.py``'s ``FakeSandbox``. Everything between the tool
  callable and the bus — the planner, the gate, the audit trail, the runner, the trust ladder —
  is the shipping code.

The app wiring mirrors ``core/tests/skills/test_skills_api.py`` and
``core/tests/skills/test_proposals_api.py`` (a real ``MemoryService`` on the test's own database,
a real ``SkillLibrary`` over ``paths.skills_dir()``, a real ``ProposalReviewer`` built by
``create_app``), and the memory fakes mirror ``core/tests/memory/test_api.py``.

The autouse ``_forbid_model_requests`` / ``_isolated_data_home`` fixtures in ``conftest.py`` are
preserved: no model request is allowed and every file this journey writes lives under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model, check_allow_model_requests
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core import paths
from allice_core.agent import ModelProvider
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.control.audit import AuditLog, audit_path
from allice_core.control.gate import Gate
from allice_core.control.registry import Observation, Registry, ToolSpec
from allice_core.control.service import ControlService
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_MOOD,
    REPLY_START,
    SKILL_PROPOSAL,
    TASK_DONE,
    TASK_STARTED,
    TASK_STEP,
    Event,
)
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel
from allice_core.memory import HashingEmbedder, MemoryService, MemoryStore
from allice_core.memory.extractor import (
    EpisodeDigest,
    EpisodeTranscript,
    FactOp,
    MemoryOps,
    TurnSnapshot,
)
from allice_core.skills.library import SkillLibrary
from allice_core.skills.loader import Skill
from allice_core.skills.proposer import PROPOSAL_MIN_STEPS, SkillProposer
from allice_core.skills.runner import SkillRunner
from allice_core.skills.sandbox import Dispatcher, SandboxResult
from allice_core.skills.trust import TrustStore
from allice_core.vision.webcam import OpenCvWarmup, WebcamService

#: The accept line's wall-clock bound for the whole module.
JOURNEY_BUDGET_SECONDS: Final = 60.0

#: The fact the extractor writes, and the phrase the chat turn states to earn it.
FACT_TEXT: Final = "Se llama Luis."
NAME_STATEMENT: Final = "Me llamo Luis."
NAME_QUESTION: Final = "¿Cómo me llamo?"

#: The skill the proposal offers and the accept installs.
SKILL_NAME: Final = "save-notepad-note"

#: What the fake ``cv2`` "encodes": not a JPEG, only a needle the journey can look for.
FAKE_JPEG: Final = b"\xff\xd8FAKE-FRAME\xff\xd9"


# ---------------------------------------------------------------------------------------------
# The models: one FunctionModel per slot, scripted, with the instructions it was handed recorded
# ---------------------------------------------------------------------------------------------


def _routed(model: Model) -> RoutedModel:
    """Wrap a local model the way ``build_model`` would (an inert client, no I/O)."""
    base = "https://gateway.example.test/v1"
    return RoutedModel(
        info=ModelInfo(id="mimo-v2.6-flash", modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url=base,
        client=AsyncOpenAI(api_key="test-key", base_url=base),
    )


class ScriptedModel:
    """The ``chat``/``vision`` slots: one scripted stream per request, plus what it was told.

    ``instructions`` is the assertion surface for step 2: the fact the first turn wrote must be
    inside the system prompt of the *second* request, which is what "retrieval on the next turn"
    means in this app.
    """

    def __init__(self, *replies: Sequence[str]) -> None:
        self._replies = tuple(tuple(reply) for reply in replies)
        self.instructions: list[str] = []
        self.requests = 0

    def build(self) -> Model:
        async def stream(_messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
            index = min(self.requests, len(self._replies) - 1)
            self.requests += 1
            self.instructions.append(info.instructions or "")
            for chunk in self._replies[index]:
                yield chunk

        return FunctionModel(stream_function=stream)


class ScriptedProvider:
    """The app's ``ModelProvider``: two local models and a record of which slot was asked."""

    def __init__(self, *, chat: Model, vision: Model) -> None:
        self._models = {"chat": chat, "vision": vision}
        self.modalities: list[str] = []

    def __call__(self, modality: str) -> RoutedModel:
        self.modalities.append(modality)
        model = self._models.get(modality)
        if model is None:
            raise AssertionError(
                f"the journey has no {modality!r} model: it must never reach a real slot"
            )
        return _routed(model)


class ScriptedPlanner:
    """The planner's ``chat`` model: a scripted plan, one response per request."""

    def __init__(self, responses: Sequence[ModelResponse]) -> None:
        self._responses = tuple(responses)
        self.requests = 0

    def build(self) -> Model:
        def model_fn(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            index = min(self.requests, len(self._responses) - 1)
            self.requests += 1
            return self._responses[index]

        return FunctionModel(model_fn)


class ScriptedUtility:
    """The proposer's ``utility`` model: one structured answer, never a real request."""

    def __init__(self, answer: str) -> None:
        self._answer = answer
        self.modalities: list[str] = []

    def __call__(self, modality: str) -> RoutedModel:
        self.modalities.append(modality)

        def model_fn(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
            return ModelResponse(parts=[TextPart(self._answer)])

        return _routed(FunctionModel(model_fn))


def _planner_provider(model: Model) -> ModelProvider:
    """A ``ModelProvider`` that answers every modality with the one scripted planner."""
    routed = _routed(model)

    def provide(_modality: str) -> RoutedModel:
        return routed

    return provide


def _call(tool: str, args: Mapping[str, object] | None = None) -> ModelResponse:
    """One tool call, as the planner's model would emit it."""
    return ModelResponse(parts=[ToolCallPart(tool, dict(args or {}))])


def _final(summary: str = "done", ok: bool = True) -> ModelResponse:
    """The structured answer that finishes a task."""
    return ModelResponse(parts=[ToolCallPart("final_result", {"summary": summary, "ok": ok})])


def _draft() -> str:
    """The proposal the ``utility`` slot answers with (a JSON string, as the proposer expects)."""
    return json.dumps(
        {
            "name": SKILL_NAME,
            "description": "Read the Notepad window and save the note.",
            "capabilities": ["uia.read"],
            "entry": "scripts/main.py",
            "script": (
                "import allice_skill\n"
                "\n"
                "allice_skill.call('uia.read_tree', window='Notepad')\n"
            ),
        }
    )


# ---------------------------------------------------------------------------------------------
# The extractor: a content-driven fake on the ``utility`` slot (test_api.py's StaticExtractor)
# ---------------------------------------------------------------------------------------------


class NameExtractor:
    """The utility slot's fake: one fact, only from a turn that states the name.

    Content-driven on purpose. A fake that answered the same operations for every turn would add a
    second copy of the fact after the retrieval turn, and "the fact survived the restart" would
    become an assertion about whichever row happened to be newest.
    """

    def __init__(self) -> None:
        self.turns: list[str] = []

    async def extract(self, turn: TurnSnapshot) -> MemoryOps:
        self.turns.append(turn.user_text)
        # Only the turn that *states* the name yields the fact: a question about it must not
        # produce a second copy, or "the row survived" would be about whichever copy won.
        if "luis" not in turn.user_text.lower():
            return MemoryOps()
        # Cite the user row the turn really wrote: provenance is part of what the journey proves.
        op = FactOp(op="add", text=FACT_TEXT, source_msg_ids=[turn.message_ids[0]])
        return MemoryOps(ops=[op])

    async def summarise(self, episodes: Sequence[EpisodeTranscript]) -> EpisodeDigest:
        return EpisodeDigest()


# ---------------------------------------------------------------------------------------------
# The machine: fake tool callables (test_planner.py) and a sandbox that starts no process
# ---------------------------------------------------------------------------------------------


def _fake_registry(calls: list[str]) -> Registry:
    """Two tools over the real ``Registry``, recording every dispatch.

    The names and capabilities are the shipped ones, so the gate's policy, the planner's schema and
    the runner's capability binding all run for real; only the callable — the thing that would touch
    the desktop — is a stub.
    """

    async def read_tree(window: str) -> Observation:
        calls.append(f"read_tree:{window}")
        return Observation(
            status="ok",
            summary=f'2 UIA lines from "{window}"',
            data={"window": window, "lines": ['Edit "Document" [] (0,0,10,10)']},
        )

    async def click(window: str, control: str) -> Observation:
        calls.append(f"click:{window}/{control}")
        return Observation(status="ok", summary=f'clicked "{control}"', data={"clicked": True})

    registry = Registry()
    registry.register(
        ToolSpec(
            name="uia.read_tree",
            description="Read a window's tree.",
            capabilities=frozenset({"uia.read"}),
            callable=read_tree,
        )
    )
    registry.register(
        ToolSpec(
            name="uia.click",
            description="Click one control.",
            capabilities=frozenset({"uia.act"}),
            callable=click,
        )
    )
    return registry


@dataclass(frozen=True, slots=True)
class SandboxCall:
    """What one sandbox invocation was handed: the skill, its script, its allowlist."""

    skill_name: str
    script: str
    allowed_tools: tuple[str, ...]
    dry_run: bool


class RecordingSandbox:
    """The sandbox seam without a process (``test_runner.py``'s ``FakeSandbox`` shape).

    It records the skill it was given — including the script the loader read off disk, which is
    how the journey proves the *accepted proposal* is what ran — and replays a fixed list of
    capability calls through the caller's own dispatcher. The runner's gate, audit trail and
    ``task.step`` announcements are therefore the production ones.
    """

    def __init__(self, script: Sequence[tuple[str, Mapping[str, object]]] = ()) -> None:
        self._script = tuple(script)
        self.calls: list[SandboxCall] = []

    async def run(
        self,
        skill: Skill,
        *,
        allowed_tools: Collection[str],
        dispatch: Dispatcher,
        timeout_s: float | None = None,
        workspace: Path | None = None,
        allowed_paths: Collection[Path] = (),
        dry_run: bool = False,
        tool_catalog: Mapping[str, Collection[str]] | None = None,
    ) -> SandboxResult:
        script = skill.entry.read_text(encoding="utf-8") if skill.entry is not None else ""
        self.calls.append(
            SandboxCall(
                skill_name=skill.name,
                script=script,
                allowed_tools=tuple(allowed_tools),
                dry_run=dry_run,
            )
        )
        if not dry_run:
            for tool, args in self._script:
                await dispatch(tool, dict(args))
        return SandboxResult(
            status="ok",
            reason="",
            exit_code=0,
            pid=4242,
            executable="C:\\Python\\python.exe",
            interpreter_pid=4242,
            timed_out=False,
            quarantine_recommended=False,
            tree_kill=True,
            duration_ms=1.0,
            calls=(),
            stderr_tail="",
            dry_run=dry_run,
        )


# ---------------------------------------------------------------------------------------------
# The camera: a ``cv2`` module stand-in, copied from tests/vision/test_vision_turn.py
# ---------------------------------------------------------------------------------------------


class _FakeFrame:
    """The only thing the service asks of a frame: ``shape`` (height, width, channels)."""

    def __init__(self) -> None:
        self.shape = (480, 640, 3)


class _FakeCapture:
    """A ``cv2.VideoCapture``: records the open and the release, never touches a device."""

    def __init__(self, camera: FakeCamera, index: int, api: int) -> None:
        self.camera = camera
        self.index = index
        self.api = api
        self.reads = 0
        self.released = False

    def isOpened(self) -> bool:
        return self.camera.open_ok

    def read(self) -> tuple[bool, _FakeFrame | None]:
        self.reads += 1
        if not self.camera.open_ok:
            return False, None
        return True, _FakeFrame()

    def get(self, _prop: int) -> float:
        return 30.0

    def release(self) -> None:
        self.released = True


class FakeCamera:
    """A ``cv2`` module stand-in: every call recorded, no device, no DLL."""

    CAP_DSHOW = 700
    CAP_PROP_FPS = 5
    IMWRITE_JPEG_QUALITY = 1

    def __init__(self, *, jpeg: bytes = FAKE_JPEG, open_ok: bool = True) -> None:
        self.jpeg = jpeg
        self.open_ok = open_ok
        self.open_args: list[tuple[int, int]] = []
        self.captures: list[_FakeCapture] = []
        self.encode_calls = 0

    # OpenCV's names keep their casing: they are the contract.
    def VideoCapture(self, index: int = -1, api_preference: int = 0) -> _FakeCapture:
        self.open_args.append((index, api_preference))
        capture = _FakeCapture(self, index, api_preference)
        self.captures.append(capture)
        return capture

    def imencode(
        self, _extension: str, _frame: _FakeFrame, _params: list[int]
    ) -> tuple[bool, bytes]:
        self.encode_calls += 1
        return True, self.jpeg

    def mean(self, _frame: _FakeFrame) -> tuple[float, float, float, float]:
        return (120.0, 120.0, 120.0, 0.0)


# ---------------------------------------------------------------------------------------------
# The app instance: real collaborators, fakes only at the boundaries above
# ---------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Instance:
    """One app instance and every seam the journey asserts on."""

    app: FastAPI
    bus: EventBus
    memory: MemoryService
    store: MemoryStore
    control: ControlService
    runner: SkillRunner
    sandbox: RecordingSandbox
    dry_run: RecordingSandbox
    chat: ScriptedModel
    vision: ScriptedModel
    provider: ScriptedProvider
    utility: ScriptedUtility
    planner: ScriptedPlanner
    extractor: NameExtractor
    calls: list[str]


def _document() -> Settings:
    """The one document both instances read: every switch this journey needs is on."""
    return Settings.model_validate(
        {
            "memory": {"enabled": True},
            "skills": {"allowTrustedSilent": True},
            "permissions": {"computerControl": True, "webcam": True},
        }
    )


def _instance(*, restarted: bool = False) -> Instance:
    """Build one app the way the sidecar builds it, with the boundaries above faked.

    Mirrors ``tests/skills/test_skills_api.py``'s ``_runner_app``: the library, the trust ladder,
    the runner, the gate and the control service are constructed here so each collaborator is
    shared (one gate, one audit trail, one registry) and every one of them is the real class.

    ``restarted`` only changes the *fake chat model's script*: the new instance's first turn is
    already the retrieval turn, so its first scripted reply is the one that recalls the name.
    Everything the app is made of is built identically.
    """
    document = _document()

    def provide_settings() -> Settings:
        return document

    bus = EventBus()
    extractor = NameExtractor()
    memory = MemoryService.open(embedder=HashingEmbedder(), extractor=extractor)
    store = memory.store
    if store is None:
        raise AssertionError("the journey's memory database could not be opened")

    trust = TrustStore(store)
    library = SkillLibrary(paths.skills_dir(), trust)
    audit = AuditLog()
    gate = Gate(provide_settings, bus=bus, audit=audit, timeout=5.0)
    calls: list[str] = []
    registry = _fake_registry(calls)

    if restarted:
        chat = ScriptedModel(("Te llamas Luis. ", "[mood:happy:0.5]"))
    else:
        chat = ScriptedModel(
            ("Entendido. ", "Te llamo Luis. ", "[mood:happy:0.4]"),
            ("Te llamas Luis. ", "[mood:happy:0.5]"),
        )
    vision = ScriptedModel(("Veo a una persona ", "sentada. ", "[mood:neutral:0.2]"))
    provider = ScriptedProvider(chat=chat.build(), vision=vision.build())

    # The plan is exactly PROPOSAL_MIN_STEPS actions: three recorded steps is what makes the
    # finished task a procedure the proposer is willing to learn from.
    planner = ScriptedPlanner(
        [
            _call("uia.read_tree", {"window": "Notepad"}),
            _call("uia.click", {"window": "Notepad", "control": "Save"}),
            _call("uia.read_tree", {"window": "Save As"}),
            _final("guardado", True),
        ]
    )
    utility = ScriptedUtility(_draft())
    dry_run = RecordingSandbox()
    proposer = SkillProposer(utility, dry_run, bus=bus)

    control = ControlService(
        provide_settings,
        bus=bus,
        gate=gate,
        audit=audit,
        registry=registry,
        model_provider=_planner_provider(planner.build()),
        proposer=proposer,
    )

    # The run replays one read-only capability call, so the gate, the audit row and the
    # ``task.step`` frame are all exercised without a child process or a desktop.
    sandbox = RecordingSandbox([("uia.read_tree", {"window": "Notepad"})])
    runner = SkillRunner(
        library,
        trust,
        gate,
        registry,
        audit,
        bus,
        provide_settings,
        sandbox=sandbox,
    )
    webcam = WebcamService(provide_settings)
    app = create_app(
        settings_provider=provide_settings,
        model_provider=provider,
        bus=bus,
        memory=memory,
        control=control,
        skills=library,
        skill_runner=runner,
        webcam=webcam,
        # Importing the real cv2 in a background thread would defeat the fake module below.
        opencv_warmup=OpenCvWarmup(lambda: None),
        enable_voice=False,
    )
    return Instance(
        app=app,
        bus=bus,
        memory=memory,
        store=store,
        control=control,
        runner=runner,
        sandbox=sandbox,
        dry_run=dry_run,
        chat=chat,
        vision=vision,
        provider=provider,
        utility=utility,
        planner=planner,
        extractor=extractor,
        calls=calls,
    )


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


# ---------------------------------------------------------------------------------------------
# Helpers: the bus, the clock and the files
# ---------------------------------------------------------------------------------------------


async def _collect(
    queue: asyncio.Queue[Event], *, until: str, timeout: float = 10.0
) -> list[Event]:
    """Every event up to and including ``until``; a missing one is a named failure."""
    events: list[Event] = []

    async def pump() -> None:
        while True:
            event = await queue.get()
            events.append(event)
            if event.name == until:
                return

    try:
        await asyncio.wait_for(pump(), timeout)
    except TimeoutError as exc:
        raise AssertionError(
            f"the journey never saw {until!r} on the bus; it saw {_names(events)}"
        ) from exc
    return events


async def _eventually(
    check: Callable[[], bool], *, what: str, timeout: float = 5.0
) -> None:
    """Wait (bounded) for a fact about the running app, then fail with the reason it never held."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"the journey waited {timeout} s for {what} and it never happened")


def _names(events: Sequence[Event]) -> list[str]:
    return [event.name for event in events]


def _deltas(events: Sequence[Event]) -> str:
    return "".join(str(event.payload["text"]) for event in events if event.name == REPLY_DELTA)


def _audit_rows() -> list[dict[str, object]]:
    path = audit_path()
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


@pytest.fixture()
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse every socket: the only HTTP client the journey may use is the ASGI transport.

    ``ASGITransport`` never touches ``httpx.AsyncHTTPTransport``, so this cannot mask a bug in the
    app under test — it only proves that no client *inside* it (the opencode client, a gateway
    call) opened a connection. ``conftest``'s model-request gate is the first line of defence;
    this is the second.
    """

    async def refuse_async(
        _self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        raise AssertionError(f"the journey may not open a network connection ({request.url})")

    def refuse_sync(_self: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"the journey may not open a network connection ({request.url})")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse_sync)


# ---------------------------------------------------------------------------------------------
# The journey
# ---------------------------------------------------------------------------------------------


@pytest.mark.e2e
async def test_the_offline_journey(
    monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    """chat → memory → retrieval → task → proposal → accept → run → sight → restart."""
    started = time.monotonic()
    home = paths.data_dir()

    # The conftest's guard is really closed: a fake that forgot to inject a model would raise
    # here rather than reach opencode-go. Asserted, not assumed.
    with pytest.raises(RuntimeError, match="not allowed"):
        check_allow_model_requests()

    camera = FakeCamera()
    monkeypatch.setitem(sys.modules, "cv2", camera)

    first = _instance()

    # =============================================================== instance 1: the whole day
    async with first.app.router.lifespan_context(first.app), _client(first.app) as client:
        # ------------------------------------------------- step 1: the turn that states the fact
        with first.bus.subscribe() as queue:
            accepted = await client.post("/chat", json={"message": NAME_STATEMENT})
            assert accepted.status_code == 200
            turn_one = accepted.json()["turnId"]
            turn_one_events = await _collect(queue, until=REPLY_MOOD)

        assert _names(turn_one_events)[0] == REPLY_START
        assert REPLY_DELTA in _names(turn_one_events)
        assert _names(turn_one_events)[-2:] == [REPLY_DONE, REPLY_MOOD]
        assert _deltas(turn_one_events) == "Entendido. Te llamo Luis. "
        assert {
            event.payload["turnId"] for event in turn_one_events if "turnId" in event.payload
        } == {turn_one}

        # The extraction is scheduled from the turn's `finally`, so the row and the fact
        # appear one loop turn after `reply.mood`: wait for the real chain, do not sleep.
        await _eventually(
            lambda: len(first.store.facts()) == 1, what="the fact the first turn extracted"
        )
        rows = first.store.messages(turn_id=turn_one)
        assert [row.role for row in rows] == ["user", "assistant"]
        user_msg_id = rows[0].id
        fact = first.store.facts()[0]
        assert fact.text == FACT_TEXT
        assert fact.source_msg_ids == (user_msg_id,)

        # ------------------------------------------------- step 2: the next turn retrieves it
        with first.bus.subscribe() as queue:
            await client.post("/chat", json={"message": NAME_QUESTION})
            turn_two_events = await _collect(queue, until=REPLY_MOOD)

        assert _deltas(turn_two_events) == "Te llamas Luis. "
        # Causality, asserted where it is observable: the second request was *given* the fact
        # the first turn wrote. `instructions` is the prompt PydanticAI really sent.
        assert len(first.chat.instructions) == 2
        assert FACT_TEXT not in first.chat.instructions[0]
        assert FACT_TEXT in first.chat.instructions[1]
        assert "never mention this list" in first.chat.instructions[1]

        found = await client.get("/memory/search", params={"q": "Luis"})
        assert found.json()["available"] is True
        assert [entry["text"] for entry in found.json()["facts"]] == [FACT_TEXT]
        assert found.json()["facts"][0]["id"] == fact.id
        assert found.json()["facts"][0]["sourceMsgIds"] == [user_msg_id]
        # Extraction was *offered* both turns and wrote only the one that stated the name.
        await _eventually(
            lambda: len(first.extractor.turns) == 2,
            what="the second turn's extraction",
        )
        assert first.extractor.turns == [NAME_STATEMENT, NAME_QUESTION]
        assert len(first.store.facts()) == 1

        # ------------------------------------------------- step 3: task → skill.proposal
        with first.bus.subscribe() as queue:
            started_task = await client.post(
                "/control/tasks",
                json={"text": "abre el bloc de notas y guarda la nota en un archivo"},
            )
            assert started_task.status_code == 200
            task_id = started_task.json()["taskId"]
            assert isinstance(task_id, str) and task_id
            task_events = await _collect(queue, until=TASK_DONE)

            steps = [event for event in task_events if event.name == TASK_STEP]
            assert _names(task_events)[0] == TASK_STARTED
            assert _names(task_events)[-1] == TASK_DONE
            assert len(steps) == PROPOSAL_MIN_STEPS
            assert [event.payload["tool"] for event in steps] == [
                "uia.read_tree",
                "uia.click",
                "uia.read_tree",
            ]
            assert {event.payload["taskId"] for event in task_events} == {task_id}
            assert task_events[-1].payload == {"taskId": task_id, "ok": True, "steps": 3}
            assert first.calls == [
                "read_tree:Notepad",
                "click:Notepad/Save",
                "read_tree:Save As",
            ]
            assert first.planner.requests == PROPOSAL_MIN_STEPS + 1

            # The proposal is a background hand-off that starts *after* task.done: wait for
            # it, then read the announcement it publishes.
            hand_offs = tuple(first.control.proposal_tasks)
            if hand_offs:
                await asyncio.wait_for(
                    asyncio.gather(*hand_offs, return_exceptions=True), 10.0
                )
            proposal_events = await _collect(queue, until=SKILL_PROPOSAL)

        (announced,) = proposal_events
        assert announced.name == SKILL_PROPOSAL
        assert set(announced.payload) == {
            "proposalId",
            "name",
            "description",
            "capabilities",
            "diff",
            "lint",
        }
        proposal_id = announced.payload["proposalId"]
        assert isinstance(proposal_id, str) and len(proposal_id) == 32
        assert announced.payload["name"] == SKILL_NAME
        assert announced.payload["capabilities"] == ["uia.read"]
        assert announced.payload["lint"] == []
        diff = announced.payload["diff"]
        assert isinstance(diff, str) and f"+++ b/{SKILL_NAME}/SKILL.md" in diff
        # The generation ran on the utility slot, never on the reply's chat slot.
        assert first.utility.modalities == ["utility"]
        # And the dry run was asked for the generated script, through the sandbox seam.
        (dry_call,) = first.dry_run.calls
        assert dry_call.dry_run is True
        assert dry_call.skill_name == SKILL_NAME
        assert "allice_skill.call('uia.read_tree'" in dry_call.script

        # ------------------------------------------------- step 4: accept, then run it
        decided = await client.post(
            f"/skills/proposals/{proposal_id}", json={"decision": "accept"}
        )
        assert decided.status_code == 200, decided.text
        decision = decided.json()
        assert decision["available"] is True
        assert decision["proposal"]["status"] == "accepted"
        assert decision["skill"]["name"] == SKILL_NAME
        assert decision["skill"]["trust"] == "reviewed"
        assert (paths.skills_dir() / SKILL_NAME / "scripts" / "main.py").is_file()

        with first.bus.subscribe() as queue:
            run = await client.post(f"/skills/{SKILL_NAME}/run")
            assert run.status_code == 200, run.text
            run_task_id = run.json()["taskId"]
            assert isinstance(run_task_id, str) and run_task_id
            run_events = await _collect(queue, until=TASK_DONE)

        assert run.json()["available"] is True
        assert run.json()["runner"] is True
        assert _names(run_events) == [TASK_STARTED, TASK_STEP, TASK_DONE]
        assert run_events[1].payload["tool"] == "uia.read_tree"
        assert run_events[1].payload["taskId"] == run_task_id
        assert run_events[-1].payload == {"taskId": run_task_id, "ok": True, "steps": 1}
        # The skill the runner loaded is the folder the accept wrote, and its script is the
        # one the proposal generated — not a fixture that happens to share the name.
        (run_call,) = first.sandbox.calls
        assert run_call.skill_name == SKILL_NAME
        assert run_call.dry_run is False
        assert "allice_skill.call('uia.read_tree'" in run_call.script
        assert run_call.allowed_tools == ("uia.read_tree",)
        # The runner wrote its own outcome row, tagged with the provenance no other writer sets.
        skill_rows = [row for row in _audit_rows() if row.get("via") == "skill"]
        assert [(row["skill"], row["tool"], row["outcome"]) for row in skill_rows] == [
            (SKILL_NAME, "uia.read_tree", "ok")
        ]

        # ------------------------------------------------- step 5: the webcam turn
        with first.bus.subscribe() as queue:
            sight = await client.post("/chat", json={"message": "¿Qué ves?"})
            assert sight.status_code == 200
            sight_events = await _collect(queue, until=REPLY_MOOD)

        assert _names(sight_events)[0] == REPLY_START
        assert _deltas(sight_events) == "Veo a una persona sentada. "
        # One frame, through the real service: open, read, encode, release.
        assert camera.open_args == [(0, FakeCamera.CAP_DSHOW)]
        assert camera.encode_calls == 1
        assert camera.captures[0].released is True
        assert first.provider.modalities == ["chat", "chat", "vision"]
        assert first.vision.requests == 1

    # The old process is gone: its database is closed and the new instance must reopen the file.
    first.memory.close()
    assert paths.db_path().is_file()

    # =============================================================== instance 2: the restart
    second = _instance(restarted=True)
    assert second.memory is not first.memory
    assert second.store is not first.store
    assert paths.data_dir() == home

    async with second.app.router.lifespan_context(second.app), _client(second.app) as client:
        listed = await client.get("/memory/facts")
        assert listed.status_code == 200
        assert listed.json()["available"] is True
        assert listed.json()["total"] == 1
        (survived,) = listed.json()["facts"]
        assert survived["id"] == fact.id
        assert survived["text"] == FACT_TEXT
        assert survived["sourceMsgIds"] == [user_msg_id]

        # The accepted skill survived too: the same folder, the same rung of the ladder.
        skills = await client.get("/skills")
        assert skills.json()["runner"] is True
        assert [(row["name"], row["trust"]) for row in skills.json()["skills"]] == [
            (SKILL_NAME, "reviewed")
        ]

        # And the new process retrieves it for a brand-new turn.
        with second.bus.subscribe() as queue:
            await client.post("/chat", json={"message": NAME_QUESTION})
            restarted_events = await _collect(queue, until=REPLY_MOOD)

        assert _deltas(restarted_events) == "Te llamas Luis. "
        assert FACT_TEXT in second.chat.instructions[0]
        # The turn ran on the model, not through a skill route: the accepted skill's
        # description does not match a question about a name.
        assert REPLY_START in _names(restarted_events)

    elapsed = time.monotonic() - started
    assert elapsed < JOURNEY_BUDGET_SECONDS, (
        f"the journey took {elapsed:.1f} s, over the {JOURNEY_BUDGET_SECONDS:.0f} s budget"
    )
