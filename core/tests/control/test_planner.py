"""Node 3.6 (a)-(g): the planner-executor, its budget, its cancel and its three routes.

Everything here is offline: the model is a ``FunctionModel`` scripted response by response, the
tools are fakes that record their own dispatch, and the audit trail is a real file in the test's own
data home — because "the last row says budget" is a property of the bytes on disk, not of a mock.

The scripts are the specification. A ``FunctionModel`` returns one ``ModelResponse`` per request, so
a test can state exactly which tool is called on which turn, which is what makes "a cancel fired
from the first tool stops before the second dispatch" a fact rather than a race.

``AgentInfo`` — the tools and their JSON schemas as the model receives them — is captured on every
request, so (a)'s "one tool per spec, in order, with the declared signature" is asserted against the
real wire form instead of against the registry we fed in.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from openai import AsyncOpenAI
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core.app import create_app
from allice_core.config import Settings, SettingsProvider
from allice_core.control import grounding as grounding_module
from allice_core.control import input as input_module
from allice_core.control import planner as planner_module
from allice_core.control import service as service_module
from allice_core.control import shell as shell_module
from allice_core.control import uia
from allice_core.control.audit import AuditLog, audit_path
from allice_core.control.gate import Gate, policy_for
from allice_core.control.planner import (
    MAX_OBSERVATION_CHARS,
    MAX_TASK_ERRORS,
    MAX_TASK_REFUSALS,
    MAX_TASK_STEPS,
    MAX_TRANSCRIPT_STEPS,
    ControlDeps,
    StepCounter,
    StepRecord,
    TaskOutcome,
    append_step,
    build_agent,
    click_target_spec,
    default_registry,
    run_task,
)
from allice_core.control.redact import MASKED
from allice_core.control.registry import (
    Observation,
    ObservationStatus,
    Registry,
    ToolSpec,
    spec_of,
)
from allice_core.control.service import MAX_GROUNDING_CALLS, ControlService
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    PERMISSION_REQUEST,
    PERMISSION_RESOLVED,
    TASK_DONE,
    TASK_ERROR,
    TASK_STARTED,
    TASK_STEP,
    Event,
)
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import KEY_ENV_VAR, RoutedModel

#: The tools the shipped registry declares, in the order the model must read them (3.6 a).
DECLARED_ORDER: tuple[str, ...] = (
    "app.launch",
    "uia.list_windows",
    "uia.read_tree",
    "uia.click",
    "uia.set_text",
    "uia.get_text",
    "input.type_text",
    "input.hotkey",
    "input.click_at",
    "input.scroll",
    "shell.run",
    "shell.run_irreversible",
)

#: The schema 3.6 (a) names, exactly as PydanticAI generates it from the wrapped signature.
UIA_CLICK_SCHEMA: dict[str, object] = {
    "additionalProperties": False,
    "properties": {"window": {"type": "string"}, "control": {"type": "string"}},
    "required": ["window", "control"],
    "type": "object",
}


# --------------------------------------------------------------------------- the model and the rig


def _routed(model: Model, model_id: str = "mimo-v2.6-flash") -> RoutedModel:
    """Wrap a local model the way ``build_model`` would (inert client, no I/O)."""
    return RoutedModel(
        info=ModelInfo(id=model_id, modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
    )


def _call(tool: str, args: Mapping[str, object] | None = None) -> ModelResponse:
    """One tool call, as the model would emit it."""
    return ModelResponse(parts=[ToolCallPart(tool, dict(args or {}))])


def _final(summary: str = "done", ok: bool = True) -> ModelResponse:
    """The structured answer that finishes a task."""
    return ModelResponse(parts=[ToolCallPart("final_result", {"summary": summary, "ok": ok})])


def _scripted(
    responses: Sequence[ModelResponse],
    *,
    requests: list[list[ModelMessage]] | None = None,
    infos: list[AgentInfo] | None = None,
    on_request: Callable[[], None] | None = None,
) -> FunctionModel:
    """A model that answers from a script, repeating the last response if it is asked again."""

    state = {"index": 0}

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if requests is not None:
            requests.append(list(messages))
        if infos is not None:
            infos.append(info)
        if on_request is not None:
            on_request()
        index = min(state["index"], len(responses) - 1)
        state["index"] += 1
        return responses[index]

    return FunctionModel(model_fn)


def _fake_registry(
    calls: list[str],
    *,
    fail_on: str | None = None,
    observation: Observation | None = None,
) -> Registry:
    """Three fake tools over the real ``Registry``, recording every dispatch.

    ``fail_on`` makes one of them raise, which is how (g) proves a tool failure is an
    ``Observation(status="error")`` for the model rather than a crash. ``uia.probe`` exists for that
    test alone: since node 4.2 a *failed* ``uia.read_tree`` is the grounding trigger, so a raising
    tree read is no longer "just an error observation" — the probe keeps 3.6 (g)'s subject intact
    without pretending a window that cannot be read is a normal result.
    """

    async def read_tree(window: str) -> Observation:
        calls.append(f"read_tree:{window}")
        if fail_on == "read_tree":
            raise ValueError("the window stopped answering (password=hunter2)")
        if observation is not None:
            return observation
        return Observation(
            status="ok",
            summary=f'3 UIA lines from "{window}"',
            data={"window": window, "lines": ["Document \"hola\" [] (0,0,10,10)"]},
        )

    async def probe(window: str) -> Observation:
        calls.append(f"probe:{window}")
        raise ValueError("the window stopped answering (password=hunter2)")

    async def click(window: str, control: str) -> Observation:
        calls.append(f"click:{window}/{control}")
        if fail_on == "click":
            raise TimeoutError("UIA did not answer")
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
            name="uia.probe",
            description="Read a window's tree, failing.",
            capabilities=frozenset({"uia.read"}),
            callable=probe,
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


def _delete_registry(calls: list[str]) -> Registry:
    """One irreversible tool, so the gate has something that must be confirmed."""

    async def remove(path: str) -> Observation:
        calls.append(f"remove:{path}")
        return Observation(status="ok", summary="deleted", data={"path": path})

    registry = Registry()
    registry.register(
        ToolSpec(
            name="fs.delete",
            description="Delete a file.",
            capabilities=frozenset({"fs.delete"}),
            callable=remove,
            irreversible=True,
            destructive=True,
        )
    )
    return registry


def _shell_registry(calls: list[str], *, refused: bool = False) -> Registry:
    """The two shipped shell tools' **names and flags** over stub callables that spawn nothing.

    GR-021's charge rule is decided by the tool's name, its ``irreversible`` flag and
    :func:`allice_core.control.shell.is_allowlisted` — the real classification, on the real
    argument. Only the dispatch is a stub, because an offline test may not start PowerShell;
    everything the budget reads is the shipping shape.
    """

    async def run(cmdlet: str) -> Observation:
        calls.append(f"run:{cmdlet}")
        if refused:
            return Observation(status="denied", summary="refused", data={"allowlisted": False})
        return Observation(status="ok", summary="stub read-only", data={"exitCode": 0})

    async def run_irreversible(cmdlet: str) -> Observation:
        calls.append(f"irreversible:{cmdlet}")
        return Observation(status="ok", summary="stub confirmed", data={"exitCode": 0})

    registry = Registry()
    registry.register(
        ToolSpec(
            name="shell.run",
            description="Run one read-only PowerShell command.",
            capabilities=frozenset({"shell.run"}),
            callable=run,
        )
    )
    registry.register(
        ToolSpec(
            name="shell.run_irreversible",
            description="Run any PowerShell command after a confirmation.",
            capabilities=frozenset({"shell.run"}),
            callable=run_irreversible,
            irreversible=True,
            destructive=True,
        )
    )
    return registry


@dataclass
class Rig:
    """One task's collaborators over a tmp audit trail and a real bus."""

    path: Path
    document: dict[str, object]
    bus: EventBus = field(default_factory=EventBus)
    calls: list[str] = field(default_factory=list)
    registry: Registry | None = None
    timeout: float = 1.0

    def __post_init__(self) -> None:
        if self.registry is None:
            self.registry = _fake_registry(self.calls)
        self.audit = AuditLog(self.path / "audit.jsonl")
        self.gate = Gate(self.provider, audit=self.audit, bus=self.bus, timeout=self.timeout)

    def provider(self) -> Settings:
        """The zero-argument settings provider the gate and the planner both read per call."""
        return Settings.model_validate(self.document)

    @property
    def service(self) -> ControlService:
        """The real observation policy, wired to this rig's gate, audit and registry."""
        assert self.registry is not None
        return ControlService(
            self.provider,
            bus=self.bus,
            gate=self.gate,
            audit=self.audit,
            registry=self.registry,
            timeout=self.timeout,
        )

    def deps(
        self,
        *,
        task_id: str = "task-1",
        cancel: asyncio.Event | None = None,
    ) -> ControlDeps:
        assert self.registry is not None
        return ControlDeps(
            task_id=task_id,
            registry=self.registry,
            audit=self.audit,
            bus=self.bus,
            settings=self.provider,
            cancel=cancel if cancel is not None else asyncio.Event(),
            steps=StepCounter(),
        )

    def rows(self) -> list[dict[str, object]]:
        """The audit trail as parsed rows, read back from the file."""
        path = self.audit.path
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _rig(
    tmp_path: Path,
    *,
    registry: Registry | None = None,
    timeout: float = 1.0,
    **permissions: bool,
) -> Rig:
    """A rig whose document carries exactly the permission switches a case needs."""
    switches = {"computerControl": True, **permissions}
    return Rig(
        path=tmp_path,
        document={"permissions": switches, "memory": {"enabled": False}},
        registry=registry,
        timeout=timeout,
    )


def _drain(queue: Any) -> list[Event]:
    """Every event published so far, in order."""
    events: list[Event] = []
    while not queue.empty():
        events.append(queue.get_nowait())
    return events


def _tool_returns(messages: Sequence[ModelMessage]) -> list[str]:
    """Every tool result the model was shown in this request, in call order."""
    parts: list[str] = []
    for message in messages:
        for part in message.parts:
            if isinstance(part, ToolReturnPart):
                parts.append(str(part.content))
    return parts


async def _finish(control: ControlService) -> None:
    """Wait for every task the service started to end (cancelled tasks included)."""
    tasks = tuple(control.pending_tasks)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


# --------------------------------------------------------------------------- (a) the agent


async def test_the_agent_registers_one_tool_per_spec_in_declaration_order(
    tmp_path: Path,
) -> None:
    """3.6 (a): one tool per ``registry.specs()``, in order, with the declared schema."""
    rig = _rig(tmp_path)
    infos: list[AgentInfo] = []
    model = _scripted([_final("listo", True)], infos=infos)
    registry = default_registry()

    agent = build_agent(_routed(model), registry, rig.gate, rig.service)
    result = await agent.run("abre el bloc de notas", deps=rig.deps())

    assert [tool.name for tool in infos[0].function_tools] == [
        spec.name for spec in registry.specs()
    ]
    assert tuple(tool.name for tool in infos[0].function_tools) == DECLARED_ORDER
    click = next(tool for tool in infos[0].function_tools if tool.name == "uia.click")
    assert click.parameters_json_schema == UIA_CLICK_SCHEMA
    # The RunContext is injected and excluded: it must never appear as a model-facing parameter.
    for tool in infos[0].function_tools:
        assert "ctx" not in (tool.parameters_json_schema.get("properties") or {})
    # ``output_type=TaskOutcome``: the model finishes through a validated structured result.
    assert [tool.name for tool in infos[0].output_tools] == ["final_result"]
    assert isinstance(result.output, TaskOutcome)
    assert result.output == TaskOutcome(summary="listo", ok=True)


def test_every_declared_tool_keeps_the_signature_that_becomes_the_schema() -> None:
    """The declaration form 1.3(e) pinned is what 3.6(a) relies on."""
    registry = default_registry()

    for spec in registry.specs():
        signature = inspect.signature(spec.callable)
        assert getattr(spec.callable, "__wrapped__", None) is not None
        assert "*args" not in str(signature) and "**kwargs" not in str(signature)

    click = registry.get("uia.click")
    assert click is not None
    assert list(inspect.signature(click.callable).parameters) == ["window", "control"]
    assert spec_of(click.callable) is click


def test_the_shipped_tools_carry_the_capabilities_that_gate_them() -> None:
    registry = default_registry()

    assert registry.get("uia.click").capabilities == frozenset({"uia.act"})  # type: ignore[union-attr]
    assert registry.get("uia.read_tree").capabilities == frozenset({"uia.read"})  # type: ignore[union-attr]
    confirmed = registry.get("shell.run_irreversible")
    assert confirmed is not None
    # R-011: the only path that changes the machine is irreversible, so it always confirms.
    assert confirmed.irreversible is True
    assert [spec.name for spec in registry.specs() if spec.irreversible] == [
        "shell.run_irreversible"
    ]


# --------------------------------------------------------------------------- (b) one tool call


async def test_a_tool_call_is_gated_dispatched_audited_announced_and_observed(
    tmp_path: Path,
) -> None:
    """3.6 (b): cancel → gate → dispatch → audit → ``task.step`` → the model, in that order."""
    rig = _rig(tmp_path)
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [
            _call("uia.click", {"window": "Notepad", "control": "Save"}),
            _final("guardado", True),
        ],
        requests=requests,
    )

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(), _routed(model), text="guarda el archivo", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="guardado", ok=True)
    assert rig.calls == ["click:Notepad/Save"]

    # The panel row: one step, the tool, a path-free target, the status — never the raw arguments.
    assert [event.name for event in events] == [TASK_STEP, TASK_DONE]
    assert events[0].payload == {
        "taskId": "task-1",
        "index": 1,
        "tool": "uia.click",
        "target": "window=Notepad control=Save",
        "status": "ok",
    }
    assert events[1].payload == {"taskId": "task-1", "ok": True, "steps": 1}

    # Two rows: the gate's decision (written before the action) and the planner's outcome.
    rows = rig.rows()
    assert [row["decision"] for row in rows] == ["allow", "allow"]
    assert [row["outcome"] for row in rows] == ["allowed", "ok"]
    assert rows[0]["tool"] == "uia.click"
    assert rows[0]["step"] == 1
    assert rows[1]["detail"] == 'clicked "Save"'
    assert isinstance(rows[1]["durationMs"], float)

    # The model saw the observation as JSON.
    observation = json.loads(_tool_returns(requests[-1])[0])
    assert observation["status"] == "ok"
    assert observation["summary"] == 'clicked "Save"'
    assert observation["data"] == {"clicked": True}


