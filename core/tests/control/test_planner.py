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
from allice_core.control import service as service_module
from allice_core.control.audit import AuditLog, audit_path
from allice_core.control.gate import Gate, policy_for
from allice_core.control.planner import (
    MAX_OBSERVATION_CHARS,
    MAX_TASK_STEPS,
    ControlDeps,
    StepCounter,
    TaskOutcome,
    build_agent,
    click_target_spec,
    default_registry,
    run_task,
)
from allice_core.control.registry import (
    Observation,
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


async def test_the_call_after_the_budget_stops_the_task_with_a_budget_row(tmp_path: Path) -> None:
    """3.6 (c): ``MAX_TASK_STEPS`` tool calls, then ``StepBudgetExceeded`` and an audit row."""
    rig = _rig(tmp_path)
    # The same call forever: a model that never finishes must be stopped by the budget, not by hope.
    model = _scripted([_call("uia.read_tree", {"window": "Notepad"})])

    assert MAX_TASK_STEPS == 12
    with rig.bus.subscribe() as queue:
        outcome = await run_task(
            rig.deps(), _routed(model), text="bucle", gate=rig.gate, service=rig.service
        )
        events = _drain(queue)

    assert outcome is None
    assert len(rig.calls) == MAX_TASK_STEPS  # the 13th call never reached dispatch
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

