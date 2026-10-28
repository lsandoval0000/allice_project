"""Node 4.1 (a)-(f): one structured vision request per observation, and no local model at all.

Everything here is offline. The model is either a ``FunctionModel`` (the answer and the wire form
are both checkable) or a real ``OpenAIChatModel`` whose transport is a ``MockTransport`` that
answers 400/415/422 — which is how "a rejected image" is proven as the *gateway's* response rather
than as a mocked function returning a verdict.

Two things are deliberately asserted about the shape of the call, not about the answer:

* **one request**, not a retry loop: ``retries=0`` on the grounding agent means a malformed answer
  costs one screenshot and is recorded as such. ``len(calls) == 1`` is the assertion;
* **the model cannot author our verdict**: ``available``/``detail``/``model``/``rejected`` and the
  assigned ``id`` are ``SkipJsonSchema`` fields, so the schema the model is shown is exactly
  ``{targets: [{label, x, y, w, h}]}`` in the 0..1000 frame. The evidence is the JSON schema from
  ``AgentInfo.output_tools``, not the class definition.

The answer a real model actually produces is its own test: :data:`FENCED_ARRAY` is the 2026-10-28
live reply in the shape it arrived — a ```` ```json ```` fence around a **bare array**, with prose
around it — and the tests below read it into targets without a second request. That is precisely
the shape a ``ToolCallPart``-building model cannot reproduce, which is why the earlier suite stayed
green while the live run had no targets.

The rest of the node's list lives where its machinery is: the switch-off spy and the budget counter
are the observation policy's (4.1 d/f and 4.2), so their tests are in ``test_planner.py`` beside the
loop that exercises them.
"""

from __future__ import annotations

import ast
from pathlib import Path

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic_ai.messages import (
    BinaryImage,
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, override_allow_model_requests
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from allice_core import paths
from allice_core.config import Settings
from allice_core.control import grounding
from allice_core.control.grounding import MAX_LABEL_CHARS, MAX_TARGETS, GroundingResult
from allice_core.control.screen import MonitorRect
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import RoutedModel

#: The monitor a 1920x1080 capture reports. A box at ``(100, 200, 50, 40)`` in the model's frame is
#: therefore ``(192, 216, 96, 43)`` physical pixels — the arithmetic every other test repeats.
MONITOR: MonitorRect = {"left": 0, "top": 0, "width": 1920, "height": 1080}

#: The PNG signature plus a handful of bytes: the module hands the image through and never decodes
#: it, so these bytes only have to *be* these bytes on the other side.
PNG: bytes = b"\x89PNG\r\n\x1a\n" + bytes(range(16))


def _routed(
    model: Model, *, model_id: str = "mimo-v2.6-flash", fallback: bool = True
) -> RoutedModel:
    """The route the factory would have produced (an inert client: these tests never call out)."""
    return RoutedModel(
        info=ModelInfo(id=model_id, modality="text", endpoint_style="openai-completions"),
        model=model,
        endpoint_style="openai-completions",
        base_url="https://gateway.example.test/v1",
        client=AsyncOpenAI(api_key="test-key", base_url="https://gateway.example.test/v1"),
        used_fallback=fallback,
    )


def _answering(
    boxes: list[dict[str, object]],
    *,
    requests: list[list[ModelMessage]] | None = None,
    infos: list[AgentInfo] | None = None,
) -> FunctionModel:
    """A vision slot that always names ``boxes`` and records what it was asked."""

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if requests is not None:
            requests.append(list(messages))
        if infos is not None:
            infos.append(info)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"targets": boxes})])

    return FunctionModel(model_fn)


def _textual(answer: str, *, requests: list[list[ModelMessage]] | None = None) -> FunctionModel:
    """A vision slot that answers in *text* — what a real model does when it ignores the tool."""

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if requests is not None:
            requests.append(list(messages))
        return ModelResponse(parts=[TextPart(answer)])

    return FunctionModel(model_fn)


def _boxes(*rows: tuple[str, int, int, int, int]) -> list[dict[str, object]]:
    return [
        {"label": label, "x": x, "y": y, "w": w, "h": h} for label, x, y, w, h in rows
    ]


