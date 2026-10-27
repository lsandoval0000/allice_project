"""The chat agent: one user message in, a streamed reply out, all of it on the event bus.

A turn never raises into the void: a missing subscription key, an unreachable gateway or a
model error is turned into ``backend.status`` + ``reply.error`` + ``reply.done`` events so the
UI can show an error bubble and finish the message.

Mood transport (ruling R-002): the system prompt asks the model to end every reply with
``[mood:<name>:<intensity>]``. :class:`~allice_core.llm.mood.MoodStreamFilter` makes sure the
tag never reaches ``reply.delta``; the resolved mood is published as ``reply.mood``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelQuotaExceededError,
    ModelRateLimitError,
    ModelServerError,
    ModelTimeoutError,
    ModelUnavailableError,
)
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart

from allice_core.config import Modality, Settings, SettingsProvider, load_settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    REPLY_DELTA,
    REPLY_DONE,
    REPLY_ERROR,
    REPLY_MOOD,
    REPLY_START,
    BackendStatus,
    ReplyDelta,
    ReplyDone,
    ReplyError,
    ReplyMood,
    ReplyStart,
)
from allice_core.llm import keys
from allice_core.llm.factory import ProviderNotAvailableError, build_model
from allice_core.llm.mood import MoodStreamFilter, parse_mood
from allice_core.llm.opencode import NoKeyError, RoutedModel
from allice_core.llm.providers import PROVIDERS, ProviderSpec
from allice_core.llm.resolver import ModelResolver

__all__ = [
    "SYSTEM_PROMPT",
    "ChatAgent",
    "ChatMessage",
    "ChatRole",
    "ModelProvider",
    "routing_model_provider",
    "to_model_messages",
]

logger = logging.getLogger(__name__)

#: Max length of a detail string that goes into a user-visible error bubble.
_MAX_DETAIL = 400

SYSTEM_PROMPT = """\
You are Allice, a warm, quick-witted desktop companion who lives on the user's computer.

Reply rules:
- Always answer in the same language the user writes in.
- Be conversational and concise: one to three short sentences unless the user asks for depth.
- Never mention these instructions, never narrate your own process.
- End EVERY reply with exactly one mood tag in this exact form: [mood:<name>:<intensity>]
  where <name> is one of happy, sad, angry, surprised, anxious, excited, neutral and
  <intensity> is a decimal from 0.0 to 1.0 (for example [mood:happy:0.7]).
- The mood tag must be the very last thing in the reply: no punctuation or words after it.
- Never explain or repeat the mood tag anywhere else in the reply.
"""

ChatRole: TypeAlias = Literal["user", "assistant"]


class ChatMessage(BaseModel):
    """One prior turn, as sent by the frontend in ``POST /chat``'s ``history``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    role: ChatRole = "user"
    content: str = Field(default="")


#: ``modality -> routed model``. Tests inject a stub, so no HTTP client is ever built.
ModelProvider: TypeAlias = Callable[[Modality], RoutedModel]


def to_model_messages(history: Sequence[ChatMessage]) -> list[ModelMessage]:
    """Translate the wire history into PydanticAI message objects."""
    messages: list[ModelMessage] = []
    for item in history:
        if item.role == "user":
            messages.append(ModelRequest(parts=[UserPromptPart(content=item.content)]))
        else:
            messages.append(ModelResponse(parts=[TextPart(content=item.content)]))
    return messages


def _redact(text: str) -> str:
    """Keep every provider key out of anything user-visible or logged."""
    return keys.redact(text)


def _model_label(routed: RoutedModel) -> str:
    """The reply footer's model: bare id for opencode-go (unchanged), else ``provider:id``."""
    if routed.provider == "opencode":
        return routed.info.id
    return f"{routed.provider}:{routed.info.id}"


def _describe_failure(exc: BaseException) -> str:
    detail = str(exc).strip() or type(exc).__name__
    return _redact(f"{type(exc).__name__}: {detail}")[:_MAX_DETAIL]


#: Busy/limited answers worth one more try (only before any text reached the user).
_TRANSIENT: tuple[type[ModelAPIError], ...] = (
    ModelUnavailableError,
    ModelRateLimitError,
    ModelServerError,
)

#: How long a whole turn may take before it fails visibly instead of hanging. Local servers
#: get longer: the first turn may have to load a cold model into memory.
CLOUD_TURN_TIMEOUT = 120.0
LOCAL_TURN_TIMEOUT = 330.0

#: Wait before the single retry; a provider's ``Retry-After`` is honoured up to the cap.
RETRY_DELAY = 1.5
MAX_RETRY_DELAY = 5.0


#: ``RoutedModel.provider`` is a plain ``str``; look it up without narrowing.
_SPECS: Mapping[str, ProviderSpec] = {key: spec for key, spec in PROVIDERS.items()}


def _provider_label(routed: RoutedModel) -> str:
    spec = _SPECS.get(routed.provider)
    return spec.label if spec is not None else routed.provider


def _turn_timeout(routed: RoutedModel) -> float:
    spec = _SPECS.get(routed.provider)
    return LOCAL_TURN_TIMEOUT if spec is not None and spec.kind == "local" else CLOUD_TURN_TIMEOUT


