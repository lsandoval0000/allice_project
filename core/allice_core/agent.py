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
import os
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TypeAlias

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent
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
from allice_core.llm.mood import Mood, MoodStreamFilter, parse_mood
from allice_core.llm.opencode import KEY_ENV_VAR, NoKeyError, RoutedModel, build_model
from allice_core.llm.resolver import ModelResolver

__all__ = [
    "MEMORY_CONTEXT_MAX_CHARS",
    "RETRIEVAL_TIMEOUT_SECONDS",
    "SYSTEM_PROMPT",
    "ChatAgent",
    "ChatMessage",
    "ChatRole",
    "ModelProvider",
    "SkillReply",
    "SkillRouter",
    "TurnMemory",
    "TurnModality",
    "TurnStatus",
    "routing_model_provider",
    "to_model_messages",
]

logger = logging.getLogger(__name__)

#: Max length of a detail string that goes into a user-visible error bubble.
_MAX_DETAIL = 400

#: How long a turn waits for memory before answering without it. A warm embedder answers in
#: milliseconds; past this the reply goes out and the late result is discarded.
RETRIEVAL_TIMEOUT_SECONDS: Final = 0.3

#: Hard cap on the injected block. Mirrors ``memory.retriever.BLOCK_MAX_CHARS``; repeated here
#: because the agent deliberately imports no part of the memory package (the collaborator is a
#: protocol), and a prompt that grows past this is a latency bug in the voice loop.
MEMORY_CONTEXT_MAX_CHARS: Final = 600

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

#: How a turn was *delivered*: typed into the chat box, or spoken through the voice loop.
#: Distinct from ``config.Modality`` (chat/vision/utility), which picks the model.
TurnModality: TypeAlias = Literal["chat", "voice"]

#: How a turn ended, as persisted on its assistant row.
TurnStatus: TypeAlias = Literal["ok", "error", "cancelled"]


@dataclass(frozen=True, slots=True)
class SkillReply:
    """What a skill route answers: the bubble's line, and which skill decided on it.

    The router has already done the work — matched the turn, started (or refused) the run — so this
    is only the text the person reads. It is published verbatim as one ``reply.delta``, which is why
    it must be the whole truth in one line: the router never gets a second chance to correct it.
    """

    skill: str
    text: str


#: ``(message, turnId) -> SkillReply | None``: an optional collaborator that answers a turn itself.
#:
#: ``None`` means "no skill is close enough" (or matching is off) and the model answers as it always
#: has. The turn id is passed because a router that starts something wants to log which turn asked
#: for it. Asynchronous: the production router embeds the query off the event loop and awaits the
#: runner's start, and a chat turn must not be blocked by either.
SkillRouter: TypeAlias = Callable[[str, str], Awaitable[SkillReply | None]]


class TurnMemory(Protocol):
    """What the agent needs from memory; implemented by ``memory.service``.

    Deliberately synchronous: the assistant row is written from the turn's ``finally``, where the
    turn may already be cancelled and must not await anything. Implementations swallow their own
    failures, and the agent guards every call regardless — memory can never break a reply.
    """

    def record_user(self, turn_id: str, text: str, *, modality: str) -> int:
        """Persist the user's message before the model call; returns the ``messages.id``."""
        ...

    def record_assistant(
        self,
        turn_id: str,
        text: str,
        *,
        modality: str,
        status: str,
        mood: str | None,
    ) -> None:
        """Persist the assistant row, whatever way the turn ended."""
        ...

    def context_block(self, query: str) -> str:
        """Facts worth injecting into this turn's instructions (``""`` when there are none)."""
        ...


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
    """Keep the subscription key out of anything user-visible or logged."""
    key = os.environ.get(KEY_ENV_VAR, "").strip()
    return text.replace(key, "***") if key else text


def _describe_failure(exc: BaseException) -> str:
    detail = str(exc).strip() or type(exc).__name__
    return _redact(f"{type(exc).__name__}: {detail}")[:_MAX_DETAIL]