async def test_the_outcome_row_records_the_observation_detail_and_falls_back_to_the_summary(
    tmp_path: Path,
) -> None:
    """GR-018: the audit row says what happened — the detail when there is one, else the summary.

    The failsafe abort is the case that forced this. Its ``summary`` is a label ("input aborted by
    the mouse failsafe") and only its ``detail`` explains the corner and the escape, so an outcome
    row that recorded the summary left `audit.jsonl` unable to say why the action did not happen.
    The fallback is asserted on the same task rather than trusted: a primitive that says nothing
    more must not end up with an empty column either.

    Nothing here trips a live failsafe: the abort is an ``Observation`` handed to the planner, so
    this test is about which field the row records, not about pyautogui.
    """
    calls: list[str] = []

    async def click_at(x: int, y: int) -> Observation:
        calls.append(f"click_at:{x}/{y}")
        # What ``input.click_at`` really answers when the e-stop trips: the frozen prefix plus the
        # hint, composed once in ``control/input.py`` — the string GR-018 asks the audit to carry.
        return Observation(
            status="aborted",
            summary="input aborted by the mouse failsafe",
            detail=input_module.FAILSAFE_ABORT_MESSAGE,
            data={"failsafe": True},
        )

    async def type_text(text: str) -> Observation:
        calls.append(f"type_text:{text}")
        # No detail: this primitive has nothing to add beyond its summary.
        return Observation(status="ok", summary=f"typed {len(text)} characters")

    registry = Registry()
    registry.register(
        ToolSpec(
            name="input.click_at",
            description="Click a physical pixel.",
            capabilities=frozenset({"input.send"}),
            callable=click_at,
        )
    )
    registry.register(
        ToolSpec(
            name="input.type_text",
            description="Type text.",
            capabilities=frozenset({"input.send"}),
            callable=type_text,
        )
    )

    rig = _rig(tmp_path, registry=registry)
    model = _scripted(
        [
            _call("input.click_at", {"x": 0, "y": 0}),
            _call("input.type_text", {"text": "hola"}),
            _final("hecho", False),
        ]
    )

    await run_task(
        rig.deps(), _routed(model), text="pulsa y escribe", gate=rig.gate, service=rig.service
    )

    assert calls == ["click_at:0/0", "type_text:hola"]
    # The gate's decision rows say "allowed"; these two are the planner's outcome rows.
    outcomes = [row for row in rig.rows() if row["outcome"] != "allowed"]
    assert [row["tool"] for row in outcomes] == ["input.click_at", "input.type_text"]

    # The detail, verbatim — not the summary, and both halves the hint was added for.
    assert outcomes[0]["outcome"] == "aborted"
    assert outcomes[0]["detail"] == input_module.FAILSAFE_ABORT_MESSAGE
    assert outcomes[0]["detail"] != "input aborted by the mouse failsafe"
    detail = outcomes[0]["detail"]
    assert isinstance(detail, str)
    assert "screen corner" in detail and "retry" in detail

    # No detail on the observation: the summary is what the column records.
    assert outcomes[1]["outcome"] == "ok"
    assert outcomes[1]["detail"] == "typed 4 characters"


async def test_a_huge_observation_stays_valid_json_inside_the_budget(tmp_path: Path) -> None:
    """A tree or a stdout can be kilobytes; the model gets a bounded, parseable line."""
    observation = Observation(
        status="ok",
        summary="PowerShell exited 0",
        data={"stdout": "x" * 5000, "stderr": "y" * 3000},
    )
    rig = _rig(tmp_path, registry=_fake_registry([], observation=observation))
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [_call("uia.read_tree", {"window": "Notepad"}), _final("leído", True)],
        requests=requests,
    )

    await run_task(rig.deps(), _routed(model), text="lee", gate=rig.gate, service=rig.service)

    rendered = _tool_returns(requests[-1])[0]
    assert len(rendered) <= MAX_OBSERVATION_CHARS
    parsed = json.loads(rendered)  # never truncated mid-object
    assert parsed["status"] == "ok"
    assert parsed["summary"] == "PowerShell exited 0"


async def test_a_long_tree_keeps_its_head_instead_of_vanishing(tmp_path: Path) -> None:
    """A 200-line tree is cut to its head with a marker — the model never loses the controls."""
    lines = [f'Button "file {index}" [] (0,0,10,10)' for index in range(200)]
    observation = Observation(
        status="ok",
        summary="200 UIA lines from \"Notepad\"",
        data={"window": "Notepad", "lines": lines, "lineCount": 200, "truncated": False},
    )
    rig = _rig(tmp_path, registry=_fake_registry([], observation=observation))
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [_call("uia.read_tree", {"window": "Notepad"}), _final("leído", True)],
        requests=requests,
    )

    await run_task(rig.deps(), _routed(model), text="lee", gate=rig.gate, service=rig.service)

    rendered = _tool_returns(requests[-1])[0]
    assert len(rendered) <= MAX_OBSERVATION_CHARS
    data = json.loads(rendered)["data"]
    assert data["lines"][0] == lines[0]  # the head survives
    assert data["lines"][-1].startswith("… (+")  # and the cut is visible
    assert len(data["lines"]) < 200


async def test_a_denied_tool_returns_data_and_never_dispatches(tmp_path: Path) -> None:
    """3.6 (b): the denial is a ``{"denied": true}`` answer, audited, and nothing runs."""
    rig = _rig(tmp_path, computerControl=False)
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [_call("uia.click", {"window": "Notepad", "control": "Save"}), _final("no pude", False)],
        requests=requests,
    )

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(), _routed(model), text="guarda", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="no pude", ok=False)
    assert rig.calls == []  # dispatch never happened
    rows = rig.rows()
    assert [row["decision"] for row in rows] == ["denied"]
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["tool"] == "uia.click"

    answered = json.loads(_tool_returns(requests[-1])[0])
    assert answered["denied"] is True
    assert "switched off in Settings" in answered["reason"]
    # The panel shows the refusal, so the person can see what was not done.
    assert [event.name for event in events] == [TASK_STEP, TASK_DONE]
    assert events[0].payload["status"] == "denied"


async def test_an_approved_confirmation_lets_the_irreversible_step_run(tmp_path: Path) -> None:
    """The whole channel through the planner: ask, approve, run, and only then a step row."""
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_delete_registry(calls), timeout=5.0)
    service = rig.service
    model = _scripted([_call("fs.delete", {"path": "hola.txt"}), _final("borrado", True)])

    async def approve() -> None:
        for _ in range(400):
            if service.pending:
                assert service.resolve(service.pending[0].requestId, "approved") == "resolved"
                return
            await asyncio.sleep(0.005)
        raise AssertionError("the gate never asked for a confirmation")

    with rig.bus.subscribe() as queue:
        outcome, _ = await asyncio.gather(
            run_task(
                rig.deps(), _routed(model), text="borra hola.txt", gate=rig.gate, service=service
            ),
            approve(),
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="borrado", ok=True)
    assert calls == ["remove:hola.txt"]
    assert [event.name for event in events] == [
        PERMISSION_REQUEST,
        PERMISSION_RESOLVED,
        TASK_STEP,
        TASK_DONE,
    ]
    assert [row["decision"] for row in rig.rows()] == ["approved", "allow"]


async def test_a_refused_confirmation_is_reported_as_a_denial_not_an_error(
    tmp_path: Path,
) -> None:
    """An irreversible tool that the person (or the timeout) refuses is data, not an exception."""
    rig = _rig(tmp_path, registry=_delete_registry([]), timeout=0.05)
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [_call("fs.delete", {"path": "hola.txt"}), _final("no borré nada", False)],
        requests=requests,
    )

    outcome = await run_task(
        rig.deps(), _routed(model), text="borra hola.txt", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="no borré nada", ok=False)
    assert rig.rows()[-1]["decision"] == "timeout"
    answered = json.loads(_tool_returns(requests[-1])[0])
    assert answered == {"denied": True, "reason": "the user did not approve this action"}


# --------------------------------------------------------------------------- (c) the budget
#
# GR-020: the budget bounds *actions*, not calls. Reads (``uia.read``/``screen.capture``) are the
# first difference: the measured Notepad save needed thirteen calls, four of them reads, and the
# twelfth-call ceiling fired before ``enter``. GR-023 adds the second: a **refused** call never ran,
# so it is free too, and the loop bound that the old "denials are charged" rule provided moves to
# ``MAX_TASK_REFUSALS``. The 13th **action** must still stop the task with the same audit row and
# the same verbatim detail, and a refusal loop must still be bounded — by its own ceiling, with its
# own detail.


async def test_the_thirteenth_action_stops_the_task_with_a_budget_row(tmp_path: Path) -> None:
    """3.6 (c) as GR-020 amends it: ``MAX_TASK_STEPS`` actions, then ``StepBudgetExceeded``."""
    rig = _rig(tmp_path)
    # The same action forever: a model that never finishes must be stopped by the budget, not hope.
    model = _scripted([_call("uia.click", {"window": "Notepad", "control": "Save"})])

    assert MAX_TASK_STEPS == 12
    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(), _routed(model), text="bucle", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None
    assert len(rig.calls) == MAX_TASK_STEPS  # the 13th action never reached dispatch
    assert [event.name for event in events][-1] == TASK_ERROR
    assert events[-1].payload == {
        "taskId": "task-1",
        "detail": "step budget exhausted after 12 steps",
    }
    rows = rig.rows()
    assert rows[-1]["decision"] == "budget"
    assert rows[-1]["outcome"] == "budget"
    assert rows[-1]["step"] == MAX_TASK_STEPS + 1
    assert rows[-1]["detail"] == "step budget exhausted after 12 steps"


async def test_thirteen_reads_do_not_spend_the_budget(tmp_path: Path) -> None:
    """GR-020: discovery is free, so a read-heavy plan of 13 calls finishes.

    This is the measured shape of the Notepad save: launch, read, write, hotkey, read the dialog,
    write the field, verify, ``enter`` — 13 calls, of which the reads are what make the actions
    correct. Before GR-020 the twelfth call was refused and ``enter`` never arrived.
    """
    rig = _rig(tmp_path)
    reads = [_call("uia.read_tree", {"window": "Notepad"}) for _ in range(13)]
    model = _scripted([*reads, _final("guardado", True)])
    deps = rig.deps()

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="guarda", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="guardado", ok=True)
    assert len(rig.calls) == 13, "every read ran"
    assert deps.steps.count == 13, "the panel numbers every call"
    assert deps.steps.actions == 0, "no action was taken, so no step was spent"
    assert [event.name for event in events][-1] == TASK_DONE
    assert events[-1].payload == {"taskId": "task-1", "ok": True, "steps": 13}
    assert all(row["decision"] != "budget" for row in rig.rows())


async def test_thirteen_free_reads_and_one_action_complete(tmp_path: Path) -> None:
    """GR-023's exact clause: 13 read-only free calls plus 1 charged call still finish.

    The point is the *sum*, not either half: a plan may look as much as it needs and still have its
    twelve actions. A model that read thirteen times before its first click is exactly the Explorer
    shape the live runs measured.
    """
    rig = _rig(tmp_path)
    reads = [_call("uia.read_tree", {"window": "File Explorer"}) for _ in range(13)]
    model = _scripted(
        [*reads, _call("uia.click", {"window": "File Explorer", "control": "New folder"}), _final()]
    )
    deps = rig.deps()

    outcome = await run_task(
        deps, _routed(model), text="crea una carpeta", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="done", ok=True)
    assert deps.steps.count == 14
    assert deps.steps.actions == 1, "one mutating call, thirteen free reads"
    assert deps.steps.refusals == 0
    assert all(row["decision"] != "budget" for row in rig.rows())


async def test_a_read_heavy_plan_of_thirteen_calls_completes(tmp_path: Path) -> None:
    """The delivered plan mixes both: 8 reads and 5 actions in 13 calls, and it finishes.

    The counts are the contract, not the tools: the five actions are five of the twelve steps, and
    the eight reads cost nothing (GR-020).
    """
    rig = _rig(tmp_path)
    script: list[ModelResponse] = []
    for _ in range(4):
        script.append(_call("uia.read_tree", {"window": "Save As"}))
        script.append(_call("uia.read_tree", {"window": "Notepad"}))
        script.append(_call("uia.click", {"window": "Save As", "control": "Save"}))
    script.append(_call("uia.click", {"window": "Notepad", "control": "Save"}))
    assert len(script) == 13
    model = _scripted([*script, _final("guardado", True)])
    deps = rig.deps()

    outcome = await run_task(
        deps, _routed(model), text="guarda hola.txt", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="guardado", ok=True), "13 calls, 5 actions"
    assert deps.steps.count == 13
    assert deps.steps.actions == 5
    assert len(rig.calls) == 13


async def test_twenty_refusals_stop_at_the_refusal_ceiling_not_the_action_ceiling(
    tmp_path: Path,
) -> None:
    """GR-023: a refusal is free, so its bound is ``MAX_TASK_REFUSALS`` — not the action budget.

    The model is given twenty refused calls, alternating a mutating tool and a read-only one: the
    capability must not matter any more, because neither call ran. Before, this loop spent the
    twelve actions and died as ``step budget exhausted``; now it spends **no** actions, stops at the
    refusal ceiling, and says so in its own words. The gate's ``denied`` row is still written for
    every one of them, so the trail shows six decisions and then the stop they bought.
    """
    rig = _rig(tmp_path, computerControl=False)
    script = [
        _call(
            "uia.click" if index % 2 == 0 else "uia.read_tree",
            {"window": "Notepad", "control": "Save"} if index % 2 == 0 else {"window": "Notepad"},
        )
        for index in range(20)
    ]
    model = _scripted([*script, _final("no hice nada", False)])
    deps = rig.deps()

    assert MAX_TASK_REFUSALS == 6
    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="bucle denegado", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None, "the refusal ceiling is a hard stop, not a result the model may claim"
    assert deps.steps.actions == 0, "a refusal never ran, so it never spent an action"
    assert deps.steps.refusals == MAX_TASK_REFUSALS
    assert deps.steps.count == MAX_TASK_REFUSALS, "the loop stopped on the sixth refusal"
    assert rig.calls == [], "nothing was dispatched"
    assert [event.name for event in events][-1] == TASK_ERROR
    assert events[-1].payload == {
        "taskId": "task-1",
        "detail": "refused 6 times without acting — stopping (the last was uia.read_tree)",
    }
    rows = rig.rows()
    assert [row["decision"] for row in rows] == ["denied"] * MAX_TASK_REFUSALS + ["budget"]
    assert rows[-1]["outcome"] == "budget"
    assert rows[-1]["step"] == MAX_TASK_REFUSALS
    assert rows[-1]["detail"] == events[-1].payload["detail"]


# ------------------------------------------------------------------ GR-021: the shell's free reads
#
# The measured failure (node 5.1(b), third pass): the Explorer rename spent four or five allowlisted
# read-only cmdlets, then the action budget cut it one charged action short of the rename, although
# the folder itself had been created. GR-021 makes an allowlisted read-only `shell.run` free — it
# only looks — while everything mutating, every refusal and `shell.run_irreversible` stay charged.


def _spec(registry: Registry, name: str) -> ToolSpec:
    """One spec by name (asserting it exists, for the type checker and the reader)."""
    spec = registry.get(name)
    assert spec is not None, name
    return spec