# --------------------------------------------------------------------------- (a) one request


async def test_describe_makes_exactly_one_structured_request_with_the_image() -> None:
    """4.1 (a): one call on the injected route, an image part, and the ``output_type`` schema."""
    requests: list[list[ModelMessage]] = []
    infos: list[AgentInfo] = []
    model = _answering(
        _boxes(("Save", 100, 200, 50, 40)),
        requests=requests,
        infos=infos,
    )

    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        hint="the user's task is: guarda el archivo",
        routed=_routed(model),
    )

    # Exactly one request: a malformed answer must not buy a second screenshot.
    assert len(requests) == 1
    assert result.available is True
    assert [target.label for target in result.targets] == ["Save"]
    assert result.model == "mimo-v2.6-flash"
    assert result.used_fallback is True

    # The question: the six-field shape and the 0..1000 frame, plus the caller's hint.
    prompt_part = requests[0][0].parts[0]
    assert isinstance(prompt_part, UserPromptPart)
    content = prompt_part.content
    assert isinstance(content, list)
    text = content[0]
    assert isinstance(text, str)
    assert "0..1000" in text
    for field in ("label", "x", "y", "w", "h"):
        assert field in text
    assert "guarda el archivo" in text

    # The image: the same bytes, as an image part (not a base64 string we built ourselves).
    image = content[1]
    assert isinstance(image, BinaryImage)
    assert image.data == PNG
    assert image.media_type == "image/png"

    # The schema the model must fill: `targets` and nothing else. Our verdict is not its to write.
    schema = infos[0].output_tools[0].parameters_json_schema
    assert schema["required"] == ["targets"]
    assert set(schema["properties"]) == {"targets"}
    box_schema = schema["$defs"]["ActionTarget"]
    assert set(box_schema["properties"]) == {"label", "x", "y", "w", "h"}
    assert set(box_schema["required"]) == {"label", "x", "y", "w", "h"}


async def test_describe_resolves_the_vision_slot_through_the_app_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """4.1 (a): with no injected route it asks ``ModelResolver().resolve("vision", settings)``."""
    resolved: list[str] = []
    built: list[str] = []

    class FakeResolver:
        """Records the slot it was asked for; the catalog is irrelevant to this assertion."""

        def __init__(self, provider: object = None) -> None:
            self._provider = provider

        def resolve(self, modality: str, settings: Settings | None = None) -> ModelInfo:
            resolved.append(modality)
            return ModelInfo(
                id="mimo-v2.6-flash", modality="text", endpoint_style="google"
            )

    def fake_build(info: ModelInfo, **kwargs: object) -> RoutedModel:
        built.append(info.id)
        return _routed(_answering(_boxes(("OK", 0, 0, 100, 100))), model_id=info.id)

    monkeypatch.setattr(grounding, "ModelResolver", FakeResolver)
    monkeypatch.setattr(grounding, "build_model", fake_build)

    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        settings=Settings.model_validate({"memory": {"enabled": False}}),
    )

    assert resolved == ["vision"]
    assert built == ["mimo-v2.6-flash"]
    assert result.available is True
    assert result.used_fallback is True


# --------------------------------------------------------------------------- (b) validation


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # One box on a 1920x1080 monitor: x/y/w/h are scaled by the monitor's rectangle.
        ([("Save", 100, 200, 50, 40)], [(1, "Save", 192, 216, 96, 43)]),
        # Reading order: top-to-bottom first, then left-to-right, whatever order the model used.
        (
            [
                ("bottom", 0, 900, 100, 50),
                ("right", 500, 100, 100, 50),
                ("left", 10, 100, 100, 50),
            ],
            [
                (1, "left", 19, 108, 192, 54),
                (2, "right", 960, 108, 192, 54),
                (3, "bottom", 0, 972, 192, 54),
            ],
        ),
        # Whitespace is collapsed and the label is cut at 60 characters.
        (
            [("  Save   as…  ", 0, 0, 10, 10)],
            [(1, "Save as…", 0, 0, 19, 10)],
        ),
        # A zero-size box is not clickable: dropped, and counted.
        ([("ghost", 100, 100, 0, 40)], []),
        # A box that runs off the right/bottom edge keeps the visible part.
        ([("edge", 990, 990, 100, 100)], [(1, "edge", 1900, 1069, 19, 10)]),
    ],
)
async def test_boxes_are_denormalised_numbered_and_filtered(
    raw: list[tuple[str, int, int, int, int]], expected: list[tuple[int, str, int, int, int, int]]
) -> None:
    """4.1 (b): the boxes are validated against the monitor, numbered, and bounded."""
    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        routed=_routed(_answering(_boxes(*raw))),
    )

    assert result.available is True
    assert [
        (target.id, target.label, target.x, target.y, target.w, target.h)
        for target in result.targets
    ] == expected
    assert result.dropped == len(raw) - len(expected)


