"""Vision grounding: one structured request on the ``vision`` slot, boxes in, targets out.

**There is no local model here.** Branch 4's backend (R-010, ESC-2/ESC-6 accepted) is the model the
user already pays for on the ``vision`` slot, asked one question about one screenshot. No ONNX
session, no weights, no download, no VRAM: this module imports ``pydantic``/``pydantic_ai`` and
stdlib only — never ``mss``, never ``onnxruntime``, never a detector — and a grounding call creates
no path under the data home (the screenshot is bytes in memory, from
:mod:`allice_core.control.screen`). Node 1.7 proved the capability with one real request
(``IMAGE_SUPPORTED=true``: a 64x64 PNG of a digit, sent as a
:class:`~pydantic_ai.messages.BinaryImage` part), so the shape below is measured, not assumed.

**One call per observation, and the answer is read tolerantly.** ``describe`` builds one
``Agent(model, output_type=GroundingResult, retries=0)`` and runs it once with the prompt plus a
``BinaryImage`` part. ``retries=0`` is deliberate: PydanticAI's default retry re-sends the *whole*
conversation, screenshot included, and the cost guard is one request per unusable-UIA observation.

A model that answers in **text** instead of filling the output tool is what vision models actually
do — measured on 2026-10-28, ``mimo-v2.6-flash`` replied with a ```` ```json ```` fence around a
bare array of boxes, which the schema rejects because the envelope is ``{"targets": [...]}``. That
answer has already been paid for, so it is captured with
:func:`pydantic_ai.capture_run_messages` and read here: a fence, a bare top-level array and prose
around the JSON are all accepted, at the same one-request cost. Only an answer that cannot be read
at all is recorded as ``available=False``, with the retry's cause in ``detail`` so ``audit.jsonl``
can tell a shape mismatch from an image rejection.

A rejection (HTTP 400/415/422) is *not* a failure to hide: it comes back as ``available=False`` with
the gateway's status, and the caller latches it for the session (4.1 c).

**The model answers in a 0..1000 frame; the executor clicks physical pixels.** The class below is
both the structured-output schema and the result, which is why some of its fields are
:data:`~pydantic.json_schema.SkipJsonSchema`: ``available``/``detail``/``model`` are *our* verdict
and must not be authorable by the model, so they stay out of the schema it is shown. ``x``/``y``/
``w``/``h`` arrive normalised and leave **denormalised into physical screen pixels** against the
captured monitor's rectangle — the mapping is ``monitor.left + x * monitor.width // 1000``, never an
assumption that the monitor starts at ``(0, 0)`` (this desktop's second display starts at
``x = 1920``). ``id`` is assigned 1..n in reading order at that same moment, so "target 3" means one
element for the model, the executor and the panel.

**The route is the one the whole app uses.** ``build_model(ModelResolver().resolve("vision", …))``:
the vision slot's catalog entry through the opencode-go factory. A ``google``-style entry is
re-routed to openai-completions with ``used_fallback=True`` by that factory — the proven path — and
the result records ``model`` and ``used_fallback`` so nothing downstream claims a provider that did
not serve the request.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic.json_schema import SkipJsonSchema
from pydantic_ai import Agent, capture_run_messages
from pydantic_ai.exceptions import UnexpectedModelBehavior
from pydantic_ai.messages import BinaryImage, ModelMessage, ModelResponse

from allice_core.config import Settings, load_settings
from allice_core.control.redact import redact_text
from allice_core.llm.opencode import RoutedModel, build_model
from allice_core.llm.resolver import ModelResolver

if TYPE_CHECKING:  # the rectangle type only: importing ``screen`` would pull in the capture module
    from allice_core.control.screen import MonitorRect

__all__ = [
    "GROUNDING_PROMPT",
    "GROUNDING_TIMEOUT_SECONDS",
    "MAX_LABEL_CHARS",
    "MAX_TARGETS",
    "NORMALISED_FRAME",
    "REJECTION_STATUSES",
    "ActionTarget",
    "GroundingResult",
    "describe",
]

logger = logging.getLogger(__name__)

#: The frame the model is asked to use: both axes normalised to 0..1000, origin top-left.
NORMALISED_FRAME: Final = 1000

#: How many targets one answer may carry. A window with more interactive elements than this is a
#: list or a canvas, and the model's own answer would be a wall of boxes that spends the planner's
#: observation budget (``planner.MAX_OBSERVATION_CHARS``) on one step.
MAX_TARGETS: Final = 60

#: How long an element's label may be. Long enough for a menu item, short enough for a panel row.
MAX_LABEL_CHARS: Final = 60

#: A hung gateway must not park a task forever; the value is generous because a large screenshot
#: takes a while to upload on a slow line.
GROUNDING_TIMEOUT_SECONDS: Final = 60.0

#: The statuses an image-blind gateway answers with. A 401/403/429/5xx is not a verdict about the
#: image and must not be recorded as one.
REJECTION_STATUSES: Final[frozenset[int]] = frozenset({400, 415, 422})

#: What a rejected image is reported as. ``{status}`` is the gateway's own number, because "the
#: model rejected this" and "the key is wrong" are different problems with different fixes.
REJECTION_DETAIL: Final = "the configured vision model rejected the image ({status})"

#: How much of the underlying cause's message a shape failure carries. ``detail`` is clipped at
#: ``redact.MAX_ARG_CHARS`` (200) by :func:`~allice_core.control.redact.redact_text`, so the verdict
#: and the cause's *type names* have to fit ahead of the message — those are what the audit reader
#: uses to tell a shape mismatch from a gateway rejection.
_CAUSE_CHARS: Final = 60

#: How much of a validation error a shape failure carries. Every rejection of a whole target list
#: repeats one error per field, so the bounded part is the useful part.
_REASON_CHARS: Final = 60

#: The question. It names the content, the exact envelope, and the coordinate frame, in that order:
#: a model that has to guess any of the three produces boxes nobody can click. The envelope is
#: spelled as the schema spells it (``{"targets": [...]}``) because that is what
#: :class:`GroundingResult` validates — a bare array is read tolerantly (:func:`_read_answer`), but
#: the prompt should not be the reason the answer has to be.
GROUNDING_PROMPT: Final = """\
You are looking at one screenshot of a Windows desktop. List the interactive elements you can
actually see: buttons, menu items, tabs, text fields, checkboxes, toolbar icons, list rows that can
be clicked.