def test_the_charge_rule_is_one_predicate_over_the_shipped_specs() -> None:
    """The rule, stated once: only an allowlisted read-only ``shell.run`` is free.

    Every case is the *shipped* definition (names, capabilities, the irreversible flag) so the test
    cannot pass against a registry that only looks like the product's.
    """
    registry = default_registry()
    run = _spec(registry, "shell.run")
    confirmed = _spec(registry, "shell.run_irreversible")

    # Read-only and allowlisted: free, exactly like a tree read.
    assert planner_module._charged(run, {"cmdlet": "Get-Item C:\\hola.txt"}) is False
    assert planner_module._charged(run, {"cmdlet": "Test-Path C:\\hola.txt"}) is False
    # Mutating, injected, blank or missing: charged *if it runs* — the pre-gate predicate has to
    # treat a command outside the read-only table as the action it is asking to be, otherwise the
    # 13th `Remove-Item` would slip past the ceiling. The tool's own refusal then makes the call
    # free again (GR-023), which is what the next two tests measure.
    assert planner_module._charged(run, {"cmdlet": "Remove-Item C:\\hola.txt"}) is True
    assert planner_module._charged(run, {"cmdlet": "Get-Item x; Remove-Item y"}) is True
    assert planner_module._charged(run, {"cmdlet": "Get-Item x | Remove-Item"}) is True
    assert planner_module._charged(run, {"cmdlet": ""}) is True
    assert planner_module._charged(run, {}) is True
    # The confirmed path never becomes free, whatever the command reads like.
    assert planner_module._charged(confirmed, {"cmdlet": "Get-Item C:\\hola.txt"}) is True
    # And the rest of the rule is untouched.
    assert planner_module._charged(_spec(registry, "uia.click"), {"window": "w", "control": "c"})
    assert planner_module._charged(_spec(registry, "uia.read_tree"), {"window": "w"}) is False
    assert planner_module._charged(_spec(registry, "app.launch"), {"name": "notepad"}) is True


async def test_thirteen_read_only_shell_calls_do_not_spend_the_budget(tmp_path: Path) -> None:
    """GR-021: the measured Explorer shape — many lookups, then the rename — fits.

    Before: four or five ``Get-*`` queries were charged, and the task was cut one action short.
    After: thirteen lookups cost nothing, ``uia.act`` still does, and the task finishes.
    """
    calls: list[str] = []
    registry = _shell_registry(calls)
    for spec in default_registry().specs():
        if spec.name in {"uia.click", "uia.read_tree"}:
            registry.register(spec)
    rig = _rig(tmp_path, registry=registry)
    script = [
        _call("shell.run", {"cmdlet": f"Get-Item C:\\folder\\file{index}.txt"})
        for index in range(13)
    ]
    model = _scripted([*script, _final("listado", True)])
    deps = rig.deps()

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="renombra la carpeta", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="listado", ok=True)
    assert len(calls) == 13, "every lookup ran"
    assert deps.steps.count == 13, "the panel still numbers every call"
    assert deps.steps.actions == 0, "an allowlisted read-only cmdlet is not an action"
    assert events[-1].payload == {"taskId": "task-1", "ok": True, "steps": 13}
    assert all(row["decision"] != "budget" for row in rig.rows())


async def test_the_thirteenth_mutating_shell_command_stops_the_task_with_the_verbatim_detail(
    tmp_path: Path,
) -> None:
    """The 3.6(c) guarantee is unchanged for a command that **runs**: the 13th raises, with its row.

    ``Remove-Item`` is outside the read-only allowlist, so :func:`_charged` treats each call as an
    action and the pre-gate check stops the thirteenth. The stub runs (``refused=False``), which is
    the case GR-023 keeps charged: it executed, so it spends. The next test is the same plan where
    the allowlist refuses instead — free, and bounded by the refusal ceiling.
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_shell_registry(calls))
    model = _scripted([_call("shell.run", {"cmdlet": "Remove-Item C:\\hola.txt"})])
    deps = rig.deps()

    assert MAX_TASK_STEPS == 12
    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="borra hola.txt", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None
    assert len(calls) == MAX_TASK_STEPS, "the 13th mutating call never reached dispatch"
    assert deps.steps.actions == MAX_TASK_STEPS, "every executed mutating call was charged"
    assert deps.steps.refusals == 0
    assert [event.name for event in events][-1] == TASK_ERROR
    assert events[-1].payload == {
        "taskId": "task-1",
        "detail": "step budget exhausted after 12 steps",
    }
    rows = rig.rows()
    assert rows[-1]["decision"] == "budget"
    assert rows[-1]["outcome"] == "budget"
    assert rows[-1]["step"] == MAX_TASK_STEPS + 1
    assert rows[-1]["detail"] == "step budget exhausted after 12 steps"
    assert rows[-1]["tool"] == "shell.run"


async def test_a_shell_allowlist_refusal_is_free_and_stops_at_the_refusal_ceiling(
    tmp_path: Path,
) -> None:
    """GR-023: the tool refused, so nothing spawned, so nothing is charged — but it is still bound.

    The measured Explorer plan spent two of its twelve charges on exactly this (an
    ``[Environment]::`` call and a ``|`` pipeline): the gate allowed them and
    :func:`allice_core.control.shell.run` refused them before PowerShell ever started. That is a
    refusal like the gate's, so it costs no action and counts against ``MAX_TASK_REFUSALS``; the
    loop cannot run forever, it just stops for the honest reason. Every one of those steps still
    audits ``decision="denied"``.
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_shell_registry(calls, refused=True))
    model = _scripted([_call("shell.run", {"cmdlet": "Remove-Item C:\\hola.txt"})])
    deps = rig.deps()

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="borra hola.txt", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None
    assert len(calls) == MAX_TASK_REFUSALS, "the refusal ceiling stopped it, not the action budget"
    assert deps.steps.actions == 0, "the tool refused before anything ran"
    assert deps.steps.refusals == MAX_TASK_REFUSALS
    assert [event.name for event in events][-1] == TASK_ERROR
    assert events[-1].payload["detail"] == (
        "refused 6 times without acting — stopping (the last was shell.run)"
    )
    rows = rig.rows()
    # One gate row per refusal — and, for the tool's own refusal, its outcome row too: the gate
    # allowed the call and the shell refused the work (GR-020 rider 3), so `allow` + `denied` is
    # the honest pair. Every refusal says `denied` somewhere, and then the stop says `budget`.
    decisions = [row["decision"] for row in rows]
    assert decisions == ["allow", "denied"] * MAX_TASK_REFUSALS + ["budget"], decisions
    assert rows[-1]["detail"] == events[-1].payload["detail"]


async def test_a_gate_denied_read_only_shell_call_is_free_but_never_unbounded(
    tmp_path: Path,
) -> None:
    """A gate refusal is free whatever the capability — and the refusal ceiling is what bounds it.

    With computer control switched off every call is refused before dispatch. Before GR-023 that
    cost an action per refusal; now it costs none, and a model that loops on ``Get-Item`` is stopped
    by the refusal count instead of by the action budget it was never spending.
    """
    rig = _rig(tmp_path, registry=_shell_registry([]), computerControl=False)
    model = _scripted([_call("shell.run", {"cmdlet": "Get-Item C:\\hola.txt"})])
    deps = rig.deps()

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="bucle", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None
    assert deps.steps.actions == 0, "a refusal never ran, so it spent no action"
    assert deps.steps.refusals == MAX_TASK_REFUSALS
    assert deps.steps.count == MAX_TASK_REFUSALS
    assert [event.name for event in events][-1] == TASK_ERROR
    assert events[-1].payload["detail"] == (
        "refused 6 times without acting — stopping (the last was shell.run)"
    )


async def test_an_approved_irreversible_shell_command_still_costs_a_step(tmp_path: Path) -> None:
    """``shell.run_irreversible`` is never free, even when its command is a read.

    The exemption is about the *tool*, not about how the command reads: the confirmed path keeps its
    cost, so a model cannot launder a mutating action into a free lookup by confirming "Get-Date".
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_shell_registry(calls), timeout=5.0)
    service = rig.service
    model = _scripted(
        [_call("shell.run_irreversible", {"cmdlet": "Get-Date"}), _final("hecho", True)]
    )
    deps = rig.deps()

    async def approve() -> None:
        for _ in range(400):
            if service.pending:
                assert service.resolve(service.pending[0].requestId, "approved") == "resolved"
                return
            await asyncio.sleep(0.005)
        raise AssertionError("the gate never asked for a confirmation")

    with rig.bus.subscribe() as queue:
        outcome, _ = await asyncio.gather(
            run_task(deps, _routed(model), text="mira la fecha", gate=rig.gate, service=service),
            approve(),
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="hecho", ok=True)
    assert calls == ["irreversible:Get-Date"]
    assert deps.steps.actions == 1, "the confirmed path is an action however its command reads"
    assert [event.name for event in events] == [
        PERMISSION_REQUEST,
        PERMISSION_RESOLVED,
        TASK_STEP,
        TASK_DONE,
    ]


# --------------------------------------------------------------- GR-031: a failure is free too
#
# The fourth live pass measured the last of the waste: 2 of 12 charges in (b) and 1 of 12 in (g)
# were ``uia.click`` calls that answered ``status="error"`` — locator misses against invented
# ``ListItem`` names, and the zero-area ``Desktop`` item — so nothing was clicked and nothing should
# have been charged. A failure is now free exactly as a refusal is (GR-023), and the loop bound that
# freedom gives up is ``MAX_TASK_ERRORS``, a ceiling of its own with its own audit row and detail.
# Everything the outcome does *not* say "nothing ran" about keeps its charge — ``timeout`` above
# all, because a click whose window stopped answering may well have landed.


def _mixed_registry(calls: list[str], *, click_status: str = "error") -> Registry:
    """The three tools the GR-031 cases need, recording every dispatch.

    ``uia.click`` is the one that fails, and it fails the way the live runs did:
    ``click_status="error"`` **raises**, which ``Registry.dispatch`` turns into
    ``Observation(status="error")`` — so the tests prove the rule reads the *status* and not a flag
    (neither ``target_missing`` nor ``emptyRect`` is set here). ``click_status="timeout"`` is the
    shape that must stay charged.

    ``input.hotkey`` is the mutating call that succeeds, and ``uia.read_tree`` the read that is free
    whatever it answers: the two controls the action budget has always had.
    """

    async def read_tree(window: str) -> Observation:
        calls.append(f"read_tree:{window}")
        return Observation(status="ok", summary=f'1 UIA line from "{window}"')

    async def click(window: str, control: str) -> Observation:
        calls.append(f"click:{window}/{control}")
        if click_status == "timeout":
            return Observation(status="timeout", summary="the window stopped answering")
        raise ValueError(f'no control matches "{control}" in "{window}"')

    async def hotkey(keys: list[str]) -> Observation:
        calls.append(f"hotkey:{'+'.join(keys)}")
        return Observation(status="ok", summary="pressed")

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
    registry.register(
        ToolSpec(
            name="input.hotkey",
            description="Press a key chord.",
            capabilities=frozenset({"input.send"}),
            callable=hotkey,
        )
    )
    return registry


#: A locator the live model kept inventing: the name of a ``ListItem`` that is not on the desktop.
INVENTED_LOCATOR: dict[str, object] = {
    "window": "File Explorer",
    "control": 'ListItem "sp6_51_a"',
}


def test_the_post_call_charge_reads_the_outcome_and_nothing_else() -> None:
    """GR-031: ``_spent`` is the capability rule *and* the outcome — table-driven over both.

    The point of the table is the boundary: ``denied`` and ``error`` are free because nothing ran,
    and every other outcome — ``timeout`` most of all — stays charged, because a call that timed out
    may have acted. A read is free whatever it answered: it was never an action to begin with.
    """
    registry = default_registry()
    click = _spec(registry, "uia.click")
    read = _spec(registry, "uia.read_tree")
    run = _spec(registry, "shell.run")
    confirmed = _spec(registry, "shell.run_irreversible")
    args: dict[str, object] = {"window": "w", "control": "c"}

    charged: tuple[ObservationStatus, ...] = ("ok", "timeout", "aborted", "unavailable")
    for status in charged:
        outcome = Observation(status=status, summary="s")
        assert planner_module._spent(click, args, outcome) is True
    for status in ("denied", "error"):
        outcome = Observation(status=status, summary="s")
        assert planner_module._spent(click, args, outcome) is False

    for status in (*charged, "denied", "error"):
        outcome = Observation(status=status, summary="s")
        assert planner_module._spent(read, {"window": "w"}, outcome) is False, (
            f"a read is not an action, even when it answered {status}"
        )

    # GR-021's split survives: the allowlisted lookup is free, the confirmed path is charged when it
    # runs — and freed by a refusal or a failure like every other call, because nothing ran.
    lookup = Observation(status="ok", summary="s")
    failure = Observation(status="error", summary="s")
    assert planner_module._spent(run, {"cmdlet": "Get-Item x"}, lookup) is False
    assert planner_module._spent(confirmed, {"cmdlet": "Get-Date"}, lookup) is True
    assert planner_module._spent(confirmed, {"cmdlet": "Get-Date"}, failure) is False


async def test_three_failures_and_twelve_actions_all_fit_in_one_task(tmp_path: Path) -> None:
    """GR-031 (a): the probe the fifth attempt rests on — 3 failing calls cost nothing.

    The script is a 15-call plan: three ``uia.click`` calls that fail on an invented ``ListItem``
    (the measured shape), then twelve mutating calls that run. It must finish with
    ``actions == MAX_TASK_STEPS`` — the full budget spent, none of it on the failures — and the
    three failures must still be numbered, audited and announced.
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_mixed_registry(calls))
    script = [_call("uia.click", INVENTED_LOCATOR) for _ in range(3)]
    script += [_call("input.hotkey", {"keys": ["enter"]}) for _ in range(MAX_TASK_STEPS)]
    model = _scripted([*script, _final("carpeta renombrada", True)])
    deps = rig.deps()

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="renombra la carpeta", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="carpeta renombrada", ok=True)
    assert len(script) == MAX_TASK_STEPS + 3
    assert len(calls) == MAX_TASK_STEPS + 3, "every call reached dispatch"
    assert deps.steps.count == MAX_TASK_STEPS + 3, "the panel still numbers every call"
    assert deps.steps.errors == 3
    assert deps.steps.actions == MAX_TASK_STEPS, "twelve actions — the three failures cost none"
    assert deps.steps.refusals == 0
    # Visible, exactly as before: three error rows in the panel and an `error` outcome per call.
    statuses = [event.payload["status"] for event in events if event.name == TASK_STEP]
    assert statuses.count("error") == 3
    assert [event.name for event in events][-1] == TASK_DONE
    assert [row["outcome"] for row in rig.rows()].count("error") == 3
    assert all(row["decision"] != "budget" for row in rig.rows())