async def test_the_sixty_target_cap_keeps_the_reading_order() -> None:
    """4.1 (b): ``MAX_TARGETS`` is 60; the rest are dropped and counted, never renumbered."""
    boxes = _boxes(*[(f"row {index}", 0, index, 10, 10) for index in range(80)])

    result = await grounding.describe(
        PNG, monitor_rect=MONITOR, routed=_routed(_answering(boxes))
    )

    assert MAX_TARGETS == 60
    assert len(result.targets) == MAX_TARGETS
    assert result.dropped == 20
    assert [target.id for target in result.targets] == list(range(1, MAX_TARGETS + 1))
    assert result.targets[0].label == "row 0"
    assert result.targets[-1].label == "row 59"


async def test_a_label_is_trimmed_to_sixty_characters() -> None:
    """4.1 (b): a long label cannot become a paragraph in the panel or the observation."""
    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        routed=_routed(_answering(_boxes(("x" * 200, 0, 0, 10, 10)))),
    )

    assert len(result.targets[0].label) == MAX_LABEL_CHARS


async def test_an_empty_answer_is_available_but_has_no_targets() -> None:
    """A model that sees nothing says so; that is data, not a crash and not a retry."""
    result = await grounding.describe(
        PNG, monitor_rect=MONITOR, routed=_routed(_answering([]))
    )

    assert isinstance(result, GroundingResult)
    assert result.available is True
    assert result.targets == []
    assert result.detail is not None and "no usable interactive element" in result.detail


async def test_an_empty_screenshot_is_refused_before_any_request() -> None:
    """No image, no request: an empty capture must not become a paid round trip."""
    requests: list[list[ModelMessage]] = []
    result = await grounding.describe(
        b"",
        monitor_rect=MONITOR,
        routed=_routed(_answering([], requests=requests)),
    )

    assert result.available is False
    assert result.detail == "there was no screenshot to ground"
    assert requests == []


#: The answer the live gate actually got on 2026-10-28, in the shape it arrived: a ```` ```json ````
#: fence around a **bare array**, with a sentence before and after, and no ``targets`` key. The
#: boxes were right — ``(42, 251, 183, 205)`` on a 3840x1080 desktop — only the envelope was wrong.
FENCED_ARRAY: str = """\
Based on the screenshot, here are the interactive elements I can see:

```json
[
  {"label": "Guardar button", "x": 42, "y": 251, "w": 183, "h": 205},
  {"label": "Cancelar button", "x": 250, "y": 251, "w": 183, "h": 205},
  {"label": "Abrir button", "x": 42, "y": 576, "w": 183, "h": 204},
  {"label": "Cerrar button", "x": 250, "y": 576, "w": 183, "h": 204}
]
```

Those are all the buttons visible in the window.
"""

#: The four boxes above, denormalised against :data:`MONITOR` and numbered in reading order.
FENCED_TARGETS: list[tuple[int, str, int, int, int, int]] = [
    (1, "Guardar button", 80, 271, 351, 221),
    (2, "Cancelar button", 480, 271, 351, 221),
    (3, "Abrir button", 80, 622, 351, 220),
    (4, "Cerrar button", 480, 622, 351, 220),
]


