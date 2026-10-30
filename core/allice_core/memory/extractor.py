"""Structured extraction: one model call per turn, then an all-or-nothing apply.

The model is asked for **operations**, never for a paragraph: ``add`` a new fact, ``update`` a
fact it was shown, or ``delete`` one that is no longer true. Prose would be unparsable, and a
format the code has to guess at is a format that eventually writes garbage into the database.

Three rules make the write safe, and all three are enforced here rather than in the prompt:

* **Nothing is written until the whole batch validates.** :func:`apply_ops` plans every operation
  first (checking that each ``fact_id`` exists and is live, that each fact text is usable, and
  that every operation's provenance is a subset of the message ids written for this turn). A
  batch with one invented id is rejected whole — a half-applied batch is worse than none.
* **Provenance is required.** ``source_msg_ids`` names the ``messages`` rows the fact came from.
  A model that invents a message id, or cites a message from another turn, has its batch
  rejected; the column is what makes "why do you know this?" answerable.
* **Embeddings happen before the transaction.** :class:`~allice_core.memory.db.MemoryStore` takes
  vectors, not text, so an embedding failure cannot leave a fact row without its vector row.

The extraction call itself targets the ``utility`` modality (ruling R-002): it is housekeeping,
it must never compete with the reply's model, and it must never silently fall back to the chat
slot. The scheduler in :mod:`allice_core.memory.service` owns the retry/cooldown policy; this
module owns only the call and the validation.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol, TypeAlias

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent

from allice_core.config import Modality
from allice_core.llm.opencode import RoutedModel
from allice_core.memory.db import Fact, MemoryStore, Message, Vector
from allice_core.memory.embedder import Embedder

__all__ = [
    "EPISODE_BATCH",
    "EPISODE_MESSAGE_LIMIT",
    "LANGUAGE_NAMES",
    "MAX_FACT_CHARS",
    "MAX_KNOWN_FACTS",
    "EpisodeDigest",
    "EpisodeSummary",
    "EpisodeTranscript",
    "ExtractTurn",
    "FactOp",
    "FactOpResult",
    "LanguageMismatch",
    "MemoryOpRejected",
    "MemoryOps",
    "ModelProvider",
    "TurnSnapshot",
    "UtilityExtractor",
    "apply_ops",
    "apply_summaries",
    "detect_language",
    "extraction_instructions",
    "summary_instructions",
    "turn_prompt",
]

#: A fact is one atomic statement. Longer text is truncated, not rejected: a verbose but true
#: fact is still worth keeping, and the retriever's 160-char line budget trims it again anyway.
MAX_FACT_CHARS: Final = 240

#: How many known facts one extraction prompt carries (the candidates an update can name).
MAX_KNOWN_FACTS: Final = 40

#: How much of one message one summary prompt carries.
EPISODE_MESSAGE_MAX_CHARS: Final = 280

#: How many messages of one closed episode a summary prompt carries (the newest ones win).
EPISODE_MESSAGE_LIMIT: Final = 24

#: How many closed episodes one summary call covers.
EPISODE_BATCH: Final = 4

#: Who resolves a modality to a model. Mirrors ``agent.ModelProvider`` without importing it (the
#: agent imports memory, never the other way round).
ModelProvider: TypeAlias = Callable[[Modality], RoutedModel]


class MemoryOpRejected(ValueError):
    """The batch referenced something that does not exist; **nothing** was written."""


class LanguageMismatch(RuntimeError):
    """The batch was confidently written in another language than the turn's own (node 8.4).

    Raised *before* anything is written, on purpose: the service's existing one-retry
    (:meth:`~allice_core.memory.service.MemoryService._ask`) re-asks with the language restated.
    Dropping the offending operations instead would silently lose the fact the user asked for.
    """


@dataclass(frozen=True, slots=True)
class TurnSnapshot:
    """The finished turn extraction reads: what was said, and the rows that recorded it."""

    turn_id: str
    user_text: str
    assistant_text: str
    modality: str
    message_ids: tuple[int, ...]
    known_facts: tuple[Fact, ...] = ()


@dataclass(frozen=True, slots=True)
class EpisodeTranscript:
    """A closed episode, as much of it as one summary call should read."""

    id: int
    started_at: float
    ended_at: float
    messages: tuple[Message, ...]


class FactOp(BaseModel):
    """One requested change to ``semantic_facts``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    op: Literal["add", "update", "delete"]
    text: str = ""
    fact_id: int | None = None
    source_msg_ids: list[int] = Field(default_factory=list)