async def test_the_seventh_failure_ends_the_task_with_its_own_budget_row(tmp_path: Path) -> None:
    """GR-031 (b): the failure ceiling — a free failure is not an unbounded one.

    The model is given one failing call forever. It stops on the sixth, with no action spent, its
    own ``budget`` row, and a detail that names the tool that kept failing — the same shape GR-023's
    refusal ceiling uses, so the trail and the panel keep one schema for "a count ended this task".
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_mixed_registry(calls))
    model = _scripted([_call("uia.click", INVENTED_LOCATOR)])
    deps = rig.deps()

    assert MAX_TASK_ERRORS == 6
    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="bucle de fallos", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None, "the failure ceiling is a hard stop, not a result the model may claim"
    assert deps.steps.actions == 0, "a failed call did nothing, so it never spent an action"
    assert deps.steps.errors == MAX_TASK_ERRORS
    assert deps.steps.count == MAX_TASK_ERRORS, "the loop stopped on the sixth failure"
    assert deps.steps.refusals == 0, "a failure is not a refusal: the two counts are separate"
    assert len(calls) == MAX_TASK_ERRORS, "the seventh failure never dispatched"
    assert [event.name for event in events][-1] == TASK_ERROR
    assert events[-1].payload == {
        "taskId": "task-1",
        "detail": "failed 6 times without acting — stopping (the last was uia.click)",
    }

    rows = rig.rows()
    # Two rows per failed call — the gate allowed it, then the tool's own `error` — then the stop.
    assert [row["decision"] for row in rows] == ["allow"] * (2 * MAX_TASK_ERRORS) + ["budget"]
    assert [row["outcome"] for row in rows] == ["allowed", "error"] * MAX_TASK_ERRORS + ["budget"]
    assert rows[-1]["step"] == MAX_TASK_ERRORS
    assert rows[-1]["detail"] == events[-1].payload["detail"]
    assert rows[-1]["tool"] == "uia.click"


async def test_a_refusal_and_a_failure_are_counted_separately_and_both_stay_free(
    tmp_path: Path,
) -> None:
    """GR-031 (c): the refusal ceiling is untouched — and the two counts never absorb each other.

    One task spends one refusal (an irreversible delete the person never answers, so the gate's
    timeout refuses it), one failure (an invented locator) and one real action. Both free calls cost
    nothing, each lands in its own count, and the action is the only charge.
    """
    calls: list[str] = []

    async def remove(path: str) -> Observation:
        calls.append(f"remove:{path}")
        return Observation(status="ok", summary="deleted")

    registry = _mixed_registry(calls)
    registry.register(
        ToolSpec(
            name="fs.delete",
            description="Delete a file.",
            capabilities=frozenset({"fs.delete"}),
            callable=remove,
            irreversible=True,
            destructive=True,
        )
    )
    rig = _rig(tmp_path, registry=registry, timeout=0.05)
    model = _scripted(
        [
            _call("fs.delete", {"path": "hola.txt"}),
            _call("uia.click", INVENTED_LOCATOR),
            _call("input.hotkey", {"keys": ["enter"]}),
            _final("hecho", True),
        ]
    )
    deps = rig.deps()

    outcome = await run_task(
        deps, _routed(model), text="borra y renombra", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="hecho", ok=True)
    assert deps.steps.refusals == 1
    assert deps.steps.errors == 1
    assert deps.steps.actions == 1, "only the hotkey ran"
    assert calls == ["click:File Explorer/ListItem \"sp6_51_a\"", "hotkey:enter"]
    assert [row["decision"] for row in rig.rows()] == [
        "timeout",  # the gate refused the delete; it never dispatched
        "allow",
        "allow",  # the gate allowed the click; the tool failed
        "allow",
        "allow",  # the hotkey ran
    ]
    assert [row["outcome"] for row in rig.rows()] == [
        "denied",  # a timeout is recorded as the refusal it is (`gate._OUTCOME`)
        "allowed",
        "error",
        "allowed",
        "ok",
    ]
    assert all(row["decision"] != "budget" for row in rig.rows())


async def test_a_mutating_call_that_timed_out_is_still_charged(tmp_path: Path) -> None:
    """GR-031 (d): only ``error`` is free — a timeout may have acted, so it keeps its charge.

    This is the boundary the ruling drew and this change must not widen: a click whose window
    stopped answering is exactly the case where "nothing ran" cannot be claimed.
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_mixed_registry(calls, click_status="timeout"))
    model = _scripted(
        [
            _call("uia.read_tree", {"window": "File Explorer"}),
            _call("uia.click", {"window": "File Explorer", "control": "New folder"}),
            _call("input.hotkey", {"keys": ["enter"]}),
            _final("hecho", False),
        ]
    )
    deps = rig.deps()

    outcome = await run_task(
        deps, _routed(model), text="crea una carpeta", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="hecho", ok=False)
    assert deps.steps.actions == 2, "the read is free; the timeout and the hotkey are not"
    assert deps.steps.errors == 0, "a timeout is not a failure that provably did nothing"
    assert deps.steps.refusals == 0
    assert calls == [
        "read_tree:File Explorer",
        "click:File Explorer/New folder",
        "hotkey:enter",
    ]


# --------------------------------------------- GR-023: the two measured plans, re-costed
#
# The ruling's (d) asks for arithmetic, not a guess: the two live plans are replayed call by call
# against the *shipped* declarations (names, capabilities, flags — only the dispatch is a stub), and
# the charged count each one produces is asserted against the ceiling. Refusals are free, the
# degenerate zero-area item is never offered, and the numbers below are what the audit rows add up
# to once both fixes are in.

#: Scenario (b)'s measured plan — 24 calls in the final run — minus the one call fix (c) removes:
#: step 4, ``uia.click("File Explorer", "Desktop")``, the degenerate ``TreeItem "Desktop"`` that
#: reported ``(0,0,0,0)``. ``uia_tree`` no longer renders it, so the model never sees it to try it,
#: and the charged action it cost is gone with it (GR-023 b).
#:
#: **Charged (10).** ``app.launch`` · ``uia.click`` Address · ``input.type_text`` ·
#: ``input.hotkey`` enter · ``uia.click`` Address · ``input.type_text`` · ``input.hotkey`` enter ·
#: ``uia.click`` "New folder" · ``input.type_text`` ``sp6_51_a`` · ``input.hotkey`` enter — that
#: last ``enter`` being the call the budget denied, which is the whole point of the pass.
#:
#: **Free (11).** ``uia.list_windows`` 3 · ``uia.read_tree`` 4 (one of them the recoverable read
#: that came back ``target_missing``) · ``Get-ChildItem`` · ``Test-Path`` 2 · ``Resolve-Path``.
#:
#: **Refused, and free (2).** ``[Environment]::GetFolderPath('Desktop')`` and the
#: ``Get-ItemProperty … | Select-Object`` pipeline: both outside the read-only allowlist, so the
#: shell refused them before PowerShell started.
#:
#: 10 charged against ``MAX_TASK_STEPS = 12`` leaves **two actions of headroom**.
EXPLORER_PLAN: list[tuple[str, dict[str, object]]] = [
    ("app.launch", {"name": "explorer"}),
    ("uia.list_windows", {}),
    ("uia.read_tree", {"window": "File Explorer"}),
    ("uia.click", {"window": "File Explorer", "control": "Address"}),
    ("input.type_text", {"text": "C:\\Users\\Luis\\Desktop"}),
    ("input.hotkey", {"keys": ["enter"]}),
    ("shell.run", {"cmdlet": "[Environment]::GetFolderPath('Desktop')"}),
    ("uia.read_tree", {"window": "File Explorer"}),
    ("uia.list_windows", {}),
    ("shell.run", {"cmdlet": "Get-ChildItem Users -Directory"}),
    ("shell.run", {"cmdlet": "Test-Path $env:USERPROFILE\\Desktop"}),
    ("shell.run", {"cmdlet": "Get-ItemProperty $env:USERPROFILE | Select-Object Name"}),
    ("shell.run", {"cmdlet": "Resolve-Path $env:USERPROFILE\\Desktop"}),
    ("shell.run", {"cmdlet": "Test-Path sp6_51_a"}),
    ("uia.click", {"window": "Public Desktop", "control": "Address"}),
    ("input.type_text", {"text": "C:\\Users\\Public\\Desktop"}),
    ("input.hotkey", {"keys": ["enter"]}),
    ("uia.list_windows", {}),
    ("uia.read_tree", {"window": "Desktop"}),
    ("uia.click", {"window": "Desktop", "control": "New folder"}),
    ("uia.read_tree", {"window": "Desktop"}),
    ("input.type_text", {"text": "sp6_51_a"}),
    ("input.hotkey", {"keys": ["enter"]}),
]

#: Scenario (g)'s measured plan — 22 calls — with the same subtraction (its step 19 was the same
#: degenerate ``Desktop`` click) plus the two calls the budget denied: the address-bar ``enter`` and
#: ``app.launch("calculadora")``, the third application the run never reached.
#:
#: **Charged (11).** Notepad: ``app.launch`` · ``uia.set_text`` · ``ctrl+s`` · ``uia.set_text``
#: (File name) · ``uia.set_text`` (path) · ``enter``. Explorer: ``app.launch`` · ``ctrl+l`` ·
#: ``input.type_text`` · ``enter``. Calculator: ``app.launch`` — the step that makes it three apps.
#:
#: **Free (9).** ``uia.list_windows`` 3 · ``uia.read_tree`` 4 · ``Test-Path`` 2.
#:
#: **Refused, and free (2).** The same two shell shapes as (b).
#:
#: 11 charged against ``MAX_TASK_STEPS = 12`` leaves **one action of headroom**.
THREE_APP_PLAN: list[tuple[str, dict[str, object]]] = [
    ("app.launch", {"name": "bloc de notas"}),
    ("uia.list_windows", {}),
    ("uia.read_tree", {"window": "Untitled - Notepad"}),
    ("uia.set_text", {"window": "Untitled - Notepad", "control": "Text Editor", "text": "hola"}),
    ("input.hotkey", {"keys": ["ctrl", "s"]}),
    ("uia.list_windows", {}),
    ("uia.read_tree", {"window": "Untitled - Notepad"}),
    ("shell.run", {"cmdlet": "[Environment]::GetFolderPath('Desktop')"}),
    ("uia.read_tree", {"window": "Save As"}),
    ("uia.set_text", {"window": "Save As", "control": "File name:", "text": "tres_apps.txt"}),
    ("shell.run", {"cmdlet": "Get-ChildItem $env:USERPROFILE | Select-Object Name"}),
    ("shell.run", {"cmdlet": "Test-Path $env:USERPROFILE\\Desktop"}),
    ("uia.set_text", {"window": "Save As", "control": "File name:", "text": "C:\\Users\\tres.txt"}),
    ("input.hotkey", {"keys": ["enter"]}),
    ("shell.run", {"cmdlet": "Test-Path $env:USERPROFILE\\Desktop\\tres_apps.txt"}),
    ("app.launch", {"name": "explorer"}),
    ("uia.list_windows", {}),
    ("uia.read_tree", {"window": "File Explorer"}),
    ("input.hotkey", {"keys": ["ctrl", "l"]}),
    ("input.type_text", {"text": "C:\\Users\\Luis\\Desktop"}),
    ("input.hotkey", {"keys": ["enter"]}),
    ("app.launch", {"name": "calculadora"}),
]


def _shipped(name: str, stub: Callable[..., object]) -> ToolSpec:
    """One *shipped* declaration with a stub in place of its primitive.

    The arithmetic is a property of the declarations — which capability a call carries, which spec
    is irreversible, which cmdlet the allowlist accepts — so the replay borrows all of them from
    ``default_registry()`` and replaces only the dispatch. Re-typing the names by hand here would
    turn "the measured plan fits" into a claim about the test.
    """
    spec = _spec(default_registry(), name)
    return ToolSpec(
        name=spec.name,
        description=spec.description,
        capabilities=spec.capabilities,
        callable=stub,
        irreversible=spec.irreversible,
        destructive=spec.destructive,
    )


def _measured_registry(calls: list[str]) -> Registry:
    """The tools both plans used, recording every dispatch instead of touching a desktop."""

    async def launch(name: str) -> Observation:
        calls.append(f"app.launch:{name}")
        return Observation(status="ok", summary=f"started {name}")

    async def list_windows() -> Observation:
        calls.append("uia.list_windows")
        return Observation(status="ok", summary="7 top-level windows", data={"windows": []})

    async def read_tree(window: str) -> Observation:
        calls.append(f"uia.read_tree:{window}")
        return Observation(
            status="ok",
            summary=f'8 UIA lines from "{window}"',
            data={"window": window, "lines": [f'Window "{window}" [] (0,0,800,600)']},
        )

    async def click(window: str, control: str) -> Observation:
        calls.append(f"uia.click:{window}/{control}")
        return Observation(status="ok", summary=f'clicked "{control}"', data={"clicked": True})

    async def set_text(window: str, control: str, text: str) -> Observation:
        calls.append(f"uia.set_text:{window}/{control}")
        return Observation(status="ok", summary="wrote", data={"chars": len(text)})

    async def type_text(text: str) -> Observation:
        calls.append("input.type_text")
        return Observation(status="ok", summary="typed")

    async def hotkey(keys: list[str]) -> Observation:
        calls.append(f"input.hotkey:{'+'.join(keys)}")
        return Observation(status="ok", summary="pressed")

    async def run(cmdlet: str) -> Observation:
        calls.append(f"shell.run:{cmdlet}")
        if not shell_module.is_allowlisted(cmdlet):
            # The shipped allowlist's refusal: it answers before PowerShell starts, so nothing ran
            # — the exact shape the two live plans spent two charges on (GR-023 a).
            return Observation(
                status="denied",
                summary="the command is outside the read-only allowlist",
                data={"allowlisted": False},
            )
        return Observation(status="ok", summary="read-only command ran", data={"exitCode": 0})

    registry = Registry()
    registry.register(_shipped("app.launch", launch))
    registry.register(_shipped("uia.list_windows", list_windows))
    registry.register(_shipped("uia.read_tree", read_tree))
    registry.register(_shipped("uia.click", click))
    registry.register(_shipped("uia.set_text", set_text))
    registry.register(_shipped("input.type_text", type_text))
    registry.register(_shipped("input.hotkey", hotkey))
    registry.register(_shipped("shell.run", run))
    return registry


def _plan(plan: list[tuple[str, dict[str, object]]]) -> list[ModelResponse]:
    """A plan as the model's script, one tool call per request."""
    return [_call(tool, args) for tool, args in plan]


