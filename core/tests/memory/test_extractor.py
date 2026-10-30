"""Node 4(a)(b)(c): structured extraction — the operations, the validation and the apply.

No network and no model: the batch is a canned :class:`MemoryOps`, and the only thing that
touches a model is the ``utility``-slot assertion, which raises before any request is built.

Node 8.4 lives here too: the language of the facts comes from the user's own turn, is stated in
the instructions and the prompt, and a batch answered in another language is re-asked once rather
than filtered after the fact. The model seam is a local ``FunctionModel``, as everywhere else in
the suite.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from openai import AsyncOpenAI
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from allice_core import paths
from allice_core.config import Modality
from allice_core.llm.catalog import ModelInfo
from allice_core.llm.opencode import NoKeyError, RoutedModel
from allice_core.memory import HashingEmbedder, MemoryStore
from allice_core.memory import service as memory_service
from allice_core.memory.embedder import Embedder
from allice_core.memory.extractor import (
    MAX_FACT_CHARS,
    EpisodeDigest,
    EpisodeSummary,
    EpisodeTranscript,
    FactOp,
    LanguageMismatch,
    MemoryOpRejected,
    MemoryOps,
    TurnSnapshot,
    UtilityExtractor,
    apply_ops,
    apply_summaries,
    detect_language,
    extraction_instructions,
    summary_instructions,
    turn_prompt,
)
from allice_core.memory.service import MemoryService

#: The exact turn the packaged run's scenario 5 sent, and the answer it got (worklog 3.3).
SPANISH_TURN: tuple[str, str] = (
    "Me llamo Luis y vivo en Sevilla. Recuérdalo.",
    "¡Hola Luis! Vives en Sevilla, España. Lo recordaré.",
)

#: The two rows the extraction wrote for it, and the Spanish they should have been (worklog 3.3).
MEASURED_PORTUGUESE: tuple[str, ...] = (
    "O utilizador chama-se Luis.",
    "Luis vive em Sevilha (Sevilla), Espanha.",
)
MEASURED_SPANISH: tuple[str, ...] = (
    "Se llama Luis.",
    "Luis vive en Sevilla (Sevilla), España.",
)


@pytest.fixture()
def db_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path))
    return tmp_path / "allice.db"


@pytest.fixture()
def store(db_file: Path) -> Iterator[MemoryStore]:
    opened = MemoryStore.open(db_file)
    try:
        yield opened
    finally:
        opened.close()


@pytest.fixture()
def embedder() -> HashingEmbedder:
    return HashingEmbedder()


def _turn(
    store: MemoryStore,
    *,
    turn_id: str = "turn-1",
    user: str = "Me llamo Luis.",
    assistant: str = "Encantada, Luis.",
    modality: str = "chat",
) -> TurnSnapshot:
    """Record one turn the way the agent does, and return the snapshot extraction sees."""
    store.add_message(turn_id, "user", user)
    store.add_message(turn_id, "assistant", assistant)
    rows = store.messages(turn_id=turn_id)
    return TurnSnapshot(
        turn_id=turn_id,
        user_text=user,
        assistant_text=assistant,
        modality=modality,
        message_ids=tuple(row.id for row in rows),
        known_facts=tuple(store.facts()),
    )


def test_a_canned_batch_adds_updates_and_forgets_exactly_once(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)
    keep = store.add_fact("Trabaja en Allice.", embedder.embed(["Trabaja en Allice."])[0])
    stale = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    ops = MemoryOps(
        ops=[
            FactOp(op="add", text="Odia el café.", source_msg_ids=list(turn.message_ids)),
            FactOp(op="update", fact_id=keep, text="Trabaja en Allice, en el equipo de voz."),
            FactOp(op="delete", fact_id=stale),
        ]
    )

    result = apply_ops(store, embedder, ops, turn)

    assert (result.added, result.updated, result.forgotten) == (1, 1, 1)
    assert result.total == 3
    live = {fact.id: fact.text for fact in store.facts()}
    assert live[keep] == "Trabaja en Allice, en el equipo de voz."
    assert "Odia el café." in live.values()
    # Soft-deleted: the row stays (with deleted=1), the vector row is gone, kNN cannot return it.
    forgotten = store.get_fact(stale)
    assert forgotten is not None and forgotten.deleted is True
    nearby = store.search_facts(embedder.embed(["Vive en Madrid"])[0], k=5)
    assert all(match.fact.id != stale for match in nearby)


def test_an_update_of_an_unknown_fact_is_rejected_and_nothing_is_written(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)
    ops = MemoryOps(
        ops=[
            FactOp(op="add", text="Se llama Luis."),
            FactOp(op="update", fact_id=999, text="Inventado."),
        ]
    )

    with pytest.raises(MemoryOpRejected, match="unknown fact 999"):
        apply_ops(store, embedder, ops, turn)

    assert store.facts() == []


def test_a_delete_of_an_unknown_fact_is_rejected_and_nothing_is_written(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)
    existing = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])

    with pytest.raises(MemoryOpRejected, match="unknown fact 12345"):
        apply_ops(
            store,
            embedder,
            MemoryOps(
                ops=[
                    FactOp(op="add", text="Se llama Luis."),
                    FactOp(op="delete", fact_id=12345),
                ]
            ),
            turn,
        )

    assert [fact.id for fact in store.facts()] == [existing]
    assert store.get_fact(existing).deleted is False  # type: ignore[union-attr]


def test_a_hallucinated_source_message_id_is_rejected(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)

    with pytest.raises(MemoryOpRejected, match="not written by turn"):
        apply_ops(
            store,
            embedder,
            MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.", source_msg_ids=[999])]),
            turn,
        )

    assert store.facts() == []


def test_provenance_defaults_to_the_turn_and_is_stored_on_the_fact(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)

    apply_ops(store, embedder, MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]), turn)

    (fact,) = store.facts()
    assert fact.source_msg_ids == turn.message_ids
    assert set(fact.source_msg_ids) <= set(turn.message_ids)


def test_a_fact_text_is_trimmed_and_bounded(store: MemoryStore, embedder: Embedder) -> None:
    turn = _turn(store)

    apply_ops(
        store,
        embedder,
        MemoryOps(ops=[FactOp(op="add", text="  Odia\n el   café.\t")]),
        turn,
    )

    (fact,) = store.facts()
    assert fact.text == "Odia el café."

    apply_ops(
        store, embedder, MemoryOps(ops=[FactOp(op="add", text="x" * (MAX_FACT_CHARS + 40))]), turn
    )
    assert max(len(item.text) for item in store.facts()) == MAX_FACT_CHARS


def test_an_operation_without_text_is_rejected(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store)

    with pytest.raises(MemoryOpRejected, match="has no text"):
        apply_ops(store, embedder, MemoryOps(ops=[FactOp(op="add", text="   ")]), turn)


def test_an_empty_batch_writes_nothing(store: MemoryStore, embedder: Embedder) -> None:
    turn = _turn(store)

    result = apply_ops(store, embedder, MemoryOps(ops=[]), turn)

    assert result.total == 0
    assert store.facts() == []


def test_a_turn_with_no_recorded_messages_cannot_own_a_fact(
    store: MemoryStore, embedder: Embedder
) -> None:
    orphan = TurnSnapshot(
        turn_id="ghost", user_text="hola", assistant_text="hola", modality="chat", message_ids=()
    )

    with pytest.raises(MemoryOpRejected, match="no recorded messages"):
        apply_ops(
            store, embedder, MemoryOps(ops=[FactOp(op="add", text="Se llama Luis.")]), orphan
        )

    assert store.facts() == []


def test_the_prompt_carries_the_known_facts_and_the_turn_ids(
    store: MemoryStore, embedder: Embedder
) -> None:
    turn = _turn(store, user="Me llamo Luis.", assistant="Encantada, Luis.")
    fact = store.add_fact("Vive en Madrid.", embedder.embed(["Vive en Madrid."])[0])
    snapshot = TurnSnapshot(
        turn_id=turn.turn_id,
        user_text=turn.user_text,
        assistant_text=turn.assistant_text,
        modality=turn.modality,
        message_ids=turn.message_ids,
        known_facts=tuple(store.facts()),
    )

    prompt = turn_prompt(snapshot)

    assert f"[{fact}] Vive en Madrid." in prompt
    for message_id in turn.message_ids:
        assert str(message_id) in prompt
    assert "Me llamo Luis." in prompt


def test_summaries_for_an_episode_that_was_not_offered_are_rejected(
    store: MemoryStore,
) -> None:
    store.add_message("turn-1", "user", "hola")

    with pytest.raises(MemoryOpRejected, match="not a summary candidate"):
        apply_summaries(
            store,
            EpisodeDigest(summaries=[EpisodeSummary(episode_id=404, summary="Inventada.")]),
            [],
        )


def test_a_summary_is_written_for_a_closed_episode(store: MemoryStore) -> None:
    store.add_message("turn-1", "user", "hola", ts=1_000.0)
    store.add_message("turn-2", "user", "hola otra vez", ts=10_000.0)  # closes the first episode
    (closed,) = store.summary_candidates()
    transcript = EpisodeTranscript(
        id=closed.id,
        started_at=closed.started_at,
        ended_at=closed.ended_at,
        messages=tuple(store.episode_messages(closed.id)),
    )

    written = apply_summaries(
        store,
        EpisodeDigest(summaries=[EpisodeSummary(episode_id=closed.id, summary="  Saludo.  ")]),
        [transcript],
    )

    assert written == 1
    assert store.episodes()[0].summary == "Saludo."


async def test_the_extractor_asks_the_utility_slot_and_never_falls_back() -> None:
    """R-002: housekeeping calls use ``utility``; a failure there is the caller's to handle."""
    seen: list[Modality] = []

    def provider(modality: Modality) -> RoutedModel:
        seen.append(modality)
        raise NoKeyError("utility is not configured")

    extractor = UtilityExtractor(provider)
    turn = TurnSnapshot(
        turn_id="turn-1", user_text="hola", assistant_text="hola", modality="chat", message_ids=(1,)
    )

    with pytest.raises(NoKeyError):
        await extractor.extract(turn)

    assert seen == ["utility"]