async def test_a_fenced_bare_array_answer_is_read_as_targets() -> None:
    """The live regression: a text answer the schema rejects still becomes clickable targets.

    On 2026-10-28 the vision slot replied with exactly :data:`FENCED_ARRAY`; ``retries=0`` turned
    that one shape mismatch into a task with no targets and no click. Reading the already-paid-for
    answer locally is what closes that gap without spending a second screenshot.
    """
    result = await grounding.describe(
        PNG, monitor_rect=MONITOR, routed=_routed(_textual(FENCED_ARRAY))
    )

    assert result.available is True
    assert result.rejected is False
    assert result.detail is None
    assert [
        (target.id, target.label, target.x, target.y, target.w, target.h)
        for target in result.targets
    ] == FENCED_TARGETS


async def test_a_text_answer_costs_exactly_one_request() -> None:
    """The tolerant read is local: one request, one image, no follow-up with retry feedback."""
    requests: list[list[ModelMessage]] = []

    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        routed=_routed(_textual(FENCED_ARRAY, requests=requests)),
    )

    assert result.available is True
    assert len(requests) == 1  # never a second request: `retries=0` is the cost guard
    prompt_parts = [part for part in requests[0][0].parts if isinstance(part, UserPromptPart)]
    content = prompt_parts[0].content
    assert isinstance(content, list)
    assert sum(isinstance(item, BinaryImage) for item in content) == 1


@pytest.mark.parametrize(
    "answer",
    [
        # A fence with a single box, which is the literal live form above at n=1.
        'Aquí:\n```json\n[{"label": "Guardar button", "x": 42, "y": 251, "w": 183, "h": 205}]\n```',
        # The same array with no fence at all.
        '[{"label": "Guardar button", "x": 42, "y": 251, "w": 183, "h": 205}]',
        # Prose before and after an unwrapped answer.
        'Seguro. [{"label": "Guardar button", "x": 42, "y": 251, "w": 183, "h": 205}] Listo.',
        # The envelope the schema asks for, inside a fence with prose around it.
        "Aquí están:\n```json\n"
        '{"targets": [{"label": "Guardar button", "x": 42, "y": 251, "w": 183, "h": 205}]}\n'
        "```\nEsos son todos.",
    ],
)
async def test_the_shapes_a_vision_model_emits_are_all_read(answer: str) -> None:
    """(b): fence, bare array and trailing prose are envelope variants, not different answers."""
    result = await grounding.describe(PNG, monitor_rect=MONITOR, routed=_routed(_textual(answer)))

    assert result.available is True
    assert [
        (target.label, target.x, target.y, target.w, target.h) for target in result.targets
    ] == [("Guardar button", 80, 271, 351, 221)]


async def test_unreadable_text_names_the_cause_and_is_not_a_rejection() -> None:
    """A text answer with no JSON is a shape failure: named as such, and never latched (4.1 c)."""
    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        routed=_routed(_textual("I can see four buttons, but not where they are in this frame.")),
    )

    assert result.available is False
    assert result.targets == []
    assert result.rejected is False  # only a gateway 400/415/422 may latch the session
    assert result.detail is not None
    assert "no JSON object or array" in result.detail
    assert "ToolRetryError" in result.detail


async def test_a_malformed_answer_costs_one_request_and_is_reported() -> None:
    """``retries=0``: an unusable answer is a verdict on this attempt, not a second screenshot."""
    requests: list[list[ModelMessage]] = []

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        requests.append(list(messages))
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, {"targets": [{"label": "sin caja"}]})]
        )

    result = await grounding.describe(
        PNG, monitor_rect=MONITOR, routed=_routed(FunctionModel(model_fn))
    )

    assert len(requests) == 1  # one screenshot, one question, one answer
    assert result.available is False
    assert result.targets == []
    # (d): the retry budget alone says nothing; the cause names a shape mismatch, not a rejection.
    assert result.detail is not None and "UnexpectedModelBehavior" in result.detail
    assert "ValidationError" in result.detail
    assert result.rejected is False


# --------------------------------------------------------------------------- (c) the rejection