class MemoryOps(BaseModel):
    """The extractor's structured output: the operations for one turn."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    ops: list[FactOp] = Field(default_factory=list)


class EpisodeSummary(BaseModel):
    """One closed episode's one-line summary."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    episode_id: int
    summary: str


class EpisodeDigest(BaseModel):
    """The summariser's structured output."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    summaries: list[EpisodeSummary] = Field(default_factory=list)


class ExtractTurn(Protocol):
    """What :class:`~allice_core.memory.service.MemoryService` needs from an extractor.

    Both calls are one structured request on the ``utility`` slot. A resolution failure must
    raise (the service turns it into a cooldown), never fall back to the chat model.
    """

    async def extract(self, turn: TurnSnapshot) -> MemoryOps:
        """The fact operations for one finished turn."""
        ...

    async def summarise(self, episodes: Sequence[EpisodeTranscript]) -> EpisodeDigest:
        """One-line summaries for closed episodes that do not have one yet."""
        ...


@dataclass(frozen=True, slots=True)
class FactOpResult:
    """How many operations of each kind were applied."""

    added: int = 0
    updated: int = 0
    forgotten: int = 0

    @property
    def total(self) -> int:
        """Operations that changed a row."""
        return self.added + self.updated + self.forgotten


@dataclass(frozen=True, slots=True)
class _Step:
    """A validated operation, ready to apply (the vector is filled in afterwards)."""

    op: Literal["add", "update", "delete"]
    text: str
    fact_id: int | None
    source_msg_ids: tuple[int, ...]


def apply_ops(
    store: MemoryStore,
    embedder: Embedder,
    ops: MemoryOps,
    turn: TurnSnapshot,
    *,
    now: float | None = None,
) -> FactOpResult:
    """Apply ``ops`` to ``store`` atomically, or reject the whole batch.

    Args:
        store: The memory store (its own write methods join the transaction opened here).
        embedder: Embedding backend; every ``add``/``update`` text is embedded first.
        ops: The extractor's operations.
        turn: The turn they were extracted from — the only legal provenance.
        now: Timestamp for the rows; defaults to the store's clock.

    Returns:
        The number of facts added, updated and soft-deleted.

    Raises:
        MemoryOpRejected: an operation referenced an unknown/deleted fact, cited a message id
            that is not part of this turn, or carried no usable text. Nothing was written.
    """
    steps = _plan(store, ops, turn)
    if not steps:
        return FactOpResult()

    embedding_steps = [step for step in steps if step.op != "delete"]
    vectors: list[Vector] = []
    if embedding_steps:
        matrix = embedder.embed([step.text for step in embedding_steps])
        vectors = [row for row in matrix]

    added = updated = forgotten = 0
    with store.transaction():
        for step, vector in zip(embedding_steps, vectors, strict=True):
            if step.op == "add":
                store.add_fact(
                    step.text,
                    vector,
                    source_msg_ids=step.source_msg_ids,
                    now=now,
                )
                added += 1
            else:
                assert step.fact_id is not None  # narrowed by _plan
                if not store.update_fact(
                    step.fact_id,
                    step.text,
                    vector,
                    source_msg_ids=step.source_msg_ids,
                    now=now,
                ):
                    # A concurrent forget won the race: the whole batch rolls back.
                    raise MemoryOpRejected(f"fact {step.fact_id} is no longer live")
                updated += 1
        for step in steps:
            if step.op != "delete":
                continue
            assert step.fact_id is not None  # narrowed by _plan
            if not store.forget_fact(step.fact_id, now=now):
                raise MemoryOpRejected(f"fact {step.fact_id} is no longer live")
            forgotten += 1

    return FactOpResult(added=added, updated=updated, forgotten=forgotten)


def apply_summaries(
    store: MemoryStore,
    digest: EpisodeDigest,
    candidates: Sequence[EpisodeTranscript],
) -> int:
    """Store the summaries for the episodes that were actually offered.

    Returns:
        The number of summaries written.

    Raises:
        MemoryOpRejected: the digest names an episode that was not a candidate.
    """
    allowed = {candidate.id for candidate in candidates}
    wanted: list[tuple[int, str]] = []
    for entry in digest.summaries:
        text = " ".join(entry.summary.split())
        if not text:
            continue
        if entry.episode_id not in allowed:
            raise MemoryOpRejected(f"episode {entry.episode_id} was not a summary candidate")
        wanted.append((entry.episode_id, text[:MAX_FACT_CHARS]))
    written = 0
    with store.transaction():
        for episode_id, text in wanted:
            if store.set_episode_summary(episode_id, text):
                written += 1
    return written


def _plan(
    store: MemoryStore,
    ops: MemoryOps,
    turn: TurnSnapshot,
) -> list[_Step]:
    """Validate every operation before any of them is applied."""
    if not turn.message_ids:
        if ops.ops:
            raise MemoryOpRejected(f"turn {turn.turn_id} has no recorded messages to cite")
        return []

    steps: list[_Step] = []
    for index, op in enumerate(ops.ops):
        if op.op == "add":
            text = _fact_text(op, index)
            steps.append(
                _Step(
                    op="add",
                    text=text,
                    fact_id=None,
                    source_msg_ids=_provenance(op.source_msg_ids, turn),
                )
            )
            continue

        fact_id = op.fact_id
        if fact_id is None:
            raise MemoryOpRejected(f"operation {index} ({op.op}) has no fact_id")
        fact = store.get_fact(fact_id)
        if fact is None or fact.deleted:
            raise MemoryOpRejected(f"operation {index} ({op.op}) names unknown fact {fact_id}")
        if op.op == "update":
            steps.append(
                _Step(
                    op="update",
                    text=_fact_text(op, index),
                    fact_id=fact_id,
                    # An update keeps the original provenance unless the model supplies new ids.
                    source_msg_ids=(
                        _provenance(op.source_msg_ids, turn)
                        if op.source_msg_ids
                        else fact.source_msg_ids
                    ),
                )
            )
        else:
            steps.append(
                _Step(op="delete", text="", fact_id=fact_id, source_msg_ids=())
            )
    return steps


def _fact_text(op: FactOp, index: int) -> str:
    """Normalise and bound one fact's text."""
    text = " ".join(op.text.split())
    if not text:
        raise MemoryOpRejected(f"operation {index} ({op.op}) has no text")
    return text[:MAX_FACT_CHARS]