# ------------------------------------------------------------- node 8.4: the facts' language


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


def _ops_json(*facts: str) -> str:
    """The structured answer a utility model would return for ``facts``."""
    return json.dumps({"ops": [{"op": "add", "text": fact} for fact in facts]})


class ScriptedUtility:
    """The ``utility`` slot as a local model: one canned answer per request, and what it heard."""
    def __init__(self, *answers: str) -> None:
        self.answers = answers
        self.modalities: list[Modality] = []
        self.instructions: list[str] = []
        self.prompts: list[str] = []
        self.requests = 0

    def __call__(self, modality: Modality) -> RoutedModel:
        self.modalities.append(modality)

        def model_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            index = min(self.requests, len(self.answers) - 1)
            self.requests += 1
            self.instructions.append(info.instructions or "")
            self.prompts.append(
                "\n".join(
                    part.content
                    for message in messages
                    for part in message.parts
                    if isinstance(part, UserPromptPart) and isinstance(part.content, str)
                )
            )
            return ModelResponse(parts=[TextPart(self.answers[index])])

        return _routed(FunctionModel(model_fn))


def _spanish_turn() -> TurnSnapshot:
    """The exact turn scenario 5 sent, with its two recorded message ids."""
    user, assistant = SPANISH_TURN
    return TurnSnapshot(
        turn_id="turn-s5",
        user_text=user,
        assistant_text=assistant,
        modality="chat",
        message_ids=(4, 5),
    )