async def test_the_measured_explorer_plan_fits_the_action_ceiling(tmp_path: Path) -> None:
    """GR-023 (d): scenario (b)'s audited plan costs 10 of the 12 actions, so the ceiling stays.

    The two fixes that buy it are visible in the counts: the two shell refusals cost nothing
    (``refusals == 2``, ``actions`` unaffected), and the degenerate ``Desktop`` click is not in the
    plan at all because the tree no longer renders it. The call the live run was denied — the
    rename's ``enter`` — is the last charged action and it runs.
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_measured_registry(calls))
    model = _scripted([*_plan(EXPLORER_PLAN), _final("carpeta creada y renombrada", True)])
    deps = rig.deps()

    outcome = await run_task(
        deps,
        _routed(model),
        text="crea en el escritorio una carpeta sp6_51_a",
        gate=rig.gate,
        service=rig.service,
    )

    assert outcome == TaskOutcome(summary="carpeta creada y renombrada", ok=True)
    assert len(EXPLORER_PLAN) == 23
    assert deps.steps.count == 23, "every call is numbered"
    assert deps.steps.actions == 10, "the charged calls are the ten listed above"
    assert deps.steps.refusals == 2, "the two shell refusals are free"
    assert deps.steps.actions <= MAX_TASK_STEPS - 1, "at least one action of headroom"
    assert calls[-1] == "input.hotkey:enter", "the rename's enter is the call that now runs"
    assert all(row["decision"] != "budget" for row in rig.rows())


async def test_the_measured_three_app_plan_fits_the_action_ceiling(tmp_path: Path) -> None:
    """GR-023 (d): scenario (g)'s audited plan costs 11 of the 12 actions, so the ceiling stays.

    One action of headroom, and it is the one the run was missing: ``app.launch("calculadora")``,
    the third application, is the last charged call and the task completes.
    """
    calls: list[str] = []
    rig = _rig(tmp_path, registry=_measured_registry(calls))
    model = _scripted([*_plan(THREE_APP_PLAN), _final("tres aplicaciones", True)])
    deps = rig.deps()

    outcome = await run_task(
        deps,
        _routed(model),
        text="tres aplicaciones en una tarea",
        gate=rig.gate,
        service=rig.service,
    )

    assert outcome == TaskOutcome(summary="tres aplicaciones", ok=True)
    assert len(THREE_APP_PLAN) == 22
    assert deps.steps.count == 22
    assert deps.steps.actions == 11, "the charged calls are the eleven listed above"
    assert deps.steps.refusals == 2
    assert deps.steps.actions <= MAX_TASK_STEPS - 1, "at least one action of headroom"
    assert calls[-1] == "app.launch:calculadora", "the third app is the call that now runs"
    assert all(row["decision"] != "budget" for row in rig.rows())


# ------------------------------------------------------------------ GR-020 rider 3: the audit rows
#
# Two measured defects in one place: a shell refusal claimed an approval that never happened, and a
# write step's masked text left the trail unable to say whether anything was written.


async def test_a_tool_refusal_is_audited_as_denied_not_as_an_approval(tmp_path: Path) -> None:
    """Before: ``decision:"allow"`` + ``outcome:"denied"``; after: ``decision:"denied"``.

    ``shell.run`` refuses a command outside the read-only allowlist *after* the gate allowed the
    call, and the outcome row used to copy the gate's word for it — a refusal recorded as an
    approval (measured, node 5.1(b) steps 9 and 6). Nothing is spawned: the allowlist answers first.
    """
    rig = _rig(tmp_path, registry=default_registry())
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [
            _call("shell.run", {"cmdlet": "Remove-Item hola.txt"}),
            _final("no pude borrar", False),
        ],
        requests=requests,
    )

    outcome = await run_task(
        rig.deps(), _routed(model), text="borra hola.txt", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="no pude borrar", ok=False)
    rows = rig.rows()
    # Two rows, as always: the gate's decision (the call was allowed to run) and the outcome.
    assert [row["decision"] for row in rows] == ["allow", "denied"]
    assert [row["outcome"] for row in rows] == ["allowed", "denied"]
    assert "read-only commands" in str(rows[-1]["detail"])
    # And the model is told, so it can re-plan instead of retrying the same command.
    observation = json.loads(_tool_returns(requests[-1])[0])
    assert observation["status"] == "denied"


async def test_a_write_step_records_masked_text_and_its_length(tmp_path: Path) -> None:
    """GR-020 rider 3 end-to-end: both rows say how much was written, neither says what."""
    written: list[str] = []
    registry = Registry()

    async def set_text(window: str, control: str, text: str) -> Observation:
        written.append(text)
        return Observation(
            status="ok",
            summary=f'wrote {len(text)} character(s) into "{control}"',
            data={"chars": len(text)},
        )

    registry.register(
        ToolSpec(
            name="uia.set_text",
            description="Write text into one control.",
            capabilities=frozenset({"uia.act"}),
            callable=set_text,
        )
    )
    rig = _rig(tmp_path, registry=registry)
    path = r"C:\Users\Luis\Desktop\hola.txt"
    model = _scripted(
        [
            _call("uia.set_text", {"window": "Save As", "control": "File name:", "text": path}),
            _final("guardado", True),
        ]
    )

    await run_task(
        rig.deps(), _routed(model), text="guarda hola.txt", gate=rig.gate, service=rig.service
    )

    assert written == [path], "the tool received the real text"
    rows = rig.rows()
    assert len(rows) == 2
    for row in rows:
        assert row["args"] == {
            "window": "Save As",
            "control": "File name:",
            "text": "[redacted]",
            "textLength": len(path),
        }
    trail = rig.audit.path.read_text(encoding="utf-8")
    assert "hola.txt" not in trail and "Luis" not in trail


# --------------------------------------------------------------------------- (e) the cancel


async def test_a_cancel_fired_from_the_first_tool_stops_before_the_second_dispatch(
    tmp_path: Path,
) -> None:
    """3.6 (e): the cancel flag is checked *before* the next call, so step 2 never runs."""
    calls: list[str] = []
    cancel = asyncio.Event()
    registry = Registry()

    async def first(window: str) -> Observation:
        calls.append("first")
        cancel.set()  # the person pressed Cancel while step 1 was running
        return Observation(status="ok", summary="first step done")

    async def second(window: str) -> Observation:
        calls.append("second")  # must never happen
        return Observation(status="ok", summary="second step done")

    for name, function in (("uia.first", first), ("uia.second", second)):
        registry.register(
            ToolSpec(
                name=name,
                description="A step.",
                capabilities=frozenset({"uia.read"}),
                callable=function,
            )
        )

    rig = _rig(tmp_path, registry=registry)
    model = _scripted(
        [
            _call("uia.first", {"window": "Notepad"}),
            _call("uia.second", {"window": "Notepad"}),
            _final("nunca llega", True),
        ]
    )

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(cancel=cancel),
            _routed(model),
            text="dos pasos",
            gate=rig.gate,
            service=rig.service,
        )
        events = _drain(queue)

    assert calls == ["first"]
    assert outcome is None
    assert [event.name for event in events] == [TASK_STEP, TASK_DONE]
    assert events[1].payload == {"taskId": "task-1", "ok": False, "steps": 1}


async def test_a_cancelled_task_never_asks_the_gate(tmp_path: Path) -> None:
    """The cancel check precedes the gate: a cancelled task touches neither the trail nor a tool."""
    rig = _rig(tmp_path)
    cancel = asyncio.Event()
    cancel.set()
    model = _scripted([_call("uia.click", {"window": "Notepad", "control": "Save"})])

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(cancel=cancel),
            _routed(model),
            text="tarde",
            gate=rig.gate,
            service=rig.service,
        )
        events = _drain(queue)

    assert outcome is None
    assert rig.calls == []
    assert rig.rows() == []
    assert [event.name for event in events] == [TASK_DONE]
    assert events[0].payload == {"taskId": "task-1", "ok": False, "steps": 0}


# --------------------------------------------------------------------------- (g) the failures


async def test_three_steps_complete_in_order_and_each_observation_is_echoed(
    tmp_path: Path,
) -> None:
    """3.6 (g): a 3-step plan runs in order and every observation reaches the model."""
    rig = _rig(tmp_path)
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [
            _call("uia.read_tree", {"window": "Notepad"}),
            _call("uia.click", {"window": "Notepad", "control": "Save"}),
            _call("uia.read_tree", {"window": "Save As"}),
            _final("guardado como hola.txt", True),
        ],
        requests=requests,
    )

    outcome = await run_task(
        rig.deps(), _routed(model), text="guarda hola.txt", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="guardado como hola.txt", ok=True)
    assert rig.calls == [
        "read_tree:Notepad",
        "click:Notepad/Save",
        "read_tree:Save As",
    ]
    # The fourth request carries all three results, in the order the calls were made.
    echoed = [json.loads(item)["summary"] for item in _tool_returns(requests[-1])]
    assert echoed == [
        '3 UIA lines from "Notepad"',
        'clicked "Save"',
        '3 UIA lines from "Save As"',
    ]
    assert [row["step"] for row in rig.rows()] == [1, 1, 2, 2, 3, 3]


async def test_a_tool_that_raises_gives_the_model_an_error_observation(tmp_path: Path) -> None:
    """3.6 (g): a tool failure is ``status="error"`` with a redacted detail, never a crash."""
    rig = _rig(tmp_path, registry=_fake_registry([], fail_on="probe"))
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [_call("uia.probe", {"window": "Notepad"}), _final("la ventana no respondió", False)],
        requests=requests,
    )

    outcome = await run_task(
        rig.deps(), _routed(model), text="lee", gate=rig.gate, service=rig.service
    )

    assert outcome == TaskOutcome(summary="la ventana no respondió", ok=False)
    observation = json.loads(_tool_returns(requests[-1])[0])
    assert observation["status"] == "error"
    assert "ValueError" in observation["detail"]
    assert "hunter2" not in observation["detail"]  # redact_text masked the credential
    assert rig.rows()[-1]["outcome"] == "error"


async def test_an_unusable_answer_ends_the_task_without_taking_an_action(
    tmp_path: Path,
) -> None:
    """3.6 (g): a model that cannot fill the output type fails — nothing is guessed or executed."""
    rig = _rig(tmp_path)
    # Never a valid TaskOutcome: the field is wrong, so every attempt fails validation.
    model = _scripted([ModelResponse(parts=[ToolCallPart("final_result", {"nope": 1})])])

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(), _routed(model), text="haz algo", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None
    assert rig.calls == []
    assert rig.rows() == []
    assert [event.name for event in events] == [TASK_ERROR]
    detail = events[0].payload["detail"]
    assert isinstance(detail, str)
    # `retries=2` is observable: the failure names the retry budget it exhausted.
    assert "UnexpectedModelBehavior" in detail
    assert "retries (2)" in detail


# --------------------------------------------------------------------------- (d)/(e)/(f) routes

#: The document every route test starts from when it does not bring its own.
_NO_MEMORY: Settings = Settings.model_validate({"memory": {"enabled": False}})


def _app(
    *,
    control: ControlService | None = None,
    provider: SettingsProvider | None = None,
) -> FastAPI:
    """An app over a memory-off document (these tests want no database, not a fast one)."""
    document = provider if provider is not None else (lambda: _NO_MEMORY)
    return create_app(
        settings_provider=document,
        control=control,
        enable_voice=False,
    )


async def test_starting_a_task_announces_it_before_the_first_model_request(
    tmp_path: Path,
) -> None:
    """3.6 (d): 200 ``{taskId, available: true}``, and ``task.started`` is on the bus first."""
    bus = EventBus()
    announced_first: list[bool] = []
    published: list[Event] = []
    provider: SettingsProvider = lambda: Settings.model_validate(  # noqa: E731
        {"permissions": {"computerControl": True}, "memory": {"enabled": False}}
    )

    with bus.subscribe() as queue:

        def drain() -> None:
            while not queue.empty():
                published.append(queue.get_nowait())

        def on_request() -> None:
            # Read the queue without consuming the announcement permanently: when the model is
            # first asked, `task.started` must already be the only thing published.
            drain()
            announced_first.append([event.name for event in published] == [TASK_STARTED])

        model = _scripted([_final("listo", True)], on_request=on_request)
        control = ControlService(
            provider, bus=bus, timeout=1.0, model_provider=lambda _modality: _routed(model)
        )
        app = _app(control=control, provider=provider)

        async with _client(app) as client:
            response = await client.post("/control/tasks", json={"text": "abre el bloc de notas"})
            body = response.json()

            assert response.status_code == 200
            assert body["available"] is True
            assert isinstance(body["taskId"], str) and body["taskId"]
            assert body["detail"] is None

            await _finish(control)
            drain()

    assert announced_first[0] is True
    assert published[0].name == TASK_STARTED
    assert published[0].payload == {"taskId": body["taskId"], "text": "abre el bloc de notas"}
    assert [event.name for event in published] == [TASK_STARTED, TASK_DONE]


async def test_starting_a_task_with_control_off_answers_no_id_and_publishes_nothing() -> None:
    """3.6 (d): switched off is ``{taskId: null, available: false, detail}``, never a 4xx."""
    bus = EventBus()
    provider = lambda: Settings.model_validate(  # noqa: E731 - a provider, not a function
        {"permissions": {"computerControl": False}, "memory": {"enabled": False}}
    )
    app = _app(control=ControlService(provider, bus=bus, timeout=1.0), provider=provider)

    with bus.subscribe() as queue:
        async with _client(app) as client:
            response = await client.post("/control/tasks", json={"text": "borra todo"})

    body = response.json()
    assert response.status_code == 200
    assert body["taskId"] is None
    assert body["available"] is False
    assert isinstance(body["detail"], str) and "switched off" in body["detail"]
    assert _drain(queue) == []


async def test_a_task_without_a_model_cannot_start_and_says_why() -> None:
    """A wiring problem is data too: no id, and a reason that names it."""
    provider = lambda: Settings.model_validate(  # noqa: E731 - a provider, not a function
        {"permissions": {"computerControl": True}, "memory": {"enabled": False}}
    )
    app = _app(control=ControlService(provider, bus=EventBus(), timeout=1.0), provider=provider)

    async with _client(app) as client:
        response = await client.post("/control/tasks", json={"text": "abre el bloc de notas"})

    body = response.json()
    assert response.status_code == 200
    assert body["taskId"] is None
    assert body["available"] is False
    assert "no model" in body["detail"]


async def test_cancelling_a_running_task_answers_cancelled_and_ends_it(tmp_path: Path) -> None:
    """3.6 (e): ``{cancelled: true}`` now, ``task.done {ok: false}`` on the bus, and one step."""
    started = asyncio.Event()

    async def slow(window: str) -> Observation:
        started.set()
        await asyncio.sleep(30)
        return Observation(status="ok", summary="never")

    registry = Registry()
    registry.register(
        ToolSpec(
            name="uia.slow",
            description="A step that does not return.",
            capabilities=frozenset({"uia.read"}),
            callable=slow,
        )
    )
    bus = EventBus()
    provider = lambda: Settings.model_validate(  # noqa: E731 - a provider, not a function
        {"permissions": {"computerControl": True}, "memory": {"enabled": False}}
    )
    model = _scripted([_call("uia.slow", {"window": "Notepad"}), _final("nunca", True)])
    control = ControlService(
        provider,
        bus=bus,
        timeout=1.0,
        registry=registry,
        model_provider=lambda _modality: _routed(model),
    )
    app = _app(control=control, provider=provider)

    with bus.subscribe() as queue:
        async with _client(app) as client:
            accepted = await client.post("/control/tasks", json={"text": "hazlo despacio"})
            task_id = accepted.json()["taskId"]
            tasks = tuple(app.state.pending_tasks)
            assert len(tasks) == 1
            await asyncio.wait_for(started.wait(), 2.0)

            cancelled = await client.post(f"/control/tasks/{task_id}/cancel")
            assert cancelled.status_code == 200
            assert cancelled.json() == {"cancelled": True}

            # (e): the terminal event is on the bus by the time the route answers, and the task is
            # gone from the registry — no second ending can follow.
            assert all(task.done() for task in tasks)
            assert control.in_flight == ()

            # A second cancel has nothing left to stop.
            again = await client.post(f"/control/tasks/{task_id}/cancel")

        events = _drain(queue)

    assert again.status_code == 404
    names = [event.name for event in events]
    assert names[0] == TASK_STARTED
    assert names[-1] == TASK_DONE
    assert events[-1].payload == {"taskId": task_id, "ok": False, "steps": 1}
    assert control.in_flight == ()
    await asyncio.sleep(0)
    assert app.state.pending_tasks == set()


async def test_shutdown_cancels_a_running_task_and_reports_it(tmp_path: Path) -> None:
    """The lifespan's ``finally`` stops tasks: no task outlives the process that could stop it."""
    started = asyncio.Event()

    async def slow(window: str) -> Observation:
        started.set()
        await asyncio.sleep(30)
        return Observation(status="ok", summary="never")

    registry = Registry()
    registry.register(
        ToolSpec(
            name="uia.slow",
            description="A step that does not return.",
            capabilities=frozenset({"uia.read"}),
            callable=slow,
        )
    )
    bus = EventBus()
    provider: SettingsProvider = lambda: Settings.model_validate(  # noqa: E731
        {"permissions": {"computerControl": True}, "memory": {"enabled": False}}
    )
    model = _scripted([_call("uia.slow", {"window": "Notepad"})])
    control = ControlService(
        provider,
        bus=bus,
        timeout=1.0,
        registry=registry,
        model_provider=lambda _modality: _routed(model),
    )
    app = _app(control=control, provider=provider)

    with bus.subscribe() as queue:
        async with app.router.lifespan_context(app):
            async with _client(app) as client:
                accepted = await client.post("/control/tasks", json={"text": "hazlo despacio"})
            task_id = accepted.json()["taskId"]
            await asyncio.wait_for(started.wait(), 2.0)
            assert len(app.state.pending_tasks) == 1
        # Leaving the context runs the lifespan's finally, which calls aclose().

        events = _drain(queue)

    assert app.state.pending_tasks == set()
    assert control.in_flight == ()
    assert [event.name for event in events] == [TASK_STARTED, TASK_DONE]
    assert events[-1].payload == {"taskId": task_id, "ok": False, "steps": 1}

    async with _client(app) as client:
        after = (await client.get("/control/status")).json()

    assert after["available"] is False
    assert after["stepsInFlight"] == 0