def _provenance(ids: Sequence[int], turn: TurnSnapshot) -> tuple[int, ...]:
    """The message ids a fact is attributed to, checked against the turn.

    An empty list means "the whole turn" — the two rows the turn wrote are always a true
    answer. A non-empty list must be a subset of them: citing a message from another turn (or a
    message that never existed) is the hallucination this column exists to catch.
    """
    if not ids:
        return tuple(turn.message_ids)
    allowed = set(turn.message_ids)
    cited = tuple(sorted({int(value) for value in ids}))
    unknown = [value for value in cited if value not in allowed]
    if unknown:
        raise MemoryOpRejected(
            f"source message ids {unknown} were not written by turn {turn.turn_id}"
        )
    return cited


# --------------------------------------------------------------------------- prompts


#: The languages :func:`detect_language` can tell apart, and the name each one is called in a
#: prompt. A language outside this map is reported as ``"und"`` — named as unknown, never guessed.
LANGUAGE_NAMES: Final[dict[str, str]] = {
    "en": "English",
    "es": "Spanish",
    "pt": "Portuguese",
}

#: Words both Iberian languages spell the same: evidence of neither, so they count for both.
_SHARED_BLOB: Final = """\
a o me se de que no para por sobre entre como este esta estes estas era ser está vive vivo
todo toda nada idioma"""