def test_the_language_it_can_tell_apart_is_detected_from_the_measured_text() -> None:
    """8.4(a)/(d): es/pt/en from script and stopwords only — no language-detection package.

    The two Portuguese rows are the packaged run's own artefact (ids 2 and 3); the Spanish
    sentences beside them are what the same turn should have written.
    """
    assert detect_language(SPANISH_TURN[0]) == "es"
    assert detect_language(" ".join(MEASURED_SPANISH)) == "es"
    assert detect_language(" ".join(MEASURED_PORTUGUESE)) == "pt"
    assert detect_language("My name is Luis and I live in Seville.") == "en"
    # It reports "und" instead of guessing: a proper noun is not a language.
    assert detect_language("Luis") == "und"


def test_the_spanish_turn_is_named_in_the_instructions_and_the_prompt() -> None:
    """8.4(a): one explicit sentence, and the ambiguous "language the user writes in" is gone.

    The prompt carries two authors — the user's turn and the assistant's reply — which is why the
    model was free to answer in Portuguese; the sentence names the user as the source.
    """
    instructions = extraction_instructions("es")
    prompt = turn_prompt(_spanish_turn())

    assert "Spanish" in instructions
    assert "Spanish" in prompt
    assert "in the language the user writes in" not in instructions
    assert "never in the assistant's language" in instructions
    assert "never in the assistant's language" in prompt
    assert "Portuguese" not in instructions + prompt