async def test_status_reports_the_planner_shape_and_rereads_the_document() -> None:
    """3.6 (f): the new status payload, read per request so a change needs no restart."""
    document: dict[str, object] = {
        "permissions": {"computerControl": True, "grounding": False},
        "models": {"chat": "mimo-v2.6-flash"},
        "memory": {"enabled": False},
    }
    provider: SettingsProvider = lambda: Settings.model_validate(document)  # noqa: E731
    app = _app(control=ControlService(provider, bus=EventBus(), timeout=1.0), provider=provider)

    async with _client(app) as client:
        first = (await client.get("/control/status")).json()
        document["permissions"] = {"computerControl": True, "grounding": True}
        document["models"] = {"chat": "otro-modelo", "vision": "x", "utility": "y"}
        second = (await client.get("/control/status")).json()

    assert set(first) == {
        "available",
        "enabled",
        "detail",
        "pending",
        "uia",
        "grounding",
        "planner",
        "stepsInFlight",
    }
    assert first["available"] is True
    assert first["planner"] == {"slot": "chat", "model": "mimo-v2.6-flash"}
    assert first["grounding"]["enabled"] is False
    assert first["grounding"]["available"] is False
    assert isinstance(first["grounding"]["detail"], str) and first["grounding"]["detail"]
    assert first["stepsInFlight"] == 0
    assert isinstance(first["uia"], bool)

    # The same process, a different document: no restart, no cached value.
    assert second["planner"] == {"slot": "chat", "model": "otro-modelo"}
    assert second["grounding"]["enabled"] is True


async def test_the_grounding_switch_applies_to_the_next_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3.6 (f) + 4.2: the switch is read per task — off ends it naming UIA, on grounds it."""
    shots: list[int] = []
    vision_calls: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    document: dict[str, object] = {
        "permissions": {"computerControl": True, "grounding": False},
        "memory": {"enabled": False},
    }

    # Task 1: the switch is off, so the task stops with the blocker named.
    requests: list[list[ModelMessage]] = []
    off_control, off_bus, _ = _grounding_service(
        tmp_path,
        document=document,
        planner=_scripted(
            [_call("uia.read_tree", {"window": "Skia"}), _final("sin árbol", False)],
            requests=requests,
        ),
        vision=_routed(_vision_model(calls=vision_calls)),
        registry=_fake_registry([], observation=UNUSABLE),
    )
    off_events = await _grounded_task(off_control, off_bus, "uno")

    assert off_events[-1].name == TASK_ERROR
    detail = off_events[-1].payload["detail"]
    assert isinstance(detail, str)
    assert "UIA" in detail
    assert vision_calls == []
    assert shots == []

    # The switch flips; the *next* task on the same document picks it up with no restart.
    document["permissions"] = {
        "computerControl": True,
        "grounding": True,
        "screenCapture": True,
    }
    requests.clear()
    on_control, on_bus, _ = _grounding_service(
        tmp_path,
        document=document,
        planner=_scripted(
            [_call("uia.read_tree", {"window": "Skia"}), _final("con objetivos", True)],
            requests=requests,
        ),
        vision=_routed(_vision_model(calls=vision_calls)),
        registry=_fake_registry([], observation=UNUSABLE),
    )
    on_events = await _grounded_task(on_control, on_bus, "dos")

    assert on_events[-1].name == TASK_DONE
    assert len(vision_calls) == 1
    grounded = json.loads(_tool_returns(requests[-1])[0])
    assert grounded["treeUnusable"] is True
    assert [target["label"] for target in grounded["targets"]] == ["File", "Play"]


def test_the_three_task_routes_exist_with_the_planned_verbs() -> None:
    registered = {
        (route.path, method)
        for route in _app().routes
        if isinstance(route, APIRoute)
        for method in (route.methods or set())
    }

    assert ("/control/tasks", "POST") in registered
    assert ("/control/tasks/{task_id}/cancel", "POST") in registered
    assert ("/control/status", "GET") in registered


@pytest.mark.parametrize("body", [{}, {"text": ""}, {"text": "x" * 2001}, {"text": 5}])
async def test_a_malformed_task_body_is_a_422(body: dict[str, object]) -> None:
    """The prompt is bounded before it reaches a model."""
    async with _client(_app()) as client:
        response = await client.post("/control/tasks", json=body)

    assert response.status_code == 422


async def test_a_whitespace_task_is_refused_as_data_not_started() -> None:
    """A body of spaces passes the length check and is still not a task."""
    provider: SettingsProvider = lambda: Settings.model_validate(  # noqa: E731
        {"permissions": {"computerControl": True}, "memory": {"enabled": False}}
    )
    model = _scripted([_final()])
    control = ControlService(
        provider, bus=EventBus(), timeout=1.0, model_provider=lambda _modality: _routed(model)
    )

    async with _client(_app(control=control, provider=provider)) as client:
        response = await client.post("/control/tasks", json={"text": "   "})

    body = response.json()
    assert response.status_code == 200
    assert body["taskId"] is None
    assert body["available"] is False
    assert body["detail"] == "the task text is empty"
    assert control.in_flight == ()


# --------------------------------------------------------------------------- 4.1/4.2 grounding
#
# The policy, proved offline: the screen is a fake rectangle, the vision slot is a ``FunctionModel``
# and the clicks are a spy. Nothing here takes a screenshot, and nothing here calls a model that is
# not local — which is exactly what makes the four cases below facts about *our* code.

#: The monitor the fake capture reports: 1920x1080 at the origin, like the reference machine. A box
#: at normalised ``(100, 200, 50, 40)`` therefore lands at ``(192, 216, 96, 43)`` physical pixels.
MONITOR: dict[str, int] = {"left": 0, "top": 0, "width": 1920, "height": 1080}

#: The two boxes the fake vision model names, in its 0..1000 frame, deliberately in reading order.
GROUNDED_BOXES: list[dict[str, object]] = [
    {"label": "File", "x": 0, "y": 0, "w": 100, "h": 50},
    {"label": "Play", "x": 100, "y": 200, "w": 50, "h": 40},
]

#: A one-pixel-of-nothing PNG: the grounding path hands ``png`` to the model verbatim and never
#: decodes it, so the bytes only have to be *the same bytes* on the other side.
FAKE_PNG: bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

#: What an unusable tree looks like to the policy (``uia.uia_tree`` sets ``tree_unusable``).
UNUSABLE: Observation = Observation(
    status="ok",
    summary='1 UIA line from "Skia"',
    data={"window": "Skia", "lines": ['Window "Skia" [] (0,0,1920,1080)'], "lineCount": 1},
    tree_unusable=True,
)


def _vision_model(
    *,
    boxes: list[dict[str, object]] | None = None,
    calls: list[int] | None = None,
    fail_with: BaseException | None = None,
) -> FunctionModel:
    """A vision slot that answers "here are the boxes" (or fails) and records every request."""

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if calls is not None:
            calls.append(len(messages))
        if fail_with is not None:
            raise fail_with
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {"targets": GROUNDED_BOXES if boxes is None else boxes},
                )
            ]
        )

    return FunctionModel(model_fn)


def _fake_capture(monkeypatch: pytest.MonkeyPatch, *, shots: list[int] | None = None) -> None:
    """Replace the screen with a known rectangle: no display, no ``mss``, no real pixels."""

    async def capture(monitor: int = 0) -> Observation:
        if shots is not None:
            shots.append(monitor)
        return Observation(
            status="ok",
            summary="captured monitor 0",
            data={
                "png": FAKE_PNG,
                "monitor": dict(MONITOR),
                "width": MONITOR["width"],
                "height": MONITOR["height"],
            },
        )

    monkeypatch.setattr(service_module, "capture_screen", capture)


def _click_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Record the physical pixels ``input.click_target`` actually passes to the input layer."""
    clicks: list[tuple[int, int]] = []

    async def click(x: int, y: int, button: str = "left", count: int = 1) -> Observation:
        clicks.append((x, y))
        return Observation(status="ok", summary=f"clicked at ({x},{y})")

    monkeypatch.setattr(input_module, "click_at", click)
    return clicks


def _tool_names(info: AgentInfo) -> list[str]:
    return [tool.name for tool in info.function_tools]


def _grounding_service(
    tmp_path: Path,
    *,
    planner: Model,
    vision: RoutedModel | None,
    registry: Registry | None = None,
    document: dict[str, object] | None = None,
    audit: AuditLog | None = None,
) -> tuple[ControlService, EventBus, SettingsProvider]:
    """One ``ControlService`` on a task that *may* be grounded, with every route faked.

    Driven through :meth:`ControlService.start_task` rather than a hand-built ``ControlDeps``,
    because the per-task half of the policy — the grounding state and the ``input.click_target``
    tool — is created in ``_run``. A test that assembled the deps itself would prove a path
    production never takes.
    """
    switches = document if document is not None else {
        "permissions": {"computerControl": True, "grounding": True, "screenCapture": True},
        "memory": {"enabled": False},
    }
    provider: SettingsProvider = lambda: Settings.model_validate(switches)  # noqa: E731

    def vision_provider() -> RoutedModel:
        assert vision is not None
        return vision

    bus = EventBus()
    control = ControlService(
        provider,
        bus=bus,
        audit=audit if audit is not None else AuditLog(),
        timeout=1.0,
        registry=registry if registry is not None else _fake_registry([], observation=UNUSABLE),
        model_provider=lambda _modality: _routed(planner),
        vision_provider=vision_provider if vision is not None else None,
    )
    return control, bus, provider


async def _grounded_task(control: ControlService, bus: EventBus, text: str) -> list[Event]:
    """Start one task, let it end, and return everything it published."""
    with bus.subscribe() as queue:
        accepted = await control.start_task(text)
        assert accepted.task_id is not None, accepted.detail
        await _finish(control)
        return _drain(queue)


def _trail() -> list[dict[str, object]]:
    """The audit trail of this test's data home, as parsed rows."""
    path = audit_path()
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


async def test_a_usable_tree_never_grounds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """4.2 (d) case 1: UIA answered, so the vision slot is never asked and no tool is needed."""
    shots: list[int] = []
    vision_calls: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    requests: list[list[ModelMessage]] = []
    infos: list[AgentInfo] = []
    control, bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted(
            [_call("uia.read_tree", {"window": "Notepad"}), _final("leído", True)],
            requests=requests,
            infos=infos,
        ),
        vision=_routed(_vision_model(calls=vision_calls)),
        registry=_fake_registry([]),
    )

    events = await _grounded_task(control, bus, "lee el bloc de notas")

    assert events[-1].name == TASK_DONE
    assert events[-1].payload["ok"] is True
    assert vision_calls == []
    assert shots == []
    observation = json.loads(_tool_returns(requests[-1])[0])
    assert observation["status"] == "ok"
    assert "targets" not in observation
    assert "treeUnusable" not in observation
    # The tool is registered for this task (grounding is on), it simply is not what the model uses.
    assert "input.click_target" in _tool_names(infos[0])


async def test_an_unusable_tree_with_grounding_off_ends_the_task_naming_uia(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.1 (d) + 4.2 (d) case 2: switch off, so ``describe`` is never called (a spy says so)."""
    shots: list[int] = []
    _fake_capture(monkeypatch, shots=shots)

    described: list[str] = []

    async def spy(*args: object, **kwargs: object) -> grounding_module.GroundingResult:
        described.append("called")
        raise AssertionError("grounding.describe must not run with permissions.grounding off")

    monkeypatch.setattr(grounding_module, "describe", spy)

    infos: list[AgentInfo] = []
    control, bus, _ = _grounding_service(
        tmp_path,
        document={
            "permissions": {"computerControl": True, "grounding": False},
            "memory": {"enabled": False},
        },
        planner=_scripted([_call("uia.read_tree", {"window": "Skia"})], infos=infos),
        vision=_routed(_vision_model()),
    )

    events = await _grounded_task(control, bus, "pulsa play")

    assert described == []
    assert shots == []
    assert "input.click_target" not in _tool_names(infos[0])
    assert [event.name for event in events] == [TASK_STARTED, TASK_STEP, TASK_ERROR]
    detail = events[-1].payload["detail"]
    assert detail == service_module.UIA_BLOCKER_DETAIL
    assert "UIA" in detail and "unusable" in detail
    assert "grounding" in detail


async def test_an_unusable_tree_is_grounded_once_and_target_2_is_clicked_at_its_centre(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.2 (a)/(b)/(d) case 3: one vision call, the boxes in the observation, a gated click."""
    shots: list[int] = []
    vision_calls: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    clicks = _click_spy(monkeypatch)
    requests: list[list[ModelMessage]] = []
    infos: list[AgentInfo] = []
    control, bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted(
            [
                _call("uia.read_tree", {"window": "Skia"}),
                _call("input.click_target", {"id": 2}),
                _final("pulsé play", True),
            ],
            requests=requests,
            infos=infos,
        ),
        vision=_routed(_vision_model(calls=vision_calls)),
    )

    events = await _grounded_task(control, bus, "pulsa play")

    assert events[-1].name == TASK_DONE
    assert events[-1].payload["ok"] is True
    assert vision_calls == [1]  # exactly one request for one unusable observation
    assert shots == [0]  # and one screenshot
    assert "input.click_target" in _tool_names(infos[0])

    # (a) the observation carries the six fields per target, in *physical* pixels.
    grounded = json.loads(_tool_returns(requests[1])[0])
    assert grounded["treeUnusable"] is True
    assert grounded["targets"] == [
        {"id": 1, "label": "File", "x": 0, "y": 0, "w": 192, "h": 54},
        {"id": 2, "label": "Play", "x": 192, "y": 216, "w": 96, "h": 43},
    ]

    # (a)/(d): target 2's centre, computed on the denormalised box: 192 + 96//2, 216 + 43//2.
    assert clicks == [(240, 237)]

    # (b) the click went through the gate like every other call — a decision row and an outcome
    # row, both `input.send`, which is the two-rows-per-step shape 3.6 (b) documents.
    rows = _trail()
    click_rows = [row for row in rows if row["tool"] == "input.click_target"]
    assert [row["decision"] for row in click_rows] == ["allow", "allow"]
    assert [row["capabilities"] for row in click_rows] == [["input.send"], ["input.send"]]
    assert [row["outcome"] for row in click_rows] == ["allowed", "ok"]