#: Function words and everyday verbs only Spanish spells this way (the lists are evidence, not a
#: full lexicon: enough to tell one Iberian language from the other, and both from English).
_ES_BLOB: Final = """\
el la los las un una unos unas del al es son están estaba este ese esa esos esas esto eso
aquel mi mis tu tus su sus le les lo sí más pero porque aunque mientras siempre nunca cuando
donde dónde hay hace hacer fue llama llamo llamaba gusta gustan quiere quiero puede puedo
tiene tengo trabaja estudia habla hablo otro otra otros otras muy también desde hacia hasta sin
con ahora entonces aquí allí gracias señor señora usuario nombre ciudad año años trabajo proyecto
español"""

#: The same for Portuguese (``chama-se`` is two words to :data:`_WORD_RE`: ``chama`` + ``se``).
_PT_BLOB: Final = """\
o os as um uma uns umas do da dos das em no na nos nas ao aos à às é são estão estes estas esses
essas esse essa isto isso aquilo meu minha meus minhas teu tua seu sua seus suas lhe lhes não sim
mais mas porque embora enquanto sempre nunca quando onde há tem tenho foi chama chamo chamava
gosta gostam quer quero pode posso vai vou trabalha estuda fala falo outro outra outros outras
muito também desde até sem com agora então aqui ali obrigado obrigada senhor senhora utilizador
usuário nome cidade ano anos trabalho projeto português portugal brasileiro"""

#: English function words: the third language the utility slot sees (the UI is English).
_EN_BLOB: Final = """\
the and is are was were be been am in of to on at for from with my your his her their our i you
he she it we they me him them this that these those not but or as by about into than then there
here have has had do does did will would can could should name live lives user city year years
project work language english"""

#: Orthography that only one of the two Iberian languages uses. ``ñ`` vs ``nh``/``ã``/``ç`` is the
#: pair that decides "España" from "Espanha" without any lexicon at all.
_ES_MARKERS: Final = ("ñ", "¿", "¡", "ción", "ciones")
_PT_MARKERS: Final = ("ã", "õ", "ç", "nh", "lh", "ção", "ções", "â", "ê", "ô")

#: Letters only, Unicode-aware: ``2026`` is no word, and ``Luis.`` is one.
_WORD_RE: Final = re.compile(r"[^\W\d_]+", re.UNICODE)

_SHARED_WORDS: Final = frozenset(_WORD_RE.findall(_SHARED_BLOB))
_ES_WORDS: Final = frozenset(_WORD_RE.findall(_ES_BLOB)) | _SHARED_WORDS
_PT_WORDS: Final = frozenset(_WORD_RE.findall(_PT_BLOB)) | _SHARED_WORDS
_EN_WORDS: Final = frozenset(_WORD_RE.findall(_EN_BLOB))

#: Evidence a language needs before it is named; below it, or on a tie, the answer is ``"und"``.
_MIN_EVIDENCE: Final = 2


def detect_language(text: str) -> str:
    """The language of one piece of text: ``"es"``, ``"pt"``, ``"en"`` or ``"und"`` (node 8.4).

    Dependency-free on purpose: no language-detection package, just two kinds of evidence —

    * **orthography** — ``ñ``/``¿``/``¡`` against ``ã``/``õ``/``ç``/``nh``/``lh``, which is what
      separates "España" from "Espanha" and "Sevilla" from "Sevilha";
    * **stopwords** — the function words and everyday verbs that only one of es/pt spells that
      way (``y``/``e``, ``en``/``em``, ``del``/``do``, ``usuario``/``utilizador``).

    A word both languages share counts for both, so it cannot decide anything; a text with too
    little evidence answers ``"und"`` rather than guessing, and the prompt then says "write it in
    the language of the user's line" instead of naming a language it does not know.

    Args:
        text: One turn's user text (or the text of a batch of facts).

    Returns:
        The ISO code, or ``"und"`` when the evidence is not decisive.
    """
    lowered = text.casefold()
    scores = {"es": 0, "pt": 0, "en": 0}
    for word in _WORD_RE.findall(lowered):
        for language, lexicon in (("es", _ES_WORDS), ("pt", _PT_WORDS), ("en", _EN_WORDS)):
            if word in lexicon:
                scores[language] += 1
    for language, markers in (("es", _ES_MARKERS), ("pt", _PT_MARKERS)):
        scores[language] += 2 * sum(lowered.count(marker) for marker in markers)

    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    (best, best_score), (_second, second_score) = ranked[0], ranked[1]
    if best_score < _MIN_EVIDENCE or best_score - second_score < 1:
        return "und"
    return best


