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
from allice_core.control.audit import AuditLog
from allice_core.control.gate import Gate
from allice_core.control.planner import (
    MAX_OBSERVATION_CHARS,
    MAX_TASK_STEPS,
    ControlDeps,
    StepCounter,
    TaskOutcome,
    build_agent,
    default_registry,
    run_task,
)
from allice_core.control.registry import (
    Observation,
    Registry,
    ToolSpec,
    spec_of,
)
from allice_core.control.service import ControlService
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
from allice_core.llm.opencode import RoutedModel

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
    """Two fake tools over the real ``Registry``, recording every dispatch.

    ``fail_on`` makes one of them raise, which is how (g) proves a tool failure is an
    ``Observation(status="error")`` for the model rather than a crash.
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
    rig = _rig(tmp_path, registry=_fake_registry([], fail_on="read_tree"))
    requests: list[list[ModelMessage]] = []
    model = _scripted(
        [_call("uia.read_tree", {"window": "Notepad"}), _final("la ventana no respondió", False)],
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


async def test_the_grounding_switch_applies_to_the_next_task(tmp_path: Path) -> None:
    """3.6 (f): the switch is read per decision — the next task sees it, the current one did not."""
    observation = Observation(
        status="ok",
        summary="1 UIA line from a custom-drawn window",
        tree_unusable=True,
    )
    rig = _rig(
        tmp_path,
        registry=_fake_registry([], observation=observation),
        grounding=False,
    )
    requests: list[list[ModelMessage]] = []

    def script() -> FunctionModel:
        return _scripted(
            [_call("uia.read_tree", {"window": "Skia"}), _final("sin árbol", False)],
            requests=requests,
        )

    await run_task(rig.deps(), _routed(script()), text="uno", gate=rig.gate, service=rig.service)
    without = json.loads(_tool_returns(requests[-1])[0])
    assert without["treeUnusable"] is True
    assert "note" not in without

    rig.document["permissions"] = {"computerControl": True, "grounding": True}
    requests.clear()
    await run_task(rig.deps(), _routed(script()), text="dos", gate=rig.gate, service=rig.service)
    with_note = json.loads(_tool_returns(requests[-1])[0])
    assert with_note["treeUnusable"] is True
    # On, but not built: the model is told so instead of being invited to invent coordinates.
    assert "vision grounding is not available" in with_note["note"]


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