def _rejecting(status: int, *, message: str = "image input is not supported") -> RoutedModel:
    """A real OpenAI-style model whose transport answers ``status`` — the gateway, not a mock.

    ``httpx2`` is the HTTP client the installed ``openai`` SDK is built on (it vendors httpx under
    that name), so this is the same client class the production route hands the SDK — only the
    transport is replaced, and nothing leaves the process.
    """

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            status,
            json={"error": {"message": message, "type": "invalid_request_error"}},
        )

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    openai_client = AsyncOpenAI(
        api_key="test-key",
        base_url="https://gateway.example.test/v1",
        http_client=client,
    )
    model = OpenAIChatModel(
        "mimo-v2.6-flash", provider=OpenAIProvider(openai_client=openai_client)
    )
    return _routed(model)


@pytest.mark.parametrize("status", [400, 415, 422])
async def test_a_rejected_image_is_reported_with_the_gateway_status(status: int) -> None:
    """4.1 (c): 400/415/422 means "this model cannot take an image", with the number."""
    with override_allow_model_requests(True):  # the transport is mocked; nothing leaves the process
        result = await grounding.describe(
            PNG, monitor_rect=MONITOR, routed=_rejecting(status)
        )

    assert result.available is False
    assert result.rejected is True
    assert result.targets == []
    assert result.detail == f"the configured vision model rejected the image ({status})"


async def test_another_failure_is_not_a_verdict_about_images() -> None:
    """A 429 is this attempt's problem, so it is reported and *not* latched as a rejection."""
    with override_allow_model_requests(True):
        result = await grounding.describe(
            PNG, monitor_rect=MONITOR, routed=_rejecting(429, message="slow down")
        )

    assert result.available is False
    assert result.rejected is False
    assert result.detail == "the vision request failed (429)"


# --------------------------------------------------------------------------- (e) no local model


#: Everything ``grounding.py`` may import: stdlib, the two pydantic packages, and this app.
_ALLOWED_ROOTS: frozenset[str] = frozenset(
    {
        "__future__",
        "collections",
        "json",
        "logging",
        "typing",
        "pydantic",
        "pydantic_ai",
        "allice_core",
    }
)

#: What must never appear: a capture backend, a local inference runtime, an image library.
_FORBIDDEN: frozenset[str] = frozenset(
    {
        "mss",
        "onnxruntime",
        "onnxruntime_gpu",
        "pyautogui",
        "pywinauto",
        "pyperclip",
        "numpy",
        "PIL",
        "torch",
    }
)


def test_the_grounding_module_imports_nothing_that_could_load_a_local_model() -> None:
    """4.1 (e): the module's whole dependency surface is ``pydantic``, ``pydantic_ai`` and stdlib.

    A static read of the source rather than a ``sys.modules`` snapshot: another module in the same
    test session may legitimately have imported ``mss`` (``screen``) or ``onnxruntime`` (voice), and
    a snapshot would then either fail for the wrong reason or have to be taken in a subprocess.
    Every import statement in this file — at module level and inside a function — is checked.
    """
    source = Path(grounding.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)

    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])

    assert roots - _ALLOWED_ROOTS == set()
    assert roots & _FORBIDDEN == set()
    assert "import onnxruntime" not in source
    assert "import mss" not in source


async def test_a_grounding_call_creates_no_models_directory() -> None:
    """4.1 (e): no weights, no download, no cache — the data home gains no ``models`` path."""
    data_home = paths.data_dir()
    assert not (data_home / "models").exists()

    result = await grounding.describe(
        PNG, monitor_rect=MONITOR, routed=_routed(_answering(_boxes(("OK", 0, 0, 10, 10))))
    )

    assert result.available is True
    assert not (data_home / "models").exists()
    # Nothing at all was written: a grounding call is a request, not a cache warm-up.
    assert not data_home.exists() or list(data_home.iterdir()) == []


async def test_a_gateway_error_detail_is_redacted() -> None:
    """A failure's detail goes into an observation and an audit row, so it is masked and bounded."""
    boom = RuntimeError("connection reset (password=hunter2)")

    def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise boom

    result = await grounding.describe(
        PNG,
        monitor_rect=MONITOR,
        routed=_routed(FunctionModel(model_fn)),
    )

    assert result.available is False
    assert result.detail is not None
    assert "hunter2" not in result.detail
    assert "[redacted]" in result.detail