def _language_rule(language: str) -> str:
    """The one sentence that names the language a fact must be written in (node 8.4a)."""
    name = LANGUAGE_NAMES.get(language)
    if name is None:
        return (
            "Write every fact in the language of the user's own message (the `user:` line), "
            "never in the assistant's language."
        )
    return (
        f"Write every fact in {name} ({language}), the language of the user's message, "
        "never in the assistant's language."
    )


def _summary_language_rule(language: str) -> str:
    """The same sentence for summaries (node 8.4b), against the session rather than the turn."""
    name = LANGUAGE_NAMES.get(language)
    if name is None:
        return (
            "Write each summary in the language of the users' own lines, never in the "
            "assistant's language."
        )
    return (
        f"Write each summary in {name} ({language}), the session's language, never in the "
        "assistant's language."
    )


_EXTRACTION_RULES: Final = """\
Rules:
- Store only durable facts about the user worth remembering next week: their name, language,
  preferences, projects, people, plans, constraints. Never store small talk, the assistant's own
  words, moods, or anything that is only true inside this conversation.
- One fact per operation, third person, at most 160 characters. Split conjunctions into separate
  facts.
{language_rule}
- "add" a fact that is not in the known list.
- "update" only to correct or refine a known fact: give its id and the replacement text.
- "delete" only when the user asked to forget something or a known fact became false: give its id.
- Never invent a fact id. Use only ids from the known list.
- Every operation carries source_msg_ids: the bracketed message ids of this turn it was learned
  from. Never cite an id that is not in the turn.
- If nothing is worth remembering, return an empty ops list.

Example output for a turn where the user says "me llamo Luis y odio el café":
{"ops": [{"op": "add", "text": "Se llama Luis.", "source_msg_ids": [12, 13]},
         {"op": "add", "text": "Odia el café.", "source_msg_ids": [12, 13]}]}
"""

_SUMMARY_RULES: Final = """\
Rules:
- One line per session, at most 160 characters, third person.
{language_rule}
- Say what the user wanted and what was decided or learned. No greetings, no filler, no mood.
- Use only the episode id you were given; never invent one.
- Return one summary per session you were given, and nothing for a session that has no content.
"""


def extraction_instructions(language: str) -> str:
    """The extraction instructions for one turn, in the language that turn was written in.

    The language is stated, not inferred (node 8.4a): the prompt this applies to carries **two**
    authors — the user's turn and the assistant's reply — so "the language the user writes in" left
    the model free to pick the other one, which is how a Spanish conversation produced Portuguese
    facts (worklog 3.3, scenario 5).
    """
    return (
        "You keep Allice's long-term memory about the user. You read one finished turn and return "
        "the smallest set of operations that keeps the fact list correct.\n\n"
        + _EXTRACTION_RULES.replace("{language_rule}", "- " + _language_rule(language))
    )


def summary_instructions(language: str) -> str:
    """The summary instructions, with the same stated language (node 8.4b)."""
    return (
        "You summarise one finished conversation session for Allice's long-term memory.\n\n"
        + _SUMMARY_RULES.replace("{language_rule}", "- " + _summary_language_rule(language))
    )