async def test_clicking_an_unknown_target_is_an_error_observation_not_a_click(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An id that is not in the latest grounded list clicks nothing and says why."""
    _fake_capture(monkeypatch, shots=[])
    clicks = _click_spy(monkeypatch)
    requests: list[list[ModelMessage]] = []
    control, bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted(
            [
                _call("uia.read_tree", {"window": "Skia"}),
                _call("input.click_target", {"id": 99}),
                _final("no había tal objetivo", False),
            ],
            requests=requests,
        ),
        vision=_routed(_vision_model()),
    )

    events = await _grounded_task(control, bus, "pulsa play")

    assert events[-1].name == TASK_DONE
    assert clicks == []  # nothing was clicked
    answered = json.loads(_tool_returns(requests[-1])[-1])
    assert answered["status"] == "error"
    assert "no grounded target 99" in answered["summary"]


#: What a *locator* failure looks like: the model named something that is not on the desktop. It is
#: an ordinary error (`target_missing`), which is what node 5.1(a) needed and did not have.
MISSING_TARGET: Observation = Observation(
    status="error",
    summary="no window or dialog matches 'Guardar como': searched 14 top-level window(s) and the "
    "dialogs inside them; call uia.list_windows for the titles that are actually open",
    detail="no window or dialog matches 'Guardar como': searched 14 top-level window(s) ...",
    target_missing=True,
)


def _tree_registry(observations: Sequence[Observation]) -> Registry:
    """A registry whose ``uia.read_tree`` answers from ``observations``, one per call."""
    calls: list[str] = []

    async def read_tree(window: str) -> Observation:
        calls.append(window)
        index = min(len(calls), len(observations)) - 1
        return observations[index]

    registry = Registry()
    registry.register(
        ToolSpec(
            name="uia.read_tree",
            description="Read a window's tree.",
            capabilities=frozenset({"uia.read"}),
            callable=read_tree,
        )
    )
    return registry


async def test_a_locator_miss_is_replanned_not_grounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5.1(a) — before: one mistyped title ("Save As") ended the task as "UIA is unusable";
    after: the model gets the error back, no screenshot is taken, and it re-plans with the title.

    The split (b): a title that matches nothing is `target_missing`, so the model gets an ordinary
    error back — it is never grounded (no screenshot, no vision request) and the task keeps going.
    """
    shots: list[int] = []
    vision_calls: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    requests: list[list[ModelMessage]] = []
    usable = Observation(
        status="ok",
        summary='4 UIA lines from "Untitled - Notepad"',
        data={
            "window": "Untitled - Notepad",
            "lines": [
                'Window "Untitled - Notepad" [] (0,0,800,600)',
                '  Edit "Text Editor" [15] (0,0,800,560)',
                '  Button "Save" [] (0,560,80,30)',
            ],
        },
    )
    control, bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted(
            [
                _call("uia.read_tree", {"window": "Guardar como"}),
                _call("uia.read_tree", {"window": "Untitled - Notepad"}),
                _final("guardado", True),
            ],
            requests=requests,
        ),
        vision=_routed(_vision_model(calls=vision_calls)),
        registry=_tree_registry([MISSING_TARGET, usable]),
    )

    events = await _grounded_task(control, bus, "guarda como hola.txt")

    # Nothing was grounded, and the task did not stop: the model re-planned and finished.
    assert shots == []
    assert vision_calls == []
    assert events[-1].name == TASK_DONE
    assert events[-1].payload["ok"] is True
    assert events[-1].payload["steps"] == 2

    # The model was handed the error as data, with no unusable-tree verdict attached to it.
    missed = json.loads(_tool_returns(requests[1])[0])
    assert missed["status"] == "error"
    assert "Guardar como" in missed["detail"]
    assert "targets" not in missed
    assert "treeUnusable" not in missed

    # And the retry with the real title worked: the second observation carries the tree.
    retried = json.loads(_tool_returns(requests[2])[-1])
    assert retried["status"] == "ok"
    assert any("Text Editor" in line for line in retried["data"]["lines"])


async def test_a_tree_read_error_with_grounding_off_still_ends_the_task_naming_uia(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other half of the split: a *read* that failed — not a bad name — is still a blocker.

    ``status="error"`` without ``target_missing`` means the tree could not be read, and with vision
    grounding off that is the honest end of the task (4.1 d). This is what keeps (b) from deleting
    the distinction 4.2 keys on.
    """
    _fake_capture(monkeypatch, shots=[])
    infos: list[AgentInfo] = []
    control, bus, _ = _grounding_service(
        tmp_path,
        document={
            "permissions": {"computerControl": True, "grounding": False},
            "memory": {"enabled": False},
        },
        planner=_scripted([_call("uia.read_tree", {"window": "Skia"})], infos=infos),
        vision=_routed(_vision_model()),
        registry=_tree_registry(
            [
                Observation(
                    status="error",
                    summary="read the UIA tree of 'Skia' failed",
                    detail="ComError: the window stopped answering",
                )
            ]
        ),
    )

    events = await _grounded_task(control, bus, "pulsa play")

    assert [event.name for event in events] == [TASK_STARTED, TASK_STEP, TASK_ERROR]
    assert events[-1].payload["detail"] == service_module.UIA_BLOCKER_DETAIL


async def test_a_grounded_target_with_no_area_is_never_clicked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5.1(b) — before: an empty rect became a click, the pointer went to (0,0), and the next
    input call aborted on the failsafe; after: refusal with no pointer movement and no `click_at`.

    ``grounding.describe`` already drops degenerate boxes, so this guard is the second one on the
    path — it is exercised by planting the box in the task's target map directly.
    """
    clicks = _click_spy(monkeypatch)
    control, _bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted([_final()]),
        vision=None,
    )
    state = service_module.GroundingState(task="pulsa", task_id="task-9")
    state.targets[1] = grounding_module.ActionTarget(
        id=1, label="Empty", x=10, y=20, w=0, h=0
    )
    control._grounding["task-9"] = state

    outcome = await control._click_target("task-9", 1)

    assert outcome.status == "error"
    assert outcome.data["clicked"] is False
    assert "no clickable area" in outcome.summary
    assert "0x0" in outcome.detail
    assert clicks == []  # input.click_at was never reached


def test_click_target_is_a_plain_gated_input_tool() -> None:
    """4.2 (b): not destructive, ``input.send`` only, and the gate still decides a click."""

    async def click(target_id: int) -> Observation:
        return Observation(status="ok", summary=f"clicked {target_id}")

    spec = click_target_spec(click)

    assert spec.name == "input.click_target"
    assert spec.capabilities == frozenset({"input.send"})
    assert spec.destructive is False
    assert spec.irreversible is False
    assert list(inspect.signature(spec.callable).parameters) == ["id"]
    assert getattr(spec.callable, "__wrapped__", None) is not None

    on = Settings.model_validate({"permissions": {"computerControl": True}})
    off = Settings.model_validate({"permissions": {"computerControl": False}})
    assert policy_for(spec, on) == "allow"
    assert policy_for(spec, off) == "deny"  # a click is refused when control is off
    # The shipped tool set does not contain it: an agent only sees it on a grounded task (4.2 a).
    assert "input.click_target" not in default_registry().names()


async def test_more_than_six_grounding_calls_end_the_task_with_a_budget_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.2 (c) + 4.1 (f): ``MAX_GROUNDING_CALLS`` is the hard stop, with an audit row ``budget``."""
    shots: list[int] = []
    vision_calls: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    control, bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted([_call("uia.read_tree", {"window": "Skia"})]),
        vision=_routed(_vision_model(calls=vision_calls)),
    )

    events = await _grounded_task(control, bus, "bucle")

    assert MAX_GROUNDING_CALLS == 6
    assert len(vision_calls) == MAX_GROUNDING_CALLS
    # The 7th grounded step costs nothing: the budget is checked before the screenshot.
    assert len(shots) == MAX_GROUNDING_CALLS
    assert events[-1].name == TASK_ERROR
    assert events[-1].payload["detail"] == "grounding budget exhausted"

    rows = _trail()
    assert [row["decision"] for row in rows].count("budget") == 1
    assert rows[-1]["decision"] == "budget"
    assert rows[-1]["outcome"] == "budget"
    assert rows[-1]["detail"] == "grounding budget exhausted"
    assert rows[-1]["tool"] == "uia.read_tree"  # the step that needed the 7th request


async def test_status_reports_the_grounding_count_and_the_honest_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.2 (e): the request count and the availability verdict, read from ``/control/status``."""
    shots: list[int] = []
    vision_calls: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    control, bus, provider = _grounding_service(
        tmp_path,
        planner=_scripted(
            [_call("uia.read_tree", {"window": "Skia"}), _final("hecho", True)]
        ),
        vision=_routed(_vision_model(calls=vision_calls)),
    )
    app = _app(control=control, provider=provider)

    async with _client(app) as client:
        before = (await client.get("/control/status")).json()

    assert before["grounding"] == {
        "enabled": True,
        "available": True,
        "detail": None,
        "calls": 0,
    }

    await _grounded_task(control, bus, "pulsa play")

    async with _client(app) as client:
        after = (await client.get("/control/status")).json()

    assert after["grounding"]["calls"] == 1  # one unusable tree, one vision request
    assert after["grounding"]["available"] is True
    assert after["grounding"]["detail"] is None

    # Switched off is a different answer from "it ran and cost nothing": the reason is data.
    off_control, _, off_provider = _grounding_service(
        tmp_path,
        document={
            "permissions": {"computerControl": True, "grounding": False},
            "memory": {"enabled": False},
        },
        planner=_scripted([_final()]),
        vision=None,
    )
    async with _client(_app(control=off_control, provider=off_provider)) as client:
        off = (await client.get("/control/status")).json()

    assert off["grounding"] == {
        "enabled": False,
        "available": False,
        "detail": service_module.GROUNDING_OFF_DETAIL,
        "calls": 0,
    }

    # On, but the capture it needs is off: the switch is not decorative.
    capture_off, _, capture_off_provider = _grounding_service(
        tmp_path,
        document={
            "permissions": {"computerControl": True, "grounding": True, "screenCapture": False},
            "memory": {"enabled": False},
        },
        planner=_scripted([_final()]),
        vision=None,
    )
    async with _client(_app(control=capture_off, provider=capture_off_provider)) as client:
        refused = (await client.get("/control/status")).json()

    assert refused["grounding"]["available"] is False
    assert refused["grounding"]["detail"] == service_module.GROUNDING_NO_CAPTURE_DETAIL

    # And on with neither an injected route nor a subscription key: no model, said plainly.
    monkeypatch.delenv(KEY_ENV_VAR, raising=False)
    keyless, _, keyless_provider = _grounding_service(
        tmp_path, planner=_scripted([_final()]), vision=None
    )
    async with _client(_app(control=keyless, provider=keyless_provider)) as client:
        no_model = (await client.get("/control/status")).json()

    assert no_model["grounding"]["available"] is False
    assert no_model["grounding"]["detail"] == service_module.GROUNDING_NO_KEY_DETAIL


async def test_a_rejected_image_is_remembered_for_the_session_and_never_asked_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.1 (c): one 415 is measured once, reported by ``/control/status``, and not retried."""
    shots: list[int] = []
    _fake_capture(monkeypatch, shots=shots)
    described: list[str] = []
    real = grounding_module.describe

    async def counting(*args: Any, **kwargs: Any) -> grounding_module.GroundingResult:
        described.append("called")
        return await real(*args, **kwargs)

    monkeypatch.setattr(grounding_module, "describe", counting)

    rejection = ModelHTTPError(415, "mimo-v2.6-flash", {"error": {"message": "bad image"}})
    control, bus, _ = _grounding_service(
        tmp_path,
        planner=_scripted([_call("uia.read_tree", {"window": "Skia"})]),
        vision=_routed(_vision_model(fail_with=rejection)),
    )

    first = await _grounded_task(control, bus, "pulsa play")

    status = control.status()
    assert status.grounding.enabled is True
    assert status.grounding.available is False
    assert status.grounding.detail == "the configured vision model rejected the image (415)"
    assert status.grounding.calls == 1

    second = await _grounded_task(control, bus, "pulsa play otra vez")

    # One attempt, one measured rejection: the second task never asked the gateway again.
    assert described == ["called"]
    assert len(shots) == 1
    for events in (first, second):
        assert events[-1].name == TASK_ERROR
        refusal = events[-1].payload["detail"]
        assert isinstance(refusal, str)
        assert "rejected the image (415)" in refusal
        assert "UIA" in refusal

    # And the audit trail says the screenshot left the machine once, as unavailable.
    grounding_rows = [row for row in _trail() if row["tool"] == "grounding"]
    assert [row["outcome"] for row in grounding_rows] == ["unavailable"]
    assert grounding_rows[0]["capabilities"] == ["screen.capture"]


# --------------------------------------------------------------------------- SP-7 node 4.1
#
# The transcript and the hand-off. Two of these tests drive the *planner* directly (a
# ``ControlDeps`` built by the same ``Rig`` the rest of this module uses), because the thing under
# test is what one tool call records; the others drive ``ControlService.start_task`` end to end,
# because the hand-off is a fact about a *finished task*, and a hand-built deps object would prove a
# path production never takes.


class RecordingProposer:
    """The service's proposal seam: what it was handed, and a gate that can park it.

    Structural on purpose — the service depends on
    :class:`~allice_core.control.service.ProposalGenerator`, so a test can hand in something that
    *waits*, which is the only way to show that a slow generation cannot delay ``task.done``.
    """

    def __init__(self, *, release: asyncio.Event | None = None) -> None:
        self.calls: list[tuple[int, str]] = []
        self.transcripts: list[tuple[StepRecord, ...]] = []
        self.started = asyncio.Event()
        self._release = release

    async def propose(self, transcript: Sequence[StepRecord], task_summary: str) -> None:
        self.transcripts.append(tuple(transcript))
        self.calls.append((len(transcript), task_summary))
        self.started.set()
        if self._release is not None:
            await self._release.wait()


#: A three-step plan that succeeds: look, act, look again — the shape a transcript needs to exist.
WORKING_PLAN: tuple[ModelResponse, ...] = (
    _call("uia.read_tree", {"window": "Notepad"}),
    _call("uia.click", {"window": "Notepad", "control": "Save"}),
    _call("uia.read_tree", {"window": "Save As"}),
)


def _proposing_control(
    rig: Rig,
    responses: Sequence[ModelResponse],
    bus: EventBus,
    proposer: RecordingProposer,
) -> ControlService:
    """The rig's collaborators plus a per-task script and the recording proposer.

    A **fresh** ``FunctionModel`` per task (the provider is called once per run), so a test that
    starts three tasks does not have to pad one script through all of them.
    """
    return ControlService(
        rig.provider,
        bus=bus,
        gate=rig.gate,
        audit=rig.audit,
        registry=rig.registry,
        timeout=1.0,
        model_provider=lambda _modality: _routed(_scripted(responses)),
        proposer=proposer,
    )


async def _drain_proposals(control: ControlService) -> None:
    """Wait for every skill proposal the service handed off."""
    tasks = tuple(control.proposal_tasks)
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def test_the_transcript_records_each_dispatched_step(tmp_path: Path) -> None:
    """4.1 (d): one record per step, beside the audit row, in the task's own numbering."""
    rig = _rig(tmp_path)
    deps = rig.deps()
    model = _scripted(
        [
            _call("uia.read_tree", {"window": "Notepad"}),
            _call("uia.click", {"window": "Notepad", "control": "Save"}),
            _final("saved", True),
        ]
    )

    outcome = await run_task(
        deps, _routed(model), text="guarda una nota", gate=rig.gate, service=rig.service
    )

    assert outcome is not None and outcome.ok is True
    assert [record.tool for record in deps.transcript] == ["uia.read_tree", "uia.click"]
    assert [record.index for record in deps.transcript] == [1, 2]
    assert deps.transcript[0].target == "window=Notepad"
    assert deps.transcript[0].status == "ok"
    assert deps.transcript[1].args == {"window": "Notepad", "control": "Save"}
    # The task's own step numbers, so a transcript lines up with the audit trail (which writes two
    # rows per call — the gate's decision, then the outcome — both under the same step).
    assert {row["step"] for row in rig.rows()} == {1, 2}