def test_an_undetermined_language_still_names_the_user_as_the_source() -> None:
    """8.4(a): a language it cannot tell is stated as unknown, never guessed as English."""
    turn = TurnSnapshot(
        turn_id="turn-x",
        user_text="Luis",
        assistant_text="Hello Luis!",
        modality="chat",
        message_ids=(1, 2),
    )

    prompt = turn_prompt(turn)

    assert "not identifiable" in prompt
    assert "never in the assistant's language" in prompt
    assert "English" not in prompt


def test_the_summary_instructions_carry_the_same_rule() -> None:
    """8.4(b): a summary is written in the session's language, named the same way."""
    assert "Spanish" in summary_instructions("es")
    assert "Portuguese" in summary_instructions("pt")
    assert "in the language of the session" not in summary_instructions("es")


async def test_the_summariser_resolves_the_language_from_the_episode(
    store: MemoryStore,
) -> None:
    """8.4(b): the episode's own user lines decide it — the caller has no language to forget."""
    user, _assistant = SPANISH_TURN
    store.add_message("turn-1", "user", user, ts=1_000.0)
    store.add_message("turn-2", "user", "Otra pregunta distinta.", ts=10_000.0)
    (closed,) = store.summary_candidates()
    transcript = EpisodeTranscript(
        id=closed.id,
        started_at=closed.started_at,
        ended_at=closed.ended_at,
        messages=tuple(store.episode_messages(closed.id)),
    )
    scripted = ScriptedUtility(
        json.dumps({"summaries": [{"episode_id": closed.id, "summary": "Charla."}]})
    )

    digest = await UtilityExtractor(scripted).summarise([transcript])

    assert digest.summaries[0].summary == "Charla."
    assert "Spanish" in scripted.instructions[-1]


async def test_the_extractor_rejects_a_portuguese_answer_to_a_spanish_turn() -> None:
    """8.4(c): a confidently wrong language raises; nothing is filtered or dropped here."""
    scripted = ScriptedUtility(_ops_json(*MEASURED_PORTUGUESE))

    with pytest.raises(LanguageMismatch, match="Portuguese"):
        await UtilityExtractor(scripted).extract(_spanish_turn())


async def test_a_batch_in_another_language_is_re_asked_once_and_nothing_is_dropped(
    store: MemoryStore, embedder: Embedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8.4(c): the service's existing one-retry re-asks with the language restated.

    Exactly one re-ask, no op silently dropped: filtering the Portuguese rows afterwards would
    lose the fact the user asked to remember, which is worse than one extra utility call.
    """
    monkeypatch.setattr(memory_service, "EXTRACT_RETRY_DELAY_SECONDS", 0.0)
    scripted = ScriptedUtility(_ops_json(*MEASURED_PORTUGUESE), _ops_json(*MEASURED_SPANISH))
    service = MemoryService(store, embedder, extractor=UtilityExtractor(scripted))
    user, assistant = SPANISH_TURN
    service.record_user("turn-s5", user, modality="chat")
    service.record_assistant("turn-s5", assistant, modality="chat", status="ok", mood=None)

    deadline = time.monotonic() + 10.0
    while service.pending_extractions and time.monotonic() < deadline:
        await asyncio.sleep(0.01)

    assert scripted.requests == 2, "one answer plus exactly one re-ask"
    assert scripted.modalities == ["utility", "utility"]
    assert "Spanish" in scripted.instructions[0]
    assert "Spanish" in scripted.prompts[0]
    assert "Spanish" in scripted.instructions[1], "the re-ask restates the language"

    written = sorted(fact.text for fact in store.facts())
    assert written == sorted(MEASURED_SPANISH), "every op survived the re-ask"
    assert service.failed_extractions == 0