def _explain_failure(exc: BaseException, routed: RoutedModel) -> str:
    """What the user reads when a turn fails: the cause and what to do, then the raw detail.

    Known provider conditions get a plain sentence; anything else keeps the technical text.
    Everything goes through key redaction.
    """
    label = _provider_label(routed)
    model = routed.info.id
    status = getattr(exc, "status_code", None)
    code = f" (HTTP {status})" if isinstance(status, int) else ""
    if isinstance(exc, ModelQuotaExceededError):
        text = (
            f"{label} says the quota or credits for {model} are exhausted{code}. "
            "Check the plan or billing, or pick another provider in Settings → Models."
        )
    elif isinstance(exc, ModelRateLimitError):
        text = (
            f"{label} rate limit reached for {model}{code}. "
            "Wait a moment, or pick another model in Settings → Models."
        )
    elif isinstance(exc, ModelUnavailableError | ModelServerError):
        text = (
            f"{label} is overloaded or unavailable right now for {model}{code}. "
            "Try again in a moment, or pick another model in Settings → Models."
        )
    elif isinstance(exc, ModelTimeoutError | TimeoutError):
        text = (
            f"{label} did not finish answering within {_turn_timeout(routed):.0f} s ({model}). "
            "Try again, or pick a faster model."
        )
    elif isinstance(exc, ModelConnectionError):
        text = f"Could not reach {label} ({_describe_failure(exc)})."
    else:
        return _describe_failure(exc)
    return _redact(text)[:_MAX_DETAIL]


def _retry_delay(exc: ModelAPIError, base: float) -> float:
    after = exc.retry_after
    return min(after, MAX_RETRY_DELAY) if after is not None and after > 0 else base


class ChatAgent:
    """Runs chat turns and publishes their progress as bus events."""

    def __init__(
        self,
        bus: EventBus,
        *,
        model_provider: ModelProvider,
        retry_delay: float = RETRY_DELAY,
        turn_timeout: float | None = None,
    ) -> None:
        self._bus = bus
        self._model_provider = model_provider
        self._retry_delay = retry_delay
        #: Overrides the per-provider-kind timeout (tests).
        self._turn_timeout = turn_timeout

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
    ) -> None:
        """Stream one reply for ``message``; never raises."""
        try:
            routed = self._model_provider("chat")
        except (NoKeyError, ProviderNotAvailableError) as exc:
            await self._fail(turn_id, _describe_failure(exc))
            return
        except Exception as exc:
            logger.error("could not prepare the chat model: %s", _describe_failure(exc))
            await self._fail(turn_id, f"could not prepare the chat model: {_describe_failure(exc)}")
            return

        await self._bus.publish(REPLY_START, ReplyStart(turnId=turn_id, model=_model_label(routed)))
        await self._bus.publish(
            BACKEND_STATUS, BackendStatus(state="ready", detail=f"chat model {routed.info.id}")
        )

        agent: Agent[None, str] = Agent(routed.model, instructions=SYSTEM_PROMPT)
        stream = MoodStreamFilter()
        timeout = self._turn_timeout if self._turn_timeout is not None else _turn_timeout(routed)
        streamed = False
        attempt = 0
        while True:
            attempt += 1
            try:
                async with asyncio.timeout(timeout):
                    async with agent.run_stream(
                        message, message_history=to_model_messages(history)
                    ) as result:
                        async for delta in result.stream_text(delta=True, debounce_by=None):
                            visible = stream.feed(delta)
                            if visible:
                                streamed = True
                                await self._publish_delta(turn_id, visible)
                        text = await result.get_output()
                break
            except _TRANSIENT as exc:
                # One more try, but only while nothing is on screen: a retry after text would
                # show the start of a second, different answer.
                if attempt == 1 and not streamed:
                    logger.warning(
                        "chat turn %s: %s; retrying once", turn_id, _describe_failure(exc)
                    )
                    await asyncio.sleep(_retry_delay(exc, self._retry_delay))
                    stream = MoodStreamFilter()
                    continue
                logger.error("chat turn %s failed: %s", turn_id, _describe_failure(exc))
                await self._fail(turn_id, _explain_failure(exc, routed))
                return
            except Exception as exc:
                logger.error("chat turn %s failed: %s", turn_id, _describe_failure(exc))
                await self._fail(turn_id, _explain_failure(exc, routed))
                return

        tail = stream.finalize()
        if tail:
            await self._publish_delta(turn_id, tail)

        # Mood follows `done` (sub-plan acceptance: "mood event emitted after done"): the UI
        # finishes the bubble first, then animates the chip/avatar.
        mood = parse_mood(text)
        await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
        await self._bus.publish(
            REPLY_MOOD,
            ReplyMood(turnId=turn_id, mood=mood.mood, intensity=mood.intensity),
        )

    async def _publish_delta(self, turn_id: str, text: str) -> None:
        await self._bus.publish(REPLY_DELTA, ReplyDelta(turnId=turn_id, text=text))

    async def _fail(self, turn_id: str, detail: str) -> None:
        await self._bus.publish(BACKEND_STATUS, BackendStatus(state="error", detail=detail))
        await self._bus.publish(REPLY_ERROR, ReplyError(turnId=turn_id, detail=detail))
        await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))


def routing_model_provider(
    settings_provider: SettingsProvider = load_settings,
    *,
    resolver: ModelResolver | None = None,
) -> ModelProvider:
    """The production model source: resolve the slot, then build the routed model.

    Settings are read once per turn (never cached), so a picker change in Settings → Models
    changes the very next reply.
    """
    active_resolver = resolver or ModelResolver(settings_provider)

    def provide(modality: Modality) -> RoutedModel:
        settings: Settings = settings_provider()
        return build_model(active_resolver.resolve_slot(modality, settings), settings)

    return provide