async def test_the_transcript_never_carries_the_typed_text(tmp_path: Path) -> None:
    """4.1 (d): a transcript is prompt material, so it reuses the audit's masking."""

    async def set_text(window: str, control: str, text: str) -> Observation:
        return Observation(status="ok", summary=f"wrote into {control}")

    registry = Registry()
    registry.register(
        ToolSpec(
            name="uia.set_text",
            description="Write text into a control.",
            capabilities=frozenset({"uia.act"}),
            callable=set_text,
        )
    )
    rig = _rig(tmp_path, registry=registry)
    deps = rig.deps()
    model = _scripted(
        [
            _call("uia.set_text", {"window": "Login", "control": "Password", "text": "hunter2"}),
            _final("typed", True),
        ]
    )

    await run_task(
        deps, _routed(model), text="escribe la contrasena", gate=rig.gate, service=rig.service
    )

    record = deps.transcript[0]
    assert record.args["text"] == MASKED
    assert record.args["textLength"] == len("hunter2")
    assert "hunter2" not in json.dumps(dict(record.args))
    # The panel-safe target skips a masked key entirely: the secret never reaches a prompt either.
    assert record.target == "window=Login control=Password"
    assert "hunter2" not in record.target


def test_the_transcript_is_a_ring_of_the_newest_forty_steps() -> None:
    """4.1 (d): the cap is a ring — the oldest step is dropped, never the newest."""
    transcript: list[StepRecord] = []

    for index in range(1, 46):
        append_step(
            transcript,
            StepRecord(index=index, tool="uia.read_tree", target="x", status="ok"),
        )

    assert MAX_TRANSCRIPT_STEPS == 40
    assert len(transcript) == MAX_TRANSCRIPT_STEPS
    assert transcript[0].index == 6  # steps 1-5 were dropped
    assert transcript[-1].index == 45  # the end of the task is what a proposal needs


async def test_a_task_that_did_not_reach_its_goal_proposes_nothing(tmp_path: Path) -> None:
    """4.1 (e): only ``ok=True`` is worth learning from; a blocked task teaches the wrong skill."""
    bus = EventBus()
    proposer = RecordingProposer()
    rig = _rig(tmp_path)
    control = _proposing_control(
        rig, [*WORKING_PLAN, _final("could not save it", False)], bus, proposer
    )

    accepted = await control.start_task("guarda una nota")
    assert accepted.task_id is not None, accepted.detail
    await _finish(control)
    await asyncio.sleep(0)
    await _drain_proposals(control)

    assert proposer.calls == []


async def test_a_successful_task_hands_the_transcript_to_the_proposer(tmp_path: Path) -> None:
    """4.1 (e): the copy a proposer gets is the task's own transcript, in order."""
    bus = EventBus()
    proposer = RecordingProposer()
    rig = _rig(tmp_path)
    control = _proposing_control(
        rig, [*WORKING_PLAN, _final("saved the note", True)], bus, proposer
    )

    accepted = await control.start_task("guarda una nota")
    assert accepted.task_id is not None, accepted.detail
    await _finish(control)
    await _drain_proposals(control)

    assert proposer.calls == [(3, "saved the note")]
    handed = proposer.transcripts[0]
    assert [record.tool for record in handed] == [
        "uia.read_tree",
        "uia.click",
        "uia.read_tree",
    ]
    assert [record.index for record in handed] == [1, 2, 3]


async def test_a_parked_proposal_cannot_delay_task_done(tmp_path: Path) -> None:
    """4.1 (e): the hand-off is a background task, so ``task.done`` is already on the bus."""
    bus = EventBus()
    release = asyncio.Event()
    proposer = RecordingProposer(release=release)
    rig = _rig(tmp_path)
    control = _proposing_control(
        rig, [*WORKING_PLAN, _final("saved the note", True)], bus, proposer
    )

    with bus.subscribe() as queue:
        accepted = await control.start_task("guarda una nota")
        assert accepted.task_id is not None, accepted.detail
        # The task's own coroutine ends here — while the proposer is still parked below.
        await _finish(control)
        await asyncio.wait_for(proposer.started.wait(), 2.0)
        events = _drain(queue)

    assert [event.name for event in events][-1] == TASK_DONE
    assert release.is_set() is False
    assert len(control.proposal_tasks) == 1
    assert control.in_flight == ()

    release.set()
    await _drain_proposals(control)
    assert proposer.calls == [(3, "saved the note")]


async def test_only_one_proposal_per_cooldown_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """4.1 (e): a proposal every task would be noise, so the process has a cool-down."""
    bus = EventBus()
    proposer = RecordingProposer()
    rig = _rig(tmp_path)
    control = _proposing_control(
        rig, [*WORKING_PLAN, _final("saved the note", True)], bus, proposer
    )

    for _ in range(2):
        accepted = await control.start_task("guarda una nota")
        assert accepted.task_id is not None, accepted.detail
        await _finish(control)
        await _drain_proposals(control)

    assert len(proposer.calls) == 1

    # The window is the only thing standing in the way: with it at zero, the next task proposes.
    monkeypatch.setattr(service_module, "PROPOSAL_COOLDOWN_S", 0.0)
    accepted = await control.start_task("guarda una nota")
    assert accepted.task_id is not None, accepted.detail
    await _finish(control)
    await _drain_proposals(control)

    assert len(proposer.calls) == 2


# ------------------------------------- GR-035 / node 8.1: the measured attempt 2, replayed
# The packaged run reached 2 of 3 apps twice and ended on
# `task.error {"detail":"failed 6 times without acting — stopping (the last was uia.read_tree)"}`
# (14 calls / 3 charged / 11 free). The planner established from the code that the window inventory
# never reached the model whole: 500 characters plus a list reducer that kept 12, 9, 7 … 1 items cut
# `File Explorer` out of the list, and every miss answered with a count instead of the windows.
# These tests replay that fingerprint and pin the two rules the fix must not bend: the ceilings and
# the error sentence.


class _FakeInfo:
    """The ``element_info`` the UIA layer reads from one fake element."""

    def __init__(self, control_type: str, name: str, automation_id: str = "") -> None:
        self.control_type = control_type
        self.name = name
        self.automation_id = automation_id
        self.rectangle = SimpleNamespace(left=0, top=0, right=10, bottom=10)
        self.parent: _FakeInfo | None = None


class _FakeWindow:
    """A top-level window as ``uia`` reads one: a title, its identity, and a small child tree."""

    def __init__(
        self,
        title: str,
        pid: int,
        class_name: str = "Notepad",
        children: Sequence[tuple[str, str, str]] = (),
    ) -> None:
        self._title = title
        self._pid = pid
        self._class_name = class_name
        self.element_info = _FakeInfo("Window", title)
        self._children = [
            _FakeNode(_FakeInfo(kind, name, automation_id))
            for kind, name, automation_id in children
        ]

    def window_text(self) -> str:
        return self._title

    def process_id(self) -> int:
        return self._pid

    def class_name(self) -> str:
        return self._class_name

    def children(self) -> list[_FakeWindow | _FakeNode]:
        return list(self._children)


class _FakeNode(_FakeWindow):
    """One child element: an editable field, a list row or a tree item, with no children."""

    def __init__(self, info: _FakeInfo) -> None:
        super().__init__(info.name, 0, "", ())
        self.element_info = info

    def children(self) -> list[_FakeWindow | _FakeNode]:
        return []


class _FakeDesktop:
    """``Desktop(backend="uia")``'s one method: ``windows()`` in Z-order."""

    def __init__(self, windows: Sequence[_FakeWindow]) -> None:
        self._windows = list(windows)

    def windows(self) -> list[_FakeWindow]:
        return list(self._windows)


def _attempt_two_desktop() -> list[_FakeWindow]:
    """The 12-window desktop of the measured run: ``File Explorer`` first, then Notepads."""
    return [
        _FakeWindow(
            "File Explorer",
            9256,
            "CabinetWClass",
            children=[
                ("TreeItem", "Home", "HomeTreeItem"),
                ("ListItem", "Documents", "DocumentsItem"),
                ("Edit", "Search", "SearchBox"),
            ],
        ),
        *[
            _FakeWindow(
                f"Document {index} - Notepad",
                1000 + index,
                "Notepad",
                children=[("Edit", "Text Editor", "15")],
            )
            for index in range(1, 12)
        ],
    ]


#: The titles attempt 2 invented, in the order the worklog records them (GR-035, issue 1).
ATTEMPT_TWO_GUESSES: tuple[str, ...] = (
    "Explorador de archivos",
    "Documentos",
    "Inicio",
    "Home",
    "Quick access",
)


async def test_the_measured_attempt_2_fingerprint_now_ends_in_a_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8.1 (d) — before: five misses then a sixth ended the task; after: the same five misses, the
    window the listing reported, and a ``task.done``. The ceilings are untouched (12/6/6).
    """
    monkeypatch.setattr(uia, "_desktop", lambda: _FakeDesktop(_attempt_two_desktop()))
    rig = _rig(tmp_path, registry=default_registry())
    requests: list[list[ModelMessage]] = []
    script = [
        _call("uia.list_windows"),
        *[_call("uia.read_tree", {"window": guess}) for guess in ATTEMPT_TWO_GUESSES],
        # The model reads the listing and addresses what it actually says — not a guessed title.
        _call("uia.read_tree", {"window": "title:File Explorer"}),
        _final("abrí el explorador y leí su ventana", True),
    ]
    model = _scripted(script, requests=requests)
    deps = rig.deps()

    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            deps, _routed(model), text="copia los documentos", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome == TaskOutcome(summary="abrí el explorador y leí su ventana", ok=True)
    assert deps.steps.errors == len(ATTEMPT_TWO_GUESSES) == 5, "five misses, none of them the sixth"
    assert deps.steps.actions == 0, "reads are free: this plan spends no action at all"
    assert TASK_ERROR not in [event.name for event in events]
    assert [event.name for event in events][-1] == TASK_DONE
    assert "failed 6 times without acting" not in json.dumps([event.payload for event in events])

    returns = _tool_returns(requests[-1])
    listed = json.loads(returns[0])
    assert listed["status"] == "ok"
    assert listed["data"]["windowCount"] == 12
    assert "File Explorer (CabinetWClass, pid 9256)" in listed["data"]["lines"]
    # The first miss is what the model reads next: the windows it could have named, foreground
    # first.
    miss = json.loads(returns[1])
    assert miss["status"] == "error"
    assert miss["data"]["targetMissing"] is True
    candidates = miss["data"]["candidates"]
    assert isinstance(candidates, list) and len(candidates) <= 8
    assert candidates[0]["pid"] == 9256
    # At read_tree's 500-character budget the renderer clips the JSON strings, so the *detail*
    # is the intact carrier: it quotes the windows the model can now address.
    assert "'File Explorer' (CabinetWClass, pid 9256)" in miss["detail"]
    # And the sixth call is the one that acted instead of guessing again.
    statuses = [json.loads(item).get("status") for item in returns]
    assert statuses == ["ok", "error", "error", "error", "error", "error", "ok"], statuses
    hit = json.loads(returns[6])
    assert hit["status"] == "ok", hit
    assert hit["data"]["window"] == "File Explorer"


def test_the_three_ceilings_and_the_error_sentence_are_unchanged() -> None:
    """8.1 (d): the fix cannot be read as a ceiling change — pinned, not merely untouched."""
    assert planner_module.MAX_TASK_STEPS == 12
    assert planner_module.MAX_TASK_REFUSALS == 6
    assert planner_module.MAX_TASK_ERRORS == 6
    assert frozenset({"denied", "error"}) == planner_module._FREE_OUTCOMES
    assert str(planner_module.ErrorBudgetExceeded()) == "failed 6 times without acting — stopping"
    assert str(planner_module.ErrorBudgetExceeded(tool="uia.read_tree")) == (
        "failed 6 times without acting — stopping (the last was uia.read_tree)"
    )


def test_the_list_windows_budget_and_the_identity_prompt_are_declared() -> None:
    """8.1 (a)/(e): one tool gets the larger budget; the prompt teaches the identity locators."""
    spec = spec_of(planner_module.list_windows)
    assert spec is not None
    assert spec.observation_chars == planner_module.WINDOW_LIST_CHARS == 1_500
    assert "pid:" in spec.description and "class:" in spec.description

    for other in default_registry().specs():
        if other.name != "uia.list_windows":
            assert other.observation_chars == MAX_OBSERVATION_CHARS, other.name

    prompt = planner_module.PLANNER_PROMPT
    assert "another language" in prompt
    assert "pid:" in prompt and "class:" in prompt and "exe:" in prompt