class ChatAgent:
    """Runs chat turns and publishes their progress as bus events."""

    def __init__(
        self,
        bus: EventBus,
        *,
        model_provider: ModelProvider,
        memory: TurnMemory | None = None,
        skill_router: SkillRouter | None = None,
    ) -> None:
        self._bus = bus
        self._model_provider = model_provider
        self._memory = memory
        self._skill_router = skill_router

    @property
    def memory(self) -> TurnMemory | None:
        """The memory collaborator (``None`` ⇒ every turn behaves exactly as before SP-5)."""
        return self._memory

    @property
    def skill_router(self) -> SkillRouter | None:
        """The optional skill route (``None`` ⇒ every turn goes to the model, as before SP-7)."""
        return self._skill_router

    async def run_turn(
        self,
        turn_id: str,
        message: str,
        history: Sequence[ChatMessage] = (),
        *,
        modality: TurnModality = "chat",
    ) -> None:
        """Stream one reply for ``message``; never raises, but lets cancellation through.

        The user row is written *before* the model call and the assistant row from a ``finally``,
        so a barge-in (``CancelledError``, which ``except Exception`` does not catch) and an
        upstream failure are both persisted — with the text the user actually saw.

        A skill route answers the turn when one is configured and a description is close enough
        (:data:`allice_core.skills.matcher.MATCH_THRESHOLD`): the reply is then one ``reply.delta``
        naming the skill plus ``reply.done``, no model is prepared, and the run's progress arrives
        as ``task.*`` events under the runner's own id.
        """
        self._remember_user(turn_id, message, modality)
        status: TurnStatus = "error"
        mood: Mood | None = None
        emitted: list[str] = []
        text = ""

        try:
            # The one seam a skill answers through: after the user row is persisted (so the turn is
            # remembered either way) and before any model is prepared (so a skill turn never pays
            # for one). A miss returns None and everything below runs byte-identically.
            skill_reply = await self._route_to_skill(turn_id, message)
            if skill_reply is not None:
                # A skill answered. One line, then done (the run's own progress travels as task.*
                # events under the runner's id). ``reply.start`` is deliberately skipped: it names
                # the model that is answering, and no model answered here.
                text = skill_reply.text
                emitted.append(text)
                await self._publish_delta(turn_id, text)
                await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
                status = "ok"
                return

            try:
                routed = self._model_provider("chat")
            except NoKeyError as exc:
                await self._fail(turn_id, _describe_failure(exc))
                return
            except Exception as exc:
                logger.error("could not prepare the chat model: %s", _describe_failure(exc))
                await self._fail(
                    turn_id, f"could not prepare the chat model: {_describe_failure(exc)}"
                )
                return

            await self._bus.publish(REPLY_START, ReplyStart(turnId=turn_id, model=routed.info.id))
            await self._bus.publish(
                BACKEND_STATUS, BackendStatus(state="ready", detail=f"chat model {routed.info.id}")
            )

            agent: Agent[None, str] = Agent(
                routed.model, instructions=await self._instructions(message)
            )
            stream = MoodStreamFilter()
            try:
                async with agent.run_stream(
                    message, message_history=to_model_messages(history)
                ) as result:
                    async for delta in result.stream_text(delta=True, debounce_by=None):
                        visible = stream.feed(delta)
                        if visible:
                            emitted.append(visible)
                            await self._publish_delta(turn_id, visible)
                    text = await result.get_output()
            except Exception as exc:
                logger.error("chat turn %s failed: %s", turn_id, _describe_failure(exc))
                await self._fail(turn_id, _describe_failure(exc))
                return

            tail = stream.finalize()
            if tail:
                emitted.append(tail)
                await self._publish_delta(turn_id, tail)

            # Mood follows `done` (sub-plan acceptance: "mood event emitted after done"): the UI
            # finishes the bubble first, then animates the chip/avatar.
            mood = parse_mood(text)
            await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))
            await self._bus.publish(
                REPLY_MOOD,
                ReplyMood(turnId=turn_id, mood=mood.mood, intensity=mood.intensity),
            )
            status = "ok"
        except asyncio.CancelledError:
            # Barge-in. Explicit, and before the generic handler: `except Exception` would let
            # this through unlabelled. Never `except BaseException` — nothing here may swallow it.
            status = "cancelled"
            raise
        finally:
            self._remember_assistant(
                turn_id,
                text if status == "ok" else "".join(emitted),
                modality=modality,
                status=status,
                mood=mood,
            )

    async def _publish_delta(self, turn_id: str, text: str) -> None:
        await self._bus.publish(REPLY_DELTA, ReplyDelta(turnId=turn_id, text=text))

    async def _route_to_skill(self, turn_id: str, message: str) -> SkillReply | None:
        """Ask the optional skill router; ``None`` hands the turn to the model.

        The router is advisory, so a failure is a reason to answer with the model rather than to
        fail the turn — the same bargain ``_memory_block`` makes. ``CancelledError`` is the one
        exception that passes through untouched: a barge-in while routing is still a barge-in, and
        swallowing it here would leave a cancelled turn that looks finished.
        """
        router = self._skill_router
        if router is None:
            return None
        try:
            return await router(message, turn_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "skill routing for turn %s failed, so the model answers: %s",
                turn_id,
                _describe_failure(exc),
            )
            return None

    async def _instructions(self, message: str) -> str:
        """The system prompt, plus this turn's memory block when there is one."""
        return SYSTEM_PROMPT + await self._memory_block(message)

    async def _memory_block(self, message: str) -> str:
        """Retrieve the remembered context for ``message``; ``""`` whenever anything is off.

        Retrieval is best-effort by contract: no collaborator, a cold embedder, an empty table,
        a broken database, a thread that hangs past :data:`RETRIEVAL_TIMEOUT_SECONDS` — every one
        of those must produce a reply that is byte-identical to one without memory. The thread
        hop keeps a SQLite read off the event loop; the timeout bounds it, and a late result is
        simply discarded.
        """
        memory = self._memory
        if memory is None:
            return ""
        try:
            block = await asyncio.wait_for(
                asyncio.to_thread(memory.context_block, message),
                RETRIEVAL_TIMEOUT_SECONDS,
            )
        except asyncio.CancelledError:
            # Barge-in while waiting for memory: propagate, never swallow.
            raise
        except Exception as exc:
            logger.debug("memory: no context for this turn (%s)", exc)
            return ""
        return block[:MEMORY_CONTEXT_MAX_CHARS]

    async def _fail(self, turn_id: str, detail: str) -> None:
        await self._bus.publish(BACKEND_STATUS, BackendStatus(state="error", detail=detail))
        await self._bus.publish(REPLY_ERROR, ReplyError(turnId=turn_id, detail=detail))
        await self._bus.publish(REPLY_DONE, ReplyDone(turnId=turn_id))

    def _remember_user(self, turn_id: str, message: str, modality: TurnModality) -> None:
        """Write the user row; a memory failure is logged and never touches the reply."""
        memory = self._memory
        if memory is None:
            return
        try:
            memory.record_user(turn_id, message, modality=modality)
        except Exception as exc:
            logger.warning("memory: user row for turn %s not recorded: %s", turn_id, exc)

    def _remember_assistant(
        self,
        turn_id: str,
        text: str,
        *,
        modality: TurnModality,
        status: TurnStatus,
        mood: Mood | None,
    ) -> None:
        """Write the assistant row from the turn's ``finally``.

        ``text`` for a completed turn loses its mood tag (the tag is transport, never content);
        for a cancelled or failed turn it is exactly the deltas that were published.
        """
        memory = self._memory
        if memory is None:
            return
        body = parse_mood(text).text if status == "ok" else text
        try:
            memory.record_assistant(
                turn_id,
                body,
                modality=modality,
                status=status,
                mood=mood.mood if mood is not None else None,
            )
        except Exception as exc:
            logger.warning("memory: assistant row for turn %s not recorded: %s", turn_id, exc)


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
        info = active_resolver.resolve(modality, settings)
        return build_model(info, base_url=settings.opencode.base_url)

    return provide