class UtilityExtractor:
    """The production extractor: one structured call per turn, always on the ``utility`` slot.

    ``provider`` is the same modality router the chat agent uses, but it is only ever asked for
    ``"utility"`` (R-002). A resolution failure (no key, unknown id) raises to the caller; the
    service cools down instead of retrying on every turn, and never re-asks for another slot.
    """

    def __init__(self, provider: ModelProvider) -> None:
        self._provider = provider

    async def extract(self, turn: TurnSnapshot) -> MemoryOps:
        """Ask the utility model for this turn's operations.

        Raises:
            LanguageMismatch: the batch is confidently in another language than the user's turn.
                Raising (rather than filtering the rows afterwards) hands the re-ask to the
                service's existing one-retry, which restates the same language and keeps the
                turn's facts whole — one extra utility call instead of a silently lost fact.
        """
        language = detect_language(turn.user_text)
        agent: Agent[None, MemoryOps] = Agent(
            self._provider("utility").model,
            output_type=MemoryOps,
            instructions=extraction_instructions(language),
        )
        result = await agent.run(turn_prompt(turn, language))
        _check_language(language, result.output)
        return result.output

    async def summarise(self, episodes: Sequence[EpisodeTranscript]) -> EpisodeDigest:
        """Ask the utility model for one summary line per closed episode."""
        language = _episode_language(episodes)
        agent: Agent[None, EpisodeDigest] = Agent(
            self._provider("utility").model,
            output_type=EpisodeDigest,
            instructions=summary_instructions(language),
        )
        result = await agent.run(_episode_prompt(episodes))
        return result.output


def turn_prompt(turn: TurnSnapshot, language: str | None = None) -> str:
    """The per-turn user prompt: the language, the known facts, then the turn with its row ids.

    The language sentence is explicit (node 8.4a) because this prompt carries **two** authors: the
    user's turn and the assistant's reply. Naming the user's language — the one the facts must be
    written in — is what stops the model from following the other one.

    Bounded on purpose: an extractor prompt that grows with the fact table costs more per turn
    as memory fills up, so the snapshot carries at most :data:`MAX_KNOWN_FACTS` facts.
    """
    resolved = language if language is not None else detect_language(turn.user_text)
    name = LANGUAGE_NAMES.get(resolved)
    if name is None:
        stated = (
            "Language: not identifiable from the user's message; write every fact in the language "
            "of the `user:` line, never in the assistant's language."
        )
    else:
        stated = (
            f"Language: the user wrote this turn in {name} ({resolved}). Write every fact in "
            f"{name}, never in the assistant's language."
        )
    known = "\n".join(f"[{fact.id}] {fact.text}" for fact in turn.known_facts) or "(none)"
    user_ids = ", ".join(str(value) for value in turn.message_ids)
    return (
        f"Turn {turn.turn_id}.\n"
        f"{stated}\n\n"
        "Known facts (id in brackets):\n"
        f"{known}\n\n"
        f"This turn (message ids [{user_ids}]):\n"
        f"user: {turn.user_text}\n"
        f"assistant: {turn.assistant_text}\n\n"
        "Return the operations."
    )


def _check_language(language: str, ops: MemoryOps) -> None:
    """Refuse a batch written confidently in another language than the turn's own (node 8.4c).

    Only operations that carry text are evidence: a ``delete`` has none, and an undetermined
    language on either side is not a mismatch — the check never guesses, and it never touches the
    batch it inspects. One raise per call, on purpose: the re-ask is the service's existing single
    retry (:meth:`~allice_core.memory.service.MemoryService._ask`), not a loop in here.
    """
    written = " ".join(op.text for op in ops.ops if op.op != "delete" and op.text.strip())
    if language == "und" or not written:
        return
    found = detect_language(written)
    if found == "und" or found == language:
        return
    raise LanguageMismatch(
        f"the extraction for a {LANGUAGE_NAMES.get(language, language)} ({language}) turn was "
        f"written in {LANGUAGE_NAMES.get(found, found)} ({found})"
    )


def _episode_prompt(episodes: Sequence[EpisodeTranscript]) -> str:
    """The summary prompt: one bounded transcript per closed episode."""
    blocks: list[str] = []
    for episode in episodes:
        lines = [f"Episode [{episode.id}]:"]
        for message in episode.messages:
            text = " ".join(message.text.split())[:EPISODE_MESSAGE_MAX_CHARS]
            lines.append(f"  {message.role}: {text}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n\nReturn one summary per episode id above."


def _episode_language(episodes: Sequence[EpisodeTranscript]) -> str:
    """The session's language, read from the users' own lines (node 8.4b).

    Only ``role == "user"``: the assistant's reply is the other author, and its language is exactly
    what must not decide the fact's.
    """
    sample = " ".join(
        " ".join(message.text for message in episode.messages if message.role == "user")
        for episode in episodes
    )
    return detect_language(sample)