Rules:
- Only elements that are visible in this screenshot. Do not describe what the program usually shows.
- Answer with one JSON object in exactly this shape, and nothing else:
  {"targets": [{"label": "Save", "x": 42, "y": 251, "w": 183, "h": 205}]}
  `targets` is the only key: it holds one such object per element. No bare array, no prose.
- Coordinates are normalised to a 0..1000 frame: `x` and `y` are the left and top edge of the box
  as a fraction of the image's width and height, `w` and `h` its size in the same frame. (0, 0) is
  the image's top-left corner and (1000, 1000) its bottom-right.
- `label` is what a person would call the element, 60 characters or fewer, in the language of the
  screen.
- If the screenshot shows no interactive element you can identify, return {"targets": []}.
"""

#: Appended to the prompt when the caller has something worth saying (the goal, the window).
HINT_TEMPLATE: Final = "\nContext for this screenshot: {hint}"

#: The JSON reader used to find the answer inside a text reply. ``raw_decode`` returns the value and
#: the index where it ended, which is what makes trailing prose and a closing fence harmless.
_JSON: Final = json.JSONDecoder()


class ActionTarget(BaseModel):
    """One clickable element, in **physical screen pixels** once :func:`describe` has validated it.

    On the wire ``x``/``y``/``w``/``h`` are the model's 0..1000 normalised box; :func:`describe`
    rewrites them against the captured monitor's rectangle before the value leaves this module. The
    box is the *element's* rectangle, so the click point is its centre —
    ``(x + w // 2, y + h // 2)`` — which is what ``input.click_target`` computes.

    ``id`` is assigned by us in reading order (top-to-bottom, then left-to-right), so it is not in
    the schema the model sees: the model says "target 3" only because we numbered the answer.

    There is deliberately **no field validator here**. The same class carries the model's normalised
    box and the executor's physical one, so a "clamp to 0..1000" rule would clip a 1920-px
    coordinate on the way out; the frame is enforced once, in :func:`_validated`, where the
    direction of the conversion is known.
    """

    model_config = ConfigDict(frozen=True)

    id: SkipJsonSchema[int] = 0
    label: str = Field(
        description="What the element is, as a person would name it (60 characters or fewer)."
    )
    x: int = Field(description="Left edge in the 0..1000 normalised frame.")
    y: int = Field(description="Top edge in the 0..1000 normalised frame.")
    w: int = Field(description="Width in the 0..1000 normalised frame.")
    h: int = Field(description="Height in the 0..1000 normalised frame.")


class GroundingResult(BaseModel):
    """One grounding attempt: the model's answer, validated, plus what really happened.

    The model supplies ``targets`` only. ``available``, ``detail``, ``model``, ``used_fallback`` and
    ``dropped`` are skipped from the JSON schema it is shown — they are the caller's verdict, and a
    model that could author ``available: false`` would be reporting on itself.

    ``available`` means "this attempt produced something usable": ``False`` with ``rejected`` set
    means the gateway refuses images (a session-wide fact), while ``False`` without it means this
    attempt failed (a timeout, a missing screenshot) and the next one may succeed.
    """

    model_config = ConfigDict(frozen=True)

    targets: list[ActionTarget] = Field(
        description="Every interactive element visible in the screenshot, in the 0..1000 frame."
    )
    available: SkipJsonSchema[bool] = True
    detail: SkipJsonSchema[str | None] = None
    model: SkipJsonSchema[str] = ""
    used_fallback: SkipJsonSchema[bool] = False
    rejected: SkipJsonSchema[bool] = False
    dropped: SkipJsonSchema[int] = 0

    def payload(self) -> list[dict[str, object]]:
        """The target list as the planner shows it to the model — exactly six fields per row."""
        return [
            {
                "id": target.id,
                "label": target.label,
                "x": target.x,
                "y": target.y,
                "w": target.w,
                "h": target.h,
            }
            for target in self.targets
        ]


async def describe(
    png: bytes,
    *,
    monitor_rect: MonitorRect,
    hint: str = "",
    settings: Settings | None = None,
    routed: RoutedModel | None = None,
    timeout: float = GROUNDING_TIMEOUT_SECONDS,
) -> GroundingResult:
    """Ask the vision slot where the interactive elements are — exactly one request.

    A text answer that misses the output tool (a fence, a bare array, prose around the JSON) is
    read from the captured response at that same one-request cost; it is never re-asked, because
    ``retries=0`` exists so a malformed answer cannot buy a second screenshot.

    Args:
        png: The screenshot, as PNG bytes (never a path: a file would outlive the task).
        monitor_rect: The rectangle :func:`~allice_core.control.screen.capture` grabbed, in physical
            pixels. Every returned box is mapped back through it.
        hint: One line of context (the goal, the window). Sent as text, after the rules.
        settings: The document to resolve the ``vision`` slot from. Defaults to the settings file.
        routed: An already-built model (tests, and a caller that wants the slot resolved once per
            task). ``None`` resolves ``ModelResolver().resolve("vision", settings)`` through
            :func:`~allice_core.llm.opencode.build_model` — the same factory the app uses.
        timeout: Ceiling for the single request.

    Returns:
        :class:`GroundingResult`. Never raises: a gateway error, an image rejection, a timeout and
        an unusable answer are all data (``available=False`` plus a detail), because the planner has
        to be able to say *why* it could not see, and branch 4's whole point is that this fallback
        is allowed to fail.
    """
    if not png:
        return GroundingResult(
            targets=[], available=False, detail="there was no screenshot to ground"
        )

    if routed is None:
        try:
            document = settings if settings is not None else load_settings()
            routed = build_model(ModelResolver().resolve("vision", document))
        except Exception as exc:  # no key, a broken catalog entry: data, not a crash
            logger.info("grounding could not build the vision model: %s", exc)
            return GroundingResult(
                targets=[], available=False, detail=redact_text(f"{type(exc).__name__}: {exc}")
            )

    agent: Agent[None, GroundingResult] = Agent(
        routed.model, output_type=GroundingResult, retries=0
    )
    prompt = GROUNDING_PROMPT
    if hint:
        prompt += HINT_TEMPLATE.format(hint=hint.strip()[:300])

    try:
        with capture_run_messages() as captured:
            result = await agent.run(
                [prompt, BinaryImage(data=png, media_type="image/png")], timeout=timeout
            )
    except TimeoutError:
        return GroundingResult(
            targets=[],
            available=False,
            detail=f"the vision request did not answer within {timeout:g} s",
            model=routed.info.id,
            used_fallback=routed.used_fallback,
        )
    except UnexpectedModelBehavior as exc:
        # The model answered in text instead of filling the output tool (a fence, a bare array,
        # prose around the JSON). That answer is already paid for: read it here, never re-ask.
        return _read_text_answer(exc, captured, monitor_rect, routed)
    except Exception as exc:
        return _failed(exc, routed)

    return _validated(result.output, monitor_rect, routed)


def _failed(exc: BaseException, routed: RoutedModel) -> GroundingResult:
    """Turn a gateway failure into the one distinction the caller acts on: rejection or not."""
    status = _status_of(exc)
    rejected = status is not None and status in REJECTION_STATUSES
    if rejected:
        detail = REJECTION_DETAIL.format(status=status)
    elif status is not None:
        detail = f"the vision request failed ({status})"
    else:
        detail = redact_text(f"the vision request failed: {type(exc).__name__}: {exc}")
    return GroundingResult(
        targets=[],
        available=False,
        detail=detail,
        model=routed.info.id,
        used_fallback=routed.used_fallback,
        rejected=rejected,
    )


def _status_of(exc: BaseException) -> int | None:
    """The HTTP status carried anywhere in an exception chain.

    PydanticAI raises :class:`~pydantic_ai.exceptions.ModelHTTPError`, but the OpenAI SDK's own
    error (which it wraps) already carries ``status_code`` — and a gateway that rejects an image
    part fails inside the SDK. Walking the chain by attribute keeps the verdict honest for both.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        status = getattr(current, "status_code", None)
        if isinstance(status, int) and not isinstance(status, bool):
            return status
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return None


def _read_text_answer(
    exc: UnexpectedModelBehavior,
    messages: Sequence[ModelMessage],
    monitor_rect: MonitorRect,
    routed: RoutedModel,
) -> GroundingResult:
    """Recover the model's text answer — after the output tool went unfilled — without re-asking.

    This is the path the live 2026-10-28 run needed: the model wrote a ```` ```json ```` fence
    around a bare array, the schema wanted ``{"targets": [...]}``, and ``retries=0`` turned that
    single shape mismatch into a dead task. The request is already spent and the response is in
    ``messages``, so the boxes are read locally and then go through :func:`_validated` exactly like
    a tool call's. Anything still unreadable is a verdict on *this attempt* — ``rejected`` stays
    ``False``, so the caller's image-rejection latch (4.1 c) cannot fire on a parse error — and the
    detail names the retry's cause so ``audit.jsonl`` distinguishes the two.
    """
    answer, reason = _read_answer(_last_text(messages))
    if answer is not None:
        recovered = _validated(answer, monitor_rect, routed)
        logger.info(
            "grounding read %d target(s) from a text answer without a retry",
            len(recovered.targets),
        )
        return recovered
    return GroundingResult(
        targets=[],
        available=False,
        detail=redact_text(
            f"the vision answer was not a target list ({reason}); "
            f"the request ended with {_cause(exc)}"
        ),
        model=routed.info.id,
        used_fallback=routed.used_fallback,
    )


def _last_text(messages: Sequence[ModelMessage]) -> str:
    """The answer the model actually wrote, from the last response it produced (``""`` if none)."""
    for message in reversed(messages):
        if isinstance(message, ModelResponse):
            return message.text or ""
    return ""


def _read_answer(text: str) -> tuple[GroundingResult | None, str]:
    """Read a text reply as targets: a fenced block, a bare array, or JSON inside prose.

    The model is asked for ``{"targets": [...]}``, but the shapes it emits are not guaranteed —
    a ```` ```json ```` fence, a bare top-level array, a sentence before and after. All three are
    the same answer, so they are all accepted here; deciding *what* to read is :func:`_json_values`,
    which starts at every ``{``/``[`` and lets ``raw_decode`` end the value. Returns the validated
    envelope and, when there is none, the reason it could not be read (for the failure detail).
    """
    if not text.strip():
        return None, "the answer carried no text to read"
    seen_json = False
    unreadable: ValidationError | None = None
    for payload in _json_values(text):
        seen_json = True
        envelope = _envelope(payload)
        if envelope is None:
            continue
        try:
            return GroundingResult.model_validate(envelope), ""
        except ValidationError as exc:  # a box without its fields: the next value may be whole
            unreadable = unreadable or exc
    if unreadable is not None:
        return None, f"the boxes did not validate: {_compact(unreadable)[:_REASON_CHARS]}"
    if seen_json:
        return None, "the JSON was neither a box array nor an object holding a 'targets' array"
    return None, "the answer contained no JSON object or array"


def _json_values(text: str) -> Iterator[object]:
    """Every JSON value that starts anywhere in ``text``, in the order it appears.

    Scanning beats fence-matching: a fence is only backticks and a ``json`` tag, so the first brace
    *inside* it is where the answer starts, and ``raw_decode`` stops at the value's end. That one
    rule covers a fenced block, a bare array and a sentence on either side of the JSON, without a
    regex whose escaping is harder to keep right than the behaviour it buys.
    """
    for index, char in enumerate(text):
        if char not in "{[":
            continue
        try:
            value, _ = _JSON.raw_decode(text, index)
        except ValueError:
            continue
        yield value


def _envelope(payload: object) -> dict[str, object] | None:
    """``payload`` in the schema's envelope: a bare top-level array *is* the target list."""
    if isinstance(payload, list):
        return {"targets": payload}
    if isinstance(payload, dict) and isinstance(payload.get("targets"), list):
        return {"targets": payload["targets"]}
    return None


def _cause(exc: BaseException) -> str:
    """The exception chain under ``exc``, by type name, with the deepest message attached.

    ``UnexpectedModelBehavior`` says only "retries exhausted"; what it was raised from says why —
    an output tool whose arguments did not validate (``ValidationError``), or a text answer that
    was not the envelope (``ToolRetryError``). Those type names are the distinction a person
    reading ``audit.jsonl`` acts on: a shape mismatch is our prompt/schema problem, an image
    rejection is the gateway's, and they need different fixes.
    """
    names = [type(exc).__name__]
    deepest = exc
    seen = {id(exc)}
    current = exc.__cause__ if exc.__cause__ is not None else exc.__context__
    while current is not None and id(current) not in seen and len(names) < 3:
        seen.add(id(current))
        names.append(type(current).__name__)
        deepest = current
        current = current.__cause__ if current.__cause__ is not None else current.__context__
    return f"{' from '.join(names)}: {_compact(deepest)[:_CAUSE_CHARS]}"


def _compact(value: object) -> str:
    """One line: error messages are multi-line and ``detail`` is a single audit field."""
    return " ".join(str(value).split())


def _validated(
    answer: GroundingResult,
    monitor_rect: MonitorRect,
    routed: RoutedModel,
) -> GroundingResult:
    """Denormalise, drop what cannot be clicked, number the rest in reading order, cap at 60."""
    monitor = monitor_rect
    width = int(monitor["width"])
    height = int(monitor["height"])
    left = int(monitor["left"])
    top = int(monitor["top"])
    if width <= 0 or height <= 0:  # pragma: no cover - a capture never reports an empty rectangle
        return GroundingResult(
            targets=[],
            available=False,
            detail="the captured monitor had no area, so no target could be mapped",
            model=routed.info.id,
            used_fallback=routed.used_fallback,
        )

    boxes: list[ActionTarget] = []
    dropped = 0
    for box in answer.targets:
        # The normalised box, trimmed to the frame so a box that runs off the edge keeps its
        # visible part instead of being thrown away — and so a model that writes 1200 loses the
        # overhang rather than the whole answer.
        x = max(0, min(box.x, NORMALISED_FRAME))
        y = max(0, min(box.y, NORMALISED_FRAME))
        w = max(0, min(box.w, NORMALISED_FRAME - x))
        h = max(0, min(box.h, NORMALISED_FRAME - y))
        if w <= 0 or h <= 0:
            dropped += 1
            continue
        px = left + x * width // NORMALISED_FRAME
        py = top + y * height // NORMALISED_FRAME
        pw = w * width // NORMALISED_FRAME
        ph = h * height // NORMALISED_FRAME
        if pw <= 0 or ph <= 0:  # degenerate *after* denormalising: unclickable at this resolution
            dropped += 1
            continue
        label = " ".join(box.label.split())[:MAX_LABEL_CHARS]
        if not label:
            dropped += 1
            continue
        boxes.append(ActionTarget(label=label, x=px, y=py, w=pw, h=ph))

    boxes.sort(key=lambda target: (target.y, target.x))
    if len(boxes) > MAX_TARGETS:
        dropped += len(boxes) - MAX_TARGETS
        boxes = boxes[:MAX_TARGETS]

    numbered = [
        target.model_copy(update={"id": index}) for index, target in enumerate(boxes, start=1)
    ]
    detail = (
        None
        if numbered
        else "the vision model named no usable interactive element in this screenshot"
    )
    return GroundingResult(
        targets=numbered,
        available=True,
        detail=detail,
        model=routed.info.id,
        used_fallback=routed.used_fallback,
        dropped=dropped,
    )
