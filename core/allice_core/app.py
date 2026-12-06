"""FastAPI application for the Allice Python sidecar.

The IPC contract (canonical for the whole app): REST for commands, SSE for events.

* ``GET  /health``        → ``{ok, version, models: {chat, vision, utility}}``
* ``GET  /events``        → SSE stream of JSON events (see :mod:`allice_core.ipc.events`)
* ``POST /chat``          → ``{turnId}`` immediately; the reply flows on ``/events``
* ``GET  /audio/devices`` → input/output device names for the Voice tab pickers
* ``GET  /voice/status``  → voice pipeline state (models, capture, trigger mode, voices)
* ``GET  /voice/voices``  → the TTS voices the loaded model ships, grouped by language
* ``GET  /voice/latency`` → rolling p50/p95 of every turn's marks, plus the last N turns
* ``POST /voice/preview`` → speak a short sample through one voice (picker "Preview")
* ``POST /voice/listen``  → start a turn now (global hotkey, tray toggle); ``{state}``
* ``POST /voice/cancel``  → drop the turn in flight and return to ``idle``; ``{state}``
* ``GET  /voice/prefetch`` → the model-acquisition job: ``idle|running|done|error`` per family
* ``POST /voice/prefetch`` → start it once (``{"families": [...]}``); no boot download exists
* ``GET  /memory/status`` → memory availability, counts and scheduler state
* ``GET  /memory/search`` → facts and episodes matching ``?q=`` (the Memory tab's search box)
* ``GET  /memory/facts``  → the live facts, newest first
* ``GET  /memory/episodes`` → the recorded sessions, newest first
* ``POST /memory/facts/{id}`` → rewrite one fact's text
* ``POST /memory/facts/{id}/forget`` → soft-delete one fact
* ``POST /memory/reset``  → erase everything, gated by ``{"confirm": "FORGET"}``
* ``POST /memory/rebuild`` → re-embed every fact (the vector-index recovery path)
* ``GET  /control/status`` → whether computer control can run, and what it would run with
* ``POST /control/tasks``  → start a task (``{"text": "…"}``), return its ``taskId``
* ``POST /control/tasks/{id}/cancel`` → stop a running task
* ``GET  /control/pending`` → the confirmations waiting for an answer, oldest first
* ``POST /control/requests/{id}`` → answer one of them (``{"decision": "approve"|"deny"}``)
* ``POST /vision/capture`` → one still as base64 JPEG (``width``/``height``/``capturedAt``)
* ``POST /vision/clip``    → record 5 s of video under the data home; ``{path}``
* ``POST /vision/watch``   → hold one capture open and read it at ~1.5 fps
* ``POST /vision/watch/stop`` → release it
* ``GET  /vision/status``  → whether the camera is in use (the tray icon polls this)
* ``GET  /diagnostics``    → the sidecar's identity, four subsystem states, the GPU, the last
  endpoint check and the bounded error ring (``Diagnostics`` tab)
* ``POST /diagnostics/endpoint`` → one ``GET .../v1/models``; the HTTP status it answered

The memory and control routes are ``POST`` for every mutation on purpose: ``DELETE``/``PATCH`` would
need the CORS method list widened, and the WebView's preflight would refuse them before they left
the app. The camera follows the same rule — one ``GET`` for its state and four ``POST`` actions —
and all three features *degrade as data*: switched off or shutting down is a 200 with
``available: false`` and a ``detail``, because a state the tab has to draw is not an error.

The app is built by a factory and every dependency is injectable, so tests replace the event
bus, the model and the whole voice runtime with in-process fakes and never touch the network,
the microphone or a model file.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Final, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from allice_core import __version__
from allice_core.agent import (
    ChatAgent,
    ChatMessage,
    ModelProvider,
    SkillReply,
    is_vision_request,
    routing_model_provider,
)
from allice_core.config import Settings, SettingsProvider, load_settings
from allice_core.control.audit import AuditLog
from allice_core.control.gate import Confirmation, PendingRequest
from allice_core.control.redact import redact_text
from allice_core.control.service import ControlService
from allice_core.diagnostics import Diagnostics, EndpointInfo, GpuInfo
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    BackendState,
    BackendStatus,
    LatencyStatus,
)
from allice_core.ipc.sse import event_stream
from allice_core.llm.opencode import KEY_ENV_VAR, has_subscription_key
from allice_core.memory import (
    EMBEDDING_MODEL,
    MemoryService,
    MemoryStatus,
    UtilityExtractor,
)
from allice_core.memory.db import Episode, Fact, MemoryUnavailable
from allice_core.memory.extractor import MAX_FACT_CHARS
from allice_core.memory.service import MemoryInvalid
from allice_core.paths import skills_dir
from allice_core.skills.library import (
    DryRunBlocked,
    SkillEntry,
    SkillLibrary,
    SkillLibraryUnavailable,
)
from allice_core.skills.matcher import SkillIndex, SkillMatch
from allice_core.skills.proposer import (
    Proposal,
    ProposalConflict,
    ProposalRejected,
    ProposalReviewer,
    ProposalStoreUnavailable,
    SkillProposer,
    UnknownProposal,
    lint_messages,
    proposal_diff,
)
from allice_core.skills.runner import RunHandle, SkillRunner
from allice_core.skills.sandbox import Sandbox
from allice_core.skills.trust import (
    InvalidTrustTransition,
    TrustLevel,
    TrustStore,
    UnknownSkill,
)
from allice_core.vision.webcam import (
    DEFAULT_OPENCV_WARMUP,
    Clip,
    Frame,
    OpenCvWarmup,
    WatchState,
    WebcamService,
)
from allice_core.voice.capture import AudioDevice, DeviceList
from allice_core.voice.latency import (
    LATENCY_METRICS,
    LATENCY_TURNS_DEFAULT,
    LATENCY_TURNS_MAX,
    LatencyStats,
    MetricStats,
    TurnLatency,
)
from allice_core.voice.prefetch_job import (
    DEFAULT_FAMILIES,
    PrefetchJob,
    PrefetchStatus,
)
from allice_core.voice.runtime import (
    VoiceCatalog,
    VoiceRuntime,
    VoiceStatus,
    VoiceUnavailable,
)

__all__ = [
    "ALLOWED_ORIGINS",
    "MEMORY_RESET_CONFIRMATION",
    "AudioDeviceModel",
    "AudioDevicesResponse",
    "ChatAccepted",
    "ChatRequest",
    "ControlCancelResponse",
    "ControlDecisionRequest",
    "ControlDecisionResponse",
    "ControlGroundingStatus",
    "ControlPendingModel",
    "ControlPendingResponse",
    "ControlPlannerStatus",
    "ControlStatusResponse",
    "ControlTaskAccepted",
    "ControlTaskRequest",
    "DiagnosticsEndpoint",
    "DiagnosticsEndpointResponse",
    "DiagnosticsError",
    "DiagnosticsGpu",
    "DiagnosticsResponse",
    "DiagnosticsSidecar",
    "DiagnosticsSubsystem",
    "HealthResponse",
    "LatencyMetricModel",
    "LatencyTurnModel",
    "MemoryEpisodeListResponse",
    "MemoryEpisodeModel",
    "MemoryFactEditRequest",
    "MemoryFactListResponse",
    "MemoryFactModel",
    "MemoryFactResponse",
    "MemoryForgetResponse",
    "MemoryRebuildResponse",
    "MemoryResetRequest",
    "MemoryResetResponse",
    "MemorySearchResponse",
    "MemoryStatusResponse",
    "SkillActionResponse",
    "SkillModel",
    "SkillRevealResponse",
    "SkillTrustRequest",
    "SkillsResponse",
    "VisionCaptureResponse",
    "VisionClipResponse",
    "VisionStatusResponse",
    "VoiceCancelResponse",
    "VoiceCatalogResponse",
    "VoiceGroupModel",
    "VoiceLatencyResponse",
    "VoiceListenResponse",
    "VoicePreviewRequest",
    "VoicePreviewResponse",
    "VoiceStatusResponse",
    "create_app",
]

logger = logging.getLogger(__name__)

#: SSE keep-alive cadence; long enough to be free, short enough to notice a dead socket.
KEEP_ALIVE_SECONDS: Final = 15.0

#: What ``POST /memory/reset`` requires in its body. A typed word, because the action is
#: irreversible and a mis-click on a destructive button must not be enough.
MEMORY_RESET_CONFIRMATION: Final = "FORGET"

#: How long one chat turn waits for description matching before the model answers instead.
#:
#: Matching is a folder scan plus one embed; warm, that is milliseconds, and the expensive rebuild
#: only runs when the library changed. The bound exists for the case that is not warm — a large
#: library's first embed after a change, or a busy disk — because a turn that waits is worse than a
#: turn answered by the model. The abandoned thread finishes on its own, so the rebuild still warms
#: the index for the next turn; nothing is lost but this turn's match.
SKILL_ROUTE_TIMEOUT_SECONDS: Final = 1.0

#: The chat bubble's refusal for a quarantined match.
#:
#: It says what the task panel would say (``skills.runner`` owns the run-level sentence) because
#: the person reads the bubble first, and it names the way back — a refusal with no route out is a
#: dead end. The exact wording is pinned against the runner's by ``tests/skills/test_matcher.py``.
SKILL_QUARANTINED_DETAIL: Final = (
    "{name} is quarantined, so it refuses to run. Nothing runs until you re-arm it in "
    "Settings > Skills, and a re-armed skill starts again as a draft."
)

#: Origins the sidecar answers, explicitly and without a wildcard.
#:
#: The WebView is a *cross-origin* client of a loopback server, so every request needs CORS:
#: ``http://localhost:1420`` is the Vite dev server, ``http://tauri.localhost`` (or ``https://``
#: when ``useHttpsScheme`` is enabled) is a packaged Windows build, and ``tauri://localhost``
#: is the macOS/Linux custom protocol. The sidecar is the process that holds the subscription
#: key, so only the app's own documents may call it — a wildcard is never acceptable here.
ALLOWED_ORIGINS: Final[tuple[str, ...]] = (
    "http://localhost:1420",
    "http://127.0.0.1:1420",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)


class HealthModels(BaseModel):
    """The model id currently selected for each modality slot."""

    chat: str
    vision: str
    utility: str


class HealthResponse(BaseModel):
    """Superset of the milestone-1 ``{"ok": true}`` probe."""

    ok: bool
    version: str
    models: HealthModels


class DiagnosticsSidecar(BaseModel):
    """``sidecar``: which process answered, and on which port.

    ``port`` is ``None`` when the object was built without one — the app factory cannot know the
    port it will be served on, so ``main()`` is what fills it in. ``None`` is reported rather than
    guessed: a diagnostics payload with a wrong port is worse than one with no port.
    """

    version: str
    pid: int
    port: int | None


class DiagnosticsSubsystem(BaseModel):
    """One collaborator's state, in the same three-field shape for all four.

    ``state`` is ``ready``, ``off`` (switched off, and that is all), ``starting`` (loading),
    ``unavailable`` (wanted but not working) or ``unknown``. ``facts`` is the handful of values a
    person reads when something is wrong — a model id, a device, a backend — flattened to strings
    because the tab renders them as a table and nothing consumes them programmatically.
    """

    state: str
    detail: str | None = None
    facts: dict[str, str] = Field(default_factory=dict)


class DiagnosticsGpu(BaseModel):
    """``gpu``: ``nvidia-smi``'s answer, or why it could not be asked. Never an error."""

    available: bool
    name: str | None
    totalMb: int | None
    usedMb: int | None
    detail: str | None


class DiagnosticsEndpoint(BaseModel):
    """``endpoint``: the last model-endpoint check (``unknown`` until one was made)."""

    state: str
    detail: str | None
    status: int | None
    url: str
    checkedAt: str | None
    models: int | None


class DiagnosticsError(BaseModel):
    """One captured log record: redacted, bounded, and stamped in UTC."""

    at: str
    level: str
    logger: str
    message: str


class DiagnosticsResponse(BaseModel):
    """``GET /diagnostics``: everything a person or a support thread needs, in one document.

    The shape is the contract the Diagnostics tab renders and "Copy diagnostics" exports, so a
    field is added rather than repurposed. ``errors`` holds at most
    :data:`allice_core.diagnostics.MAX_ERROR_RECORDS` records, oldest first.
    """

    sidecar: DiagnosticsSidecar
    voice: DiagnosticsSubsystem
    memory: DiagnosticsSubsystem
    control: DiagnosticsSubsystem
    vision: DiagnosticsSubsystem
    models: HealthModels
    gpu: DiagnosticsGpu
    endpoint: DiagnosticsEndpoint
    errors: list[DiagnosticsError]


class DiagnosticsEndpointResponse(DiagnosticsEndpoint):
    """``POST /diagnostics/endpoint``: the check that was just made.

    Deliberately the same shape as ``GET /diagnostics``'s ``endpoint`` block, so the tab has one
    renderer for both: the POST's answer and the value the next GET will report are the same thing.
    """


class ChatRequest(BaseModel):
    """``POST /chat`` body: the new user message plus the prior turns."""

    message: str = Field(min_length=1, max_length=32_000)
    history: list[ChatMessage] = Field(default_factory=list)


class ChatAccepted(BaseModel):
    """``POST /chat`` response: the id the events of this turn will carry."""

    turnId: str


class AudioDeviceModel(BaseModel):
    """One enumerable audio device, as the Settings pickers consume it."""

    id: str
    name: str
    hostApi: str
    maxInputChannels: int
    maxOutputChannels: int
    defaultSampleRate: float
    isDefault: bool


class AudioDevicesResponse(BaseModel):
    """``GET /audio/devices``: the picker options, or why there are none."""

    inputs: list[AudioDeviceModel]
    outputs: list[AudioDeviceModel]
    defaultInput: str | None
    defaultOutput: str | None
    available: bool
    detail: str | None


class VoiceStatusResponse(BaseModel):
    """``GET /voice/status``: what the voice pipeline is doing right now."""

    enabled: bool
    mode: Literal["disabled", "loading", "ready", "error"]
    state: Literal["idle", "listening", "thinking", "speaking"]
    detail: str | None
    pushToTalk: bool
    hotkey: str
    triggerMode: Literal["push-to-talk", "open-mic"]
    vadReady: bool
    sttReady: bool
    sttModel: str
    sttDevice: str | None
    sttComputeType: str | None
    captureRunning: bool
    captureDevice: str | None
    capturedFrames: int
    droppedFrames: int
    assetsComplete: bool
    ttsReady: bool
    ttsModel: str
    ttsVoices: int
    ttsVoice: str
    ttsDetail: str | None
    ttsPlaying: bool


class VoiceGroupModel(BaseModel):
    """One language's voices, as the picker's ``<optgroup>``."""

    language: str
    label: str
    voices: list[str]


class VoiceCatalogResponse(BaseModel):
    """``GET /voice/voices``: the loaded model's voices, grouped by language.

    ``default``/``english``/``spanish`` are the ids the *current settings* resolve to, so the tab
    can select the effective voice even when an override is blank.
    """

    available: bool
    groups: list[VoiceGroupModel]
    default: str
    english: str
    spanish: str
    detail: str | None


class VoicePreviewRequest(BaseModel):
    """``POST /voice/preview`` body: which voice to speak the sample with (default: the setting)."""

    voice: str | None = Field(default=None, max_length=64)


class VoicePreviewResponse(BaseModel):
    """The voice the sample is being spoken with, and any fallback the resolver applied."""

    voice: str
    language: str
    note: str | None


class VoiceListenResponse(BaseModel):
    """``POST /voice/listen``: the state the loop entered (manual trigger)."""

    state: Literal["idle", "listening", "thinking", "speaking"]


class VoiceCancelResponse(BaseModel):
    """``POST /voice/cancel``: the state the loop entered (back to ``idle``)."""

    state: Literal["idle", "listening", "thinking", "speaking"]


class VoicePrefetchRequest(BaseModel):
    """``POST /voice/prefetch`` body: which model families to fetch.

    Optional, and the default is the speech pair — the 2 456 MB payload is never implied, so no
    multi-gigabyte transfer starts by accident and the wizard's "Prepare speech" step keeps
    meaning speech only. ``{"families": ["cuda"]}`` is the Voice tab's GPU control.

    ``force`` is the repair switch an installed app has (it ships no uv, so the CLI's ``--force``
    is not an option there): it re-downloads the speech families even when they read as
    installed, which is the only way a broken or stale copy is replaced.
    """

    families: list[Literal["whisper", "kokoro", "cuda"]] | None = Field(default=None, max_length=3)

    #: Re-download the requested speech families even when they read as installed.
    force: bool = False


class VoicePrefetchResponse(BaseModel):
    """``GET``/``POST /voice/prefetch``: the one job's state, per family, with a bounded detail.

    ``families`` always has all three keys, so the tab can draw every row without guessing; a
    family the job has not touched reports what is on disk (``done`` = installed), and ``queued``
    is a family the job will download after the one in front of it. ``jobId`` is the
    same value for every POST while the job runs, which is what "a second POST returns the same
    job" means. ``restartRequired`` is set when the CUDA payload landed: its DLLs are registered at
    model load, so only a relaunch can use them.
    """

    state: Literal["idle", "queued", "running", "done", "error"]
    families: dict[str, Literal["idle", "queued", "running", "done", "error"]]
    detail: str | None
    restartRequired: bool
    jobId: str | None
    startedAt: float | None
    finishedAt: float | None


class LatencyMetricModel(BaseModel):
    """One metric's rolling summary (nearest-rank percentiles, milliseconds)."""

    p50: float | None
    p95: float | None
    min: float | None
    max: float | None
    count: int


class LatencyTurnModel(BaseModel):
    """One measured turn, exactly as the ``backend.latency`` event carried it."""

    turnId: str
    status: LatencyStatus
    recordedAt: str
    eou_ms: float | None
    stt_ms: float | None
    llm_first_ms: float | None
    tts_first_ms: float | None
    total_ms: float | None
    tts_synth_ms: float | None
    playback_start_ms: float | None
    detail: str | None


class VoiceLatencyResponse(BaseModel):
    """``GET /voice/latency``: the rolling window over the last ``window`` turns.

    ``count`` is the number of ``ok`` turns the percentiles are computed over; ``recorded`` is
    everything in the window (failed, cancelled and barged-in turns included, each with its
    ``status`` so an interrupted turn is visible rather than missing). ``turns`` is newest first.
    """

    count: int
    recorded: int
    window: int
    updatedAt: str | None
    status: dict[str, int]
    metrics: dict[str, LatencyMetricModel]
    turns: list[LatencyTurnModel]
    detail: str | None


#: ``?limit=`` on ``/voice/latency``: how many per-turn records to include (1..window).
LatencyLimit = Annotated[int, Query(ge=1, le=LATENCY_TURNS_MAX)]


#: ``?limit=`` on the memory listing routes: one page of facts or episodes.
MemoryLimit = Annotated[int, Query(ge=1, le=200)]


class MemoryFactModel(BaseModel):
    """One remembered fact, as the Memory tab draws it."""

    id: int
    text: str
    createdAt: float
    updatedAt: float
    lastUsedAt: float | None
    scope: str
    confidence: float
    sourceMsgIds: list[int]


class MemoryEpisodeModel(BaseModel):
    """One recorded session (an episode)."""

    id: int
    startedAt: float
    endedAt: float | None
    summary: str | None
    messages: int


class MemoryStatusResponse(BaseModel):
    """``GET /memory/status``: availability, counts and the extraction scheduler's state.

    ``available`` is data, never an error: memory is a feature that can be off or cold while the
    rest of the app works, so the tab has to be able to draw that state.
    """

    available: bool
    enabled: bool
    detail: str | None
    facts: int
    episodes: int
    messages: int
    embedded: bool
    model: str
    extractor: bool
    pendingExtractions: int
    droppedExtractions: int
    failedExtractions: int


class MemorySearchResponse(BaseModel):
    """``GET /memory/search``: facts and episodes whose text matches the query."""

    available: bool
    detail: str | None
    query: str
    facts: list[MemoryFactModel]
    episodes: list[MemoryEpisodeModel]


class MemoryFactListResponse(BaseModel):
    """``GET /memory/facts``: a page of live facts, newest first."""

    available: bool
    detail: str | None
    total: int
    facts: list[MemoryFactModel]


class MemoryEpisodeListResponse(BaseModel):
    """``GET /memory/episodes``: a page of sessions, newest first."""

    available: bool
    detail: str | None
    total: int
    episodes: list[MemoryEpisodeModel]


class MemoryFactEditRequest(BaseModel):
    """``POST /memory/facts/{id}`` body: the replacement text."""

    text: str = Field(min_length=1, max_length=MAX_FACT_CHARS * 4)


class MemoryFactResponse(BaseModel):
    """``POST /memory/facts/{id}``: the fact as stored after the edit."""

    available: bool
    detail: str | None
    fact: MemoryFactModel | None


class MemoryForgetResponse(BaseModel):
    """``POST /memory/facts/{id}/forget``: whether a live fact was removed."""

    available: bool
    detail: str | None
    id: int
    forgotten: bool


class MemoryResetRequest(BaseModel):
    """``POST /memory/reset`` body: the typed confirmation that makes it deliberate."""

    confirm: str = Field(default="", max_length=32)


class MemoryResetResponse(BaseModel):
    """``POST /memory/reset``: how much was erased."""

    available: bool
    detail: str | None
    deleted: int
    facts: int


class MemoryRebuildResponse(BaseModel):
    """``POST /memory/rebuild``: how many facts were re-embedded."""

    available: bool
    detail: str | None
    facts: int


class SkillModel(BaseModel):
    """One skill as ``GET /skills`` reports it: the folder's declaration plus the level in force.

    ``trust`` is the database row (what a run would actually honour), never the front matter's
    declaration; ``lastRunAt``/``successCount``/``failCount`` stay at their zero values until a run
    is recorded (node 2.2 owns the writer). ``entry`` is ``null`` for an instructions-only skill.

    ``dryRunBlocked``/``blockedReason`` are the dry-run rule's verdict on the proposal that created
    the skill (GR-035, node 8.2). A reason is data, not an error: the tab draws it beside the trust
    badge, and a ``trusted`` skill carrying one has just been quarantined by the scan.
    """

    name: str
    description: str
    trust: TrustLevel
    capabilities: list[str]
    lastRunAt: float | None
    successCount: int
    failCount: int
    entry: str | None
    path: str
    dryRunBlocked: bool = False
    blockedReason: str | None = None


class SkillsResponse(BaseModel):
    """``GET /skills``: the library, rescanned on this request.

    ``available`` is data, never an error — a skills folder that does not exist yet is an empty
    list, and an unreadable trust table is ``available: false`` with the reason. ``runner`` says
    whether a skill can be *started* from this process: true when a runner was built (the tab then
    draws Run Now), false when there is none to build one from — no memory database, so nowhere to
    keep the trust the run-level decision reads.
    """

    available: bool
    detail: str | None
    skills: list[SkillModel]
    runner: bool


class SkillTrustRequest(BaseModel):
    """``POST /skills/{name}/trust`` body: the level the person asked for.

    A value outside the four levels is refused by the model (422) before the ladder sees it; a value
    the ladder has no edge for is a 409 from the route, with the refused pair in the body.
    """

    trust: TrustLevel


class SkillActionResponse(BaseModel):
    """``POST /skills/{name}/trust`` and ``POST /skills/{name}/rearm``: the skill as it now is.

    ``available: false`` means the library could not answer (no trust table, no memory process);
    the refused-transition and unknown-skill cases are status codes instead, because they are
    answers the person can act on.
    """

    available: bool
    detail: str | None
    skill: SkillModel | None


class SkillRevealResponse(BaseModel):
    """``POST /skills/reveal``: the folder that was opened, or why it could not be."""

    available: bool
    detail: str | None
    path: str | None


class SkillRunResponse(BaseModel):
    """``POST /skills/{name}/run``: whether a run started, and which one.

    ``available`` is about **this request**, not the feature: a skill already running, or a sidecar
    that is shutting down, answers ``false`` with a sentence a person can act on and no ``taskId``.
    ``runner`` repeats ``GET /skills``'s answer so a caller that only has this reply can tell "the
    runner is not built here" from "this run was refused". Progress and the outcome do not travel
    here: they are the ``task.*`` events, which the chat task panel already renders under the
    returned ``taskId``.
    """

    available: bool
    detail: str | None
    taskId: str | None
    runner: bool


class GitCommitModel(BaseModel):
    """The commit one accept made, or the reason there is none.

    ``ok: false`` is not an error page: the skill **was** written and promoted, only its history is
    missing, and ``detail`` is git's own bounded sentence so the card can say that honestly.
    """

    ok: bool
    detail: str


class ProposalDryRunModel(BaseModel):
    """The dry run's verdict as the card reads it: the sandbox's own status and one sentence."""

    status: Literal["ok", "failed", "timeout", "violation", "skipped"]
    detail: str


class SkillProposalModel(BaseModel):
    """One pending (or decided) proposal: the event's fields plus the two the listing adds.

    ``dryRun`` and ``status`` are what a card drawn *after a restart* needs and what the
    ``skill.proposal`` event deliberately does not carry — see
    :class:`allice_core.ipc.events.SkillProposal`. ``diff`` is bounded by
    ``proposer.MAX_DIFF_CHARS`` and says so when it was cut; ``lint`` is a list of readable lines,
    the same strings the event carries, so the stream and the listing cannot disagree.
    """

    proposalId: str
    name: str
    description: str
    capabilities: list[str]
    diff: str
    lint: list[str]
    dryRun: ProposalDryRunModel
    status: Literal["pending", "accepted", "dismissed"]


class SkillProposalsResponse(BaseModel):
    """``GET /skills/proposals``: the review queue, newest first, or why there is none.

    ``available: false`` is the degrade shape the other ``/skills`` routes use: a sidecar with no
    library (no memory database) has nowhere to accept into, so the card list is a truthful empty
    answer with a ``detail`` rather than an error.
    """

    available: bool
    detail: str | None
    proposals: list[SkillProposalModel]


class ProposalDecisionRequest(BaseModel):
    """``POST /skills/proposals/{id}`` body: the one decision the card offers.

    A value outside the two words is refused by the model (422) before the review path sees it, so
    "reject"/"approve" cannot half-apply.
    """

    decision: Literal["accept", "dismiss"]


class ProposalDecisionResponse(BaseModel):
    """The decision's outcome: the proposal as it now stands, the skill, and the commit.

    ``skill`` is ``null`` for a dismissal (nothing was written) and ``git`` is ``null`` for it and
    for an accept whose repository already matched. ``available: false`` with a ``detail`` is the
    "the decision could not be recorded" case — sometimes the skill exists and only the marker
    failed, which is exactly what the sentence says.
    """

    available: bool
    detail: str | None
    proposal: SkillProposalModel | None
    skill: SkillModel | None
    git: GitCommitModel | None


class ControlGroundingStatus(BaseModel):
    """The vision fallback: the switch, whether it can run, why not, and what it has cost.

    ``calls`` is the number of vision requests this process has made — the number node 4.2 (e) reads
    back from ``/control/status`` to prove the grounding budget is real rather than aspirational.
    """

    enabled: bool
    available: bool
    detail: str | None
    calls: int


class ControlPlannerStatus(BaseModel):
    """Which slot and which model run a task (``chat`` — R-012)."""

    slot: Literal["chat"]
    model: str


class ControlStatusResponse(BaseModel):
    """``GET /control/status``: whether control can run, and what it would run with.

    Every field is read from the settings document on the request that asks, so a switch change is
    visible without a restart (3.6 f). ``available`` is data, never an error — switched off,
    shutting down or simply idle are states the confirm page and the task panel draw. ``enabled`` is
    the raw master switch, so a surface can tell "the user switched this off" from "the process is
    going away". ``uia`` says whether this process can drive the accessibility tree at all,
    ``grounding`` reports the vision fallback (switched on but not built in this branch), and
    ``planner`` names the slot and the model tasks actually use — the ``chat`` slot, because there
    is no ``control`` settings section (R-012).
    """

    available: bool
    enabled: bool
    detail: str | None
    pending: int
    uia: bool
    grounding: ControlGroundingStatus
    planner: ControlPlannerStatus
    stepsInFlight: int


class ControlPendingModel(BaseModel):
    """One unanswered confirmation, in the same shape ``permission.request`` announces."""

    requestId: str
    taskId: str
    tool: str
    summary: str
    capabilities: list[str]
    expiresAt: float


class ControlPendingResponse(BaseModel):
    """``GET /control/pending``: the queue, oldest first (a list of rows, never a 4xx)."""

    available: bool
    detail: str | None
    requests: list[ControlPendingModel]


class ControlDecisionRequest(BaseModel):
    """``POST /control/requests/{id}`` body: the person's answer, in the user's own verbs."""

    decision: Literal["approve", "deny"]


class ControlDecisionResponse(BaseModel):
    """``POST /control/requests/{id}``: the decision now recorded for that request.

    ``decision`` is the recorded *state* (``approved``/``denied``) — the same word the audit row and
    ``permission.resolved`` carry — not an echo of the ``approve``/``deny`` verb that was posted.
    One decision has one name everywhere; the translation happens in the route.
    """

    requestId: str
    decision: Confirmation
    resolved: bool


class ControlTaskRequest(BaseModel):
    """``POST /control/tasks`` body: the task, in the user's own words.

    Bounded at 2000 characters because the text becomes the planner's prompt: a pasted document is
    not a task, and an unbounded body would spend the task's context before the first step.
    """

    text: str = Field(min_length=1, max_length=2000)


class ControlTaskAccepted(BaseModel):
    """``POST /control/tasks``: the new task's id, or why it did not start.

    A refused start is a 200 with ``available: false`` and the reason, exactly like ``/memory/*``:
    control switched off, shutting down, or no planner model wired are states the caller draws
    rather than errors.
    """

    taskId: str | None
    available: bool
    detail: str | None


class ControlCancelResponse(BaseModel):
    """``POST /control/tasks/{id}/cancel``: whether a running task was stopped."""

    cancelled: bool


class VisionCaptureResponse(BaseModel):
    """``POST /vision/capture``: one still as base64 JPEG, or why there is none.

    ``image`` is base64-encoded JPEG (quality 85) with no data-URL prefix and no MIME type wrapper;
    ``capturedAt`` is UTC ISO-8601. Every refusal — the switch off, no device, a frame that never
    arrived — is a 200 with ``available: false`` and a truthful ``detail``, because a switched-off
    camera is a state the caller draws, not an error it should retry.
    """

    available: bool
    detail: str | None
    image: str | None
    width: int
    height: int
    capturedAt: str | None


class VisionClipResponse(BaseModel):
    """``POST /vision/clip``: where the recording landed, and how much of it is real.

    ``durationSeconds`` is the length that was asked for (5 s); ``frames`` is what the camera
    actually delivered, so a device that dropped out mid-clip is visible instead of rounded away.
    ``path`` is absolute, under ``<data home>/clips``.
    """

    available: bool
    detail: str | None
    path: str | None
    durationSeconds: float
    frames: int
    width: int
    height: int
    capturedAt: str | None


class VisionStatusResponse(BaseModel):
    """``GET /vision/status`` and the two watch routes: whether the device is in use right now.

    ``cameraActive`` is true for **any** holder — a still, a clip or a watch — because the tray
    indicator reports the device rather than the watch. ``frames`` is the running watch's count and
    survives its stop. The route never opens the camera: the shell polls it once a second.
    """

    available: bool
    detail: str | None
    cameraActive: bool
    frames: int


def _fact_model(fact: Fact) -> MemoryFactModel:
    return MemoryFactModel(
        id=fact.id,
        text=fact.text,
        createdAt=fact.created_at,
        updatedAt=fact.updated_at,
        lastUsedAt=fact.last_used_at,
        scope=fact.scope,
        confidence=fact.confidence,
        sourceMsgIds=list(fact.source_msg_ids),
    )


def _episode_model(episode: Episode) -> MemoryEpisodeModel:
    return MemoryEpisodeModel(
        id=episode.id,
        startedAt=episode.started_at,
        endedAt=episode.ended_at,
        summary=episode.summary,
        messages=episode.message_count,
    )


def _memory_status_response(status: MemoryStatus) -> MemoryStatusResponse:
    return MemoryStatusResponse(
        available=status.available,
        enabled=status.enabled,
        detail=status.detail,
        facts=status.facts,
        episodes=status.episodes,
        messages=status.messages,
        embedded=status.embedded,
        model=status.model,
        extractor=status.extractor,
        pendingExtractions=status.pending,
        droppedExtractions=status.dropped,
        failedExtractions=status.failed,
    )


def _memory_off_status(detail: str) -> MemoryStatusResponse:
    """The status of a process with no memory collaborator at all."""
    return MemoryStatusResponse(
        available=False,
        enabled=False,
        detail=detail,
        facts=0,
        episodes=0,
        messages=0,
        embedded=False,
        model=EMBEDDING_MODEL,
        extractor=False,
        pendingExtractions=0,
        droppedExtractions=0,
        failedExtractions=0,
    )


def _skill_model(entry: SkillEntry) -> SkillModel:
    """Project one library entry onto the wire shape the Skills tab draws."""
    return SkillModel(
        name=entry.name,
        description=entry.description,
        trust=entry.trust,
        capabilities=list(entry.capabilities),
        lastRunAt=entry.last_run_at,
        successCount=entry.success_count,
        failCount=entry.fail_count,
        entry=entry.entry,
        path=entry.path,
        dryRunBlocked=entry.dry_run_blocked,
        blockedReason=entry.blocked_reason,
    )


def _proposal_model(proposal: Proposal) -> SkillProposalModel:
    """Project one proposal from disk onto the wire shape the card draws (and the event repeats).

    The diff is computed per response rather than stored: it is derived from the files the reviewer
    is looking at, so a proposal edited by hand shows the edit instead of a stale string. It is
    bounded (``MAX_DIFF_CHARS``) and the bound is stated in the diff itself.
    """
    return SkillProposalModel(
        proposalId=proposal.id,
        name=proposal.name,
        description=proposal.description,
        capabilities=list(proposal.capabilities),
        diff=proposal_diff(proposal),
        lint=list(lint_messages(proposal)),
        dryRun=ProposalDryRunModel(status=proposal.dry_run.status, detail=proposal.dry_run.detail),
        status=proposal.status,
    )


def _control_pending_model(pending: PendingRequest) -> ControlPendingModel:
    """One gate request, projected onto the wire shape ``permission.request`` uses."""
    return ControlPendingModel(
        requestId=pending.requestId,
        taskId=pending.taskId,
        tool=pending.tool,
        summary=pending.summary,
        capabilities=list(pending.capabilities),
        expiresAt=pending.expiresAt,
    )


def _vision_status_model(state: WatchState) -> VisionStatusResponse:
    """A watch/status answer, projected onto the wire shape the tray poll reads."""
    return VisionStatusResponse(
        available=state.available,
        detail=state.detail,
        cameraActive=state.active,
        frames=state.frames,
    )


def _device_model(device: AudioDevice) -> AudioDeviceModel:
    return AudioDeviceModel(
        id=device.id,
        name=device.name,
        hostApi=device.host_api,
        maxInputChannels=device.max_input_channels,
        maxOutputChannels=device.max_output_channels,
        defaultSampleRate=device.default_sample_rate,
        isDefault=device.is_default,
    )


def _devices_response(devices: DeviceList) -> AudioDevicesResponse:
    return AudioDevicesResponse(
        inputs=[_device_model(device) for device in devices.inputs],
        outputs=[_device_model(device) for device in devices.outputs],
        defaultInput=devices.default_input,
        defaultOutput=devices.default_output,
        available=devices.available,
        detail=devices.detail,
    )


def _voice_status_response(status: VoiceStatus) -> VoiceStatusResponse:
    return VoiceStatusResponse(
        enabled=status.enabled,
        mode=status.mode,
        state=status.state,
        detail=status.detail,
        pushToTalk=status.push_to_talk,
        hotkey=status.hotkey,
        triggerMode=status.trigger_mode,
        vadReady=status.vad_ready,
        sttReady=status.stt_ready,
        sttModel=status.stt_model,
        sttDevice=status.stt_device,
        sttComputeType=status.stt_compute_type,
        captureRunning=status.capture_running,
        captureDevice=status.capture_device,
        capturedFrames=status.captured_frames,
        droppedFrames=status.dropped_frames,
        assetsComplete=status.assets_complete,
        ttsReady=status.tts_ready,
        ttsModel=status.tts_model,
        ttsVoices=status.tts_voices,
        ttsVoice=status.tts_voice,
        ttsDetail=status.tts_detail,
        ttsPlaying=status.tts_playing,
    )


def _voice_catalog_response(catalog: VoiceCatalog) -> VoiceCatalogResponse:
    return VoiceCatalogResponse(
        available=catalog.available,
        groups=[
            VoiceGroupModel(language=group.language, label=group.label, voices=list(group.voices))
            for group in catalog.groups
        ],
        default=catalog.default,
        english=catalog.english,
        spanish=catalog.spanish,
        detail=catalog.detail,
    )


def _prefetch_response(status: PrefetchStatus) -> VoicePrefetchResponse:
    """The job snapshot as the two ``/voice/prefetch`` routes answer it."""
    return VoicePrefetchResponse(
        state=status.state,
        families={name: family.state for name, family in status.families.items()},
        detail=status.detail,
        restartRequired=status.restart_required,
        jobId=status.job_id,
        startedAt=status.started_at,
        finishedAt=status.finished_at,
    )


def _metric_model(stats: MetricStats) -> LatencyMetricModel:
    return LatencyMetricModel(
        p50=stats.p50,
        p95=stats.p95,
        min=stats.minimum,
        max=stats.maximum,
        count=stats.count,
    )


def _turn_model(turn: TurnLatency) -> LatencyTurnModel:
    return LatencyTurnModel(
        turnId=turn.turn_id,
        status=turn.status,
        recordedAt=turn.recorded_at,
        eou_ms=turn.eou_ms,
        stt_ms=turn.stt_ms,
        llm_first_ms=turn.llm_first_ms,
        tts_first_ms=turn.tts_first_ms,
        total_ms=turn.total_ms,
        tts_synth_ms=turn.tts_synth_ms,
        playback_start_ms=turn.playback_start_ms,
        detail=turn.detail,
    )


def _latency_response(stats: LatencyStats) -> VoiceLatencyResponse:
    return VoiceLatencyResponse(
        count=stats.count,
        recorded=stats.recorded,
        window=stats.window,
        updatedAt=stats.updated_at,
        status=dict(stats.statuses),
        metrics={
            name: _metric_model(stats.metrics.get(name, MetricStats())) for name in LATENCY_METRICS
        },
        turns=[_turn_model(turn) for turn in stats.turns],
        detail=stats.detail,
    )


async def _warm_memory(service: MemoryService) -> None:
    """Load the embedding model in a worker thread (the lifespan's background warm-up)."""
    await asyncio.to_thread(service.warmup)


def _status_snapshot() -> tuple[BackendState, str]:
    """The ``backend.status`` a fresh subscriber receives immediately."""
    if has_subscription_key():
        return "ready", f"allice-core {__version__}"
    return (
        "error",
        f"{KEY_ENV_VAR} is not set: chat is unavailable until the subscription key is configured.",
    )


def _diagnostics_text(value: str | None) -> str | None:
    """Every free-text detail in the diagnostics payload goes through the one redactor.

    The ring already redacts on capture, but the subsystem details come from live services — a
    memory or database error message can carry an absolute path or a ``token=…`` fragment — so the
    same rule is applied once more at the edge. Redacting twice is harmless: the replacement text
    contains no credential shape.
    """
    return None if value is None else redact_text(value)


def _diagnostics_voice(runtime: VoiceRuntime | None) -> DiagnosticsSubsystem:
    """What the pipeline is doing: its mode, the trigger and the model actually loaded."""
    if runtime is None:
        return DiagnosticsSubsystem(
            state="off",
            detail="voice is disabled in this process",
            facts={"mode": "disabled"},
        )
    status = runtime.status()
    state = {"ready": "ready", "loading": "starting", "disabled": "off"}.get(
        status.mode, "unavailable"
    )
    facts = {
        "mode": status.mode,
        "triggerMode": status.trigger_mode,
        "state": status.state,
        "hotkey": status.hotkey,
        "sttModel": status.stt_model,
        "sttDevice": status.stt_device or "unknown",
        "ttsModel": status.tts_model,
        "ttsVoice": status.tts_voice,
        "capture": "running" if status.capture_running else "stopped",
    }
    detail = status.detail or status.tts_detail
    if detail is None and status.mode == "disabled":
        # The runtime exists but the switch is off: that is a state, not a missing detail, and a
        # bare "Off" would not tell a person which switch to look at.
        detail = "voice is switched off in Settings"
    return DiagnosticsSubsystem(state=state, detail=_diagnostics_text(detail), facts=facts)


def _diagnostics_memory(service: MemoryService | None) -> DiagnosticsSubsystem:
    """Whether memory is on, open, and how much it holds — from the service, not the document."""
    if service is None:
        return DiagnosticsSubsystem(
            state="off",
            detail="memory is disabled in this process (memory.enabled is off)",
            facts={"enabled": "false"},
        )
    status = service.status()
    if not status.enabled:
        state = "off"
    elif status.available:
        state = "ready"
    else:
        state = "unavailable"
    facts = {
        "enabled": "true" if status.enabled else "false",
        "facts": str(status.facts),
        "episodes": str(status.episodes),
        "messages": str(status.messages),
        "embedded": "true" if status.embedded else "false",
        "model": status.model,
        "extractor": "true" if status.extractor else "false",
    }
    return DiagnosticsSubsystem(
        state=state, detail=_diagnostics_text(status.detail), facts=facts
    )


def _diagnostics_control(service: ControlService) -> DiagnosticsSubsystem:
    """The gate's own view: the master switch, the UIA backend, the planner slot and grounding."""
    status = service.status()
    if not status.enabled:
        state = "off"
    elif status.available:
        state = "ready"
    else:
        state = "unavailable"
    facts = {
        "enabled": "true" if status.enabled else "false",
        "uia": "available" if status.uia else "unavailable",
        "plannerSlot": status.planner.slot,
        "plannerModel": status.planner.model,
        "grounding": "on" if status.grounding.enabled else "off",
        "pending": str(status.pending),
        "stepsInFlight": str(status.steps_in_flight),
    }
    return DiagnosticsSubsystem(
        state=state, detail=_diagnostics_text(status.detail), facts=facts
    )


def _diagnostics_vision(service: WebcamService, settings: Settings) -> DiagnosticsSubsystem:
    """The camera: the switch, whether a still/clip/watch holds it, and its last refusal."""
    status = service.status()
    if not settings.permissions.webcam:
        state = "off"
    elif status.available:
        state = "ready"
    else:
        state = "unavailable"
    facts = {
        "enabled": "true" if settings.permissions.webcam else "false",
        "cameraActive": "true" if status.active else "false",
        "frames": str(status.frames),
    }
    return DiagnosticsSubsystem(
        state=state, detail=_diagnostics_text(status.detail), facts=facts
    )


def _diagnostics_gpu(info: GpuInfo) -> DiagnosticsGpu:
    return DiagnosticsGpu(
        available=info.available,
        name=info.name,
        totalMb=info.total_mb,
        usedMb=info.used_mb,
        detail=_diagnostics_text(info.detail),
    )


def _diagnostics_endpoint(info: EndpointInfo) -> DiagnosticsEndpointResponse:
    return DiagnosticsEndpointResponse(
        state=info.state,
        detail=_diagnostics_text(info.detail),
        status=info.status,
        url=info.url,
        checkedAt=info.checked_at,
        models=info.models,
    )


def _build_proposer(
    settings_provider: SettingsProvider, bus: EventBus
) -> SkillProposer | None:
    """Build the skill proposer, or answer ``None`` when this process cannot propose (4.2 g).

    Two conditions, each a reason not to *have* a proposer rather than a reason to fail boot:

    * **no subscription key** — a proposal needs the ``utility`` model, and a sidecar whose key is
      missing already answers chat with "chat is unavailable"; a generator that could only fail
      would put a warning in the log of every successful task;
    * **a buildable model route and sandbox** — either can raise on a broken install, and a factory
      that raised here would take the whole sidecar down for a feature nobody asked for yet.

    The model route is ``routing_model_provider(settings_provider)``, resolved per proposal, so a
    model changed in Settings applies to the next one; the sandbox is the real branch-2 one, because
    a dry run that is not the containment a real run gets would make the verdict meaningless.
    """
    if not has_subscription_key():
        logger.info("skill proposals are off: %s is not set", KEY_ENV_VAR)
        return None
    try:
        return SkillProposer(routing_model_provider(settings_provider), Sandbox(), bus=bus)
    except Exception as exc:  # a broken install must not cost a bootable sidecar
        logger.warning("skill proposals are off: the proposer could not be built: %s", exc)
        return None


def create_app(
    *,
    settings_provider: SettingsProvider = load_settings,
    model_provider: ModelProvider | None = None,
    bus: EventBus | None = None,
    voice: VoiceRuntime | None = None,
    memory: MemoryService | None = None,
    control: ControlService | None = None,
    skills: SkillLibrary | None = None,
    skill_runner: SkillRunner | None = None,
    proposals: ProposalReviewer | None = None,
    webcam: WebcamService | None = None,
    opencv_warmup: OpenCvWarmup | None = None,
    diagnostics: Diagnostics | None = None,
    enable_voice: bool = True,
) -> FastAPI:
    """Build the sidecar ASGI application.

    Kept as a factory so tests (and the Rust supervisor) can build an app without relying on
    module-level state, and so every collaborator can be replaced by a fake.

    ``voice`` is the whole audio pipeline; ``enable_voice=False`` leaves it out entirely (the
    unit tests of the HTTP/chat surface do not want a supervisor task). The default runtime
    loads nothing at construction, and only starts loading if ``voice.enabled`` is set in the
    settings document.

    ``memory`` is the memory service. When it is not injected it is built here — and only when
    ``memory.enabled`` is set — so a document with memory off produces an app that records,
    extracts and retrieves nothing at all. Its extractor is wired to the **utility** slot
    through the production router, never to ``model_provider``: the latter is the chat slot, and
    R-002 forbids extraction from competing with the reply's model.

    ``control`` is the computer-control service (the permission gate and its pending
    confirmations). When it is not injected a real one is built here and published as
    ``app.state.control``. It is built even with ``permissions.computerControl`` off — it then
    answers ``available: false`` with the reason, so the routes and the confirm page need no
    special case — and its waiters are resolved as ``cancelled`` on shutdown, because a parked task
    cannot be allowed to hold the process open for its 90 s timeout.

    ``skills`` is the skills library (the folder scan plus the trust ladder). When it is not
    injected it is built here from the memory service's store, because ``procedural_skills`` lives
    in the memory database (schema v1 — no migration). With memory switched off, or its database
    unopenable, there is no place to keep trust: ``/skills`` then answers ``available: false`` with
    that reason instead of inventing a level, and the tab draws it. The library borrows the store,
    so it has nothing of its own to close.

    ``skill_runner`` is the sandboxed runner (node 2.2) the Run Now button talks to. When it is not
    injected one is built here **only together with the library**, because both halves come from the
    same trust store: a runner without a ladder could not answer the run-level permission, and a
    library handed in by a test has no store this factory can see. With no runner,
    ``GET /skills`` reports ``runner: false`` and the run route answers ``available: false`` with
    the reason, so the tab never draws a button that cannot work.

    ``skill_index`` (node 3.1) is the description matcher, built over the memory service's embedder
    — so it is cold exactly when the embedding model is, and matching switches on by itself after
    the boot warm-up. The chat turn is routed when the index, the library **and** the runner all
    exist: a match starts the run under the runner's own id and answers the turn with one line,
    while a miss (or any failure to decide) hands the turn to the model exactly as before.

    ``proposals`` (node 4.2) is the review path: the accept/dismiss decision over the proposals
    folder and the library's git repository. Built here whenever a library exists — accepting is
    "copy a folder and promote a row", which needs nothing else — and injectable so a test can hand
    in a reviewer whose git is deliberately broken.

    The **proposer** (node 4.1, wired here for the first time in 4.2) is built only when this
    process has a subscription key: generation needs a model, and a sidecar booted without one must
    start anyway (the task loop, the memory, the skills tab all work; only self-improvement is off).
    A construction failure is the same answer — a logged reason and no proposer — because a factory
    that raises here would take the whole sidecar down for a feature nobody asked for yet.

    ``webcam`` (node 5.1) is the camera. It is built **unconditionally** and opens nothing until a
    route asks: ``permissions.webcam`` is read per capture and per frame, so the switch is the only
    gate and a sidecar with it off still answers ``GET /vision/status`` (``available: false``) for
    the tray poll. Importing OpenCV is lazy, so building the app on a machine without ``cv2`` costs
    nothing and the routes then report the missing library instead of failing boot.

    ``opencv_warmup`` (the second half of 5.1's fix pass) is the background ``import cv2``. The
    first still after a fresh sidecar used to pay that import — 178-180 ms on the reference
    machine — inside its own second, which put it over the plan's clause; one daemon thread started
    here, after construction and before the first request, takes the cost off the first capture. It
    is fire-and-forget: this factory does not wait for it, so chat, voice and memory are never
    delayed.
    It imports **only** — no ``VideoCapture``, no device, no read of ``permissions.webcam`` — so the
    camera light stays off and the switch remains the only authority. A failing import is one log
    line and the camera answers ``available: false`` per call exactly as before. Injectable so a
    test can hand in a loader that blocks or raises and observe that boot is unaffected.

    Sight (node 5.2) rides the same ``webcam`` service: ``POST /chat`` hands a message that *is* one
    of the four sight phrases to ``ChatAgent.run_vision_turn``, which captures one frame and streams
    a description on the ordinary ``reply.*`` events. The model is the **vision** slot through
    ``routing_model_provider`` (``ModelResolver().resolve("vision", …)`` → ``build_model``), the
    JPEG never touches disk, and with the switch off the turn answers the service's refusal without
    asking any model at all.

    ``diagnostics`` (SP-8 node 5.2) is the process-owned half of ``GET /diagnostics``: the error
    ring, the ``nvidia-smi`` probe, the last endpoint check and the identity (version, pid, port).
    When it is not injected a default one is built here, reading the shared ring the sidecar's
    ``main()`` installed — the ring is **never** installed by this factory, because the test suite
    builds hundreds of apps and a factory that touched the global logging tree would collect the
    suite's own warnings. The GPU probe runs per ``GET`` (a live measurement), the endpoint probe
    only on ``POST /diagnostics/endpoint``: no page load, no boot hook, no polling.
    """
    event_bus = bus if bus is not None else EventBus()
    provider = (
        model_provider if model_provider is not None else routing_model_provider(settings_provider)
    )
    boot_settings = settings_provider()
    memory_service = memory
    if memory_service is None and boot_settings.memory.enabled:
        memory_service = MemoryService.open(
            extractor=(
                UtilityExtractor(routing_model_provider(settings_provider))
                if has_subscription_key()
                else None
            )
        )
    skill_library = skills
    trust_store: TrustStore | None = None
    if skill_library is None and memory_service is not None and memory_service.store is not None:
        trust_store = TrustStore(memory_service.store)
        skill_library = SkillLibrary(skills_dir(), trust_store)
    # The review path (node 4.2) is built with the library, because accepting means "copy a folder
    # and promote its row": without a library there is nowhere to accept into and the routes answer
    # ``available: false``. An injected reviewer is left alone — a test may want one whose git is
    # deliberately broken, and replacing it would make that seam a lie.
    proposal_reviewer = proposals
    if proposal_reviewer is None and skill_library is not None:
        proposal_reviewer = ProposalReviewer(skill_library)
    skill_proposer = _build_proposer(settings_provider, event_bus) if control is None else None
    control_service = (
        control
        if control is not None
        else ControlService(
            settings_provider,
            bus=event_bus,
            model_provider=provider,
            proposer=skill_proposer,
        )
    )
    if skill_runner is None and skill_library is not None and trust_store is not None:
        # The runner writes its outcome rows to the same ``audit.jsonl`` the gate's decision rows
        # land in (the AuditLog resolves the path per append), so one run's correlation by
        # ``taskId`` is a property of the file, not of sharing an object.
        skill_runner = SkillRunner(
            skill_library,
            trust_store,
            control_service.gate,
            control_service.registry,
            AuditLog(),
            event_bus,
            settings_provider,
        )

    # Node 3.1: description matching rides the memory service's embedder, so it is cold exactly
    # when memory is cold and turns itself on after the boot warm-up with no re-wiring. With no
    # memory service there is no embedder to borrow and the route is simply absent.
    skill_index = SkillIndex(memory_service.embedder) if memory_service is not None else None

    # Node 5.1: the camera. Built even with the switch off (as ``control`` is): the routes then
    # answer ``available: false`` with the reason, and ``GET /vision/status`` still answers 200 so
    # the tray poll can tell "off" (a state) from "unreachable" (a failed poll). Deliberately not
    # cached from ``boot_settings``: the switch is read by the service per capture and per frame.
    webcam_service = webcam if webcam is not None else WebcamService(settings_provider)

    # SP-8 node 5.2: the process-owned diagnostics. Built (never installed) here: the default reads
    # the shared ring, and `main()` is what attaches it to the logging tree. Injected through the
    # factory so a test hands in fakes for both probes and runs the real routes with no process and
    # no socket.
    diagnostics_service = diagnostics if diagnostics is not None else Diagnostics()

    # Node 5.1 / D1: the first still after a fresh sidecar spent 178-180 ms of its second on
    # ``import cv2``. One daemon thread imports it here, before a request can arrive: off the boot
    # path (``start`` returns at once), off the event loop, and import-only — no ``VideoCapture``,
    # no device, no read of ``permissions.webcam``, so the camera light stays off and the switch
    # stays the only answer. Shared per process, so a second app starts nothing and logs nothing.
    opencv_import = opencv_warmup if opencv_warmup is not None else DEFAULT_OPENCV_WARMUP
    opencv_import.start()

    def _match_skill(
        library: SkillLibrary, index: SkillIndex, message: str
    ) -> tuple[SkillMatch, SkillEntry] | None:
        """Scan, refresh the index, and answer the match with the trust level in force for it.

        One read gives both: ``list()`` is the only library read that merges the folder with the
        ladder, and the level decides whether a match may run at all. Checking it here — rather
        than letting the run discover it — is what keeps the bubble from announcing a run the
        ladder has already refused.
        """
        entries = library.list()
        index.rebuild(entries)
        matched = index.match(message)
        if matched is None:
            return None
        for entry in entries:
            if entry.name == matched.name:
                return matched, entry
        return None  # pragma: no cover - the match came from this very list

    async def route_skill(message: str, turn_id: str) -> SkillReply | None:
        """Route one chat turn to a skill when a description is close enough; else ``None``.

        ``None`` is the answer for a miss **and** for every way matching can fail (a cold embedder,
        an unreadable trust table, a folder that vanished, a scan that took too long): the model
        then answers the turn exactly as it did before this node. The one thing that is *not* a
        silent fall-through is a refusal the ladder or the runner states — a quarantined skill, one
        already running, a sidecar shutting down — because that is an answer the person can act on,
        and claiming a run started would be a lie.
        """
        library = skill_library
        index = skill_index
        runner = skill_runner
        if library is None or index is None or runner is None:
            return None
        try:
            decision = await asyncio.wait_for(
                asyncio.to_thread(_match_skill, library, index, message),
                SKILL_ROUTE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.debug("skill matching for turn %s took too long; the model answers", turn_id)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("skill matching for turn %s failed: %s", turn_id, exc)
            return None
        if decision is None:
            return None
        match, entry = decision
        logger.debug(
            "turn %s matched the skill %s (cosine %.3f)", turn_id, match.name, match.score
        )
        if entry.trust == "quarantined":
            return SkillReply(
                skill=entry.name, text=SKILL_QUARANTINED_DETAIL.format(name=entry.name)
            )
        # Resolve the matched name through the public lookup: a folder can be deleted between the
        # scan that indexed it and this line, and starting a name that is gone would be a story.
        skill = await asyncio.to_thread(library.get, entry.name)
        if skill is None:
            return None
        try:
            handle = await runner.start(skill.name)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # UnknownSkill, SkillLibraryUnavailable, a runner bug
            logger.warning("the skill %s could not be started: %s", skill.name, exc)
            return SkillReply(skill=skill.name, text=f"{skill.name} could not be started: {exc}")
        if not handle.available:
            return SkillReply(
                skill=skill.name,
                text=handle.detail or f"{skill.name} could not be started.",
            )
        # Deliberately not awaiting the run: a skill may take its full timeout, and the bubble
        # must settle now. The run's own task.started/step/done events carry the progress.
        return SkillReply(
            skill=skill.name,
            text=f"Running the skill {skill.name}. Its progress is in the task panel.",
        )

    agent = ChatAgent(
        event_bus,
        model_provider=provider,
        memory=memory_service,
        # Only wired when there is something to route with; otherwise the agent is exactly the
        # agent it was before SP-7 and every turn takes the model path unchanged.
        skill_router=(
            route_skill
            if skill_index is not None and skill_library is not None and skill_runner is not None
            else None
        ),
        # Node 5.2: the vision turn's camera. The service is always built (5.1), and with the
        # switch off it answers its own refusal per capture, so the turn degrades honestly instead
        # of the whole sight path disappearing from the agent.
        vision=webcam_service,
        # The web-search switch: read by the agent once per turn from the same provider every other
        # collaborator uses, so Settings → Permissions applies to the next reply instead of the
        # next launch. Never captured from ``boot_settings``, for exactly that reason.
        settings_provider=settings_provider,
    )
    if voice is not None:
        voice_runtime: VoiceRuntime | None = voice
    elif enable_voice:
        voice_runtime = VoiceRuntime(event_bus, settings_provider, agent=agent)
    else:
        voice_runtime = None
    turns: set[asyncio.Task[None]] = set()
    warmup: asyncio.Task[None] | None = None

    def _turn_finished(task: asyncio.Task[None]) -> None:
        turns.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            # run_turn() reports failures as events; this only fires on a bug in that contract.
            logger.error("chat turn task crashed: %s", error)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        nonlocal warmup
        logger.info(
            "allice-core %s starting (%d subscribers)", __version__, event_bus.subscriber_count
        )
        if voice_runtime is not None:
            await voice_runtime.start()
        # The embedding model load is a blocking, ~130 MB-on-first-run operation. Warming it in
        # the background means the first reply does not pay for it, and a failure (no model file,
        # no network for the first download) leaves memory merely cold instead of failing boot.
        if memory_service is not None and memory_service.enabled and memory_service.available:
            warmup = asyncio.create_task(_warm_memory(memory_service), name="memory-warmup")
        try:
            yield
        finally:
            # The camera goes first: releasing it is the one shutdown action a person can see on
            # the device itself, and it must not wait behind a control task or a voice turn.
            webcam_service.close()
            # Control next: a task parked on a confirmation is resolved as ``cancelled`` (and
            # announced) while the process — and its SSE subscribers — still exist, and a running
            # task is cancelled before its subscribers disappear. Quitting must never leave a
            # person's confirm window open on a request nobody can answer.
            await control_service.aclose()
            if skill_runner is not None:
                # After control and before the subscribers go: a run parked on the same confirmation
                # window is cancelled with it, and its sandbox child is reaped on the way out.
                await skill_runner.aclose()
            if voice_runtime is not None:
                await voice_runtime.stop()
            if memory_service is not None:
                await memory_service.aclose()
            pending = tuple(turns)
            if warmup is not None:
                warmup.cancel()
                pending += (warmup,)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            logger.info("allice-core stopped")

    app = FastAPI(
        title="allice-core",
        version=__version__,
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    # Registered before the routes so it wraps every response, including the SSE stream.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(ALLOWED_ORIGINS),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Accept", "Content-Type"],
        # Never combined with a wildcard origin, and the sidecar has no cookies/session.
        allow_credentials=False,
        max_age=600,
    )
    # Exposed so shutdown and tests can await in-flight turns.
    app.state.pending_turns = turns
    # Exposed so shutdown and tests can await in-flight control tasks (the service's live set).
    app.state.pending_tasks = control_service.pending_tasks
    # Exposed so the tests can drive the scheduler and assert what the app wired up.
    app.state.memory = memory_service
    # Exposed so the confirm window's routes, branch 3's planner and the tests share one object.
    app.state.control = control_service
    # Exposed so the Skills routes' collaborator and the tests share one object.
    app.state.skills = skill_library
    # Exposed so the run route, the lifespan's shutdown and the tests share one runner.
    app.state.skill_runner = skill_runner
    # Exposed so the description matcher's state can be inspected without a turn.
    app.state.skill_index = skill_index
    # Exposed so the proposal card's routes and the tests share the reviewer, and so a test can
    # assert the proposer 4.1 built is (or is not) wired into the control service.
    app.state.proposals = proposal_reviewer
    app.state.skill_proposer = skill_proposer
    # Exposed so the vision routes, the lifespan's shutdown and the tests share one camera service.
    app.state.webcam = webcam_service
    # Exposed so a test can inspect the background import: its thread, or that a second app reused
    # the one this process already started.
    app.state.opencv_warmup = opencv_import
    # Exposed so the diagnostics routes and the tests share one object (and so a test can read the
    # ring a request captured without reaching into the module).
    app.state.diagnostics = diagnostics_service

    @app.get("/health", tags=["system"])
    async def health() -> HealthResponse:
        """Liveness probe consumed by the Rust supervisor and by the frontend status chip."""
        settings = settings_provider()
        return HealthResponse(
            ok=True,
            version=__version__,
            models=HealthModels(
                chat=settings.models.chat,
                vision=settings.models.vision,
                utility=settings.models.utility,
            ),
        )

    @app.get("/events", tags=["system"])
    async def events() -> StreamingResponse:
        """SSE stream of every bus event, starting with the current backend status."""
        state, detail = _status_snapshot()
        initial: Sequence[tuple[str, Mapping[str, object]]] = [
            (BACKEND_STATUS, BackendStatus(state=state, detail=detail))
        ]
        return StreamingResponse(
            event_stream(
                event_bus,
                initial=initial,
                keep_alive_seconds=KEEP_ALIVE_SECONDS,
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                # Tauri/webview proxies must not buffer the stream.
                "X-Accel-Buffering": "no",
            },
        )

    @app.post("/chat", tags=["chat"])
    async def chat(request: ChatRequest) -> ChatAccepted:
        """Accept a turn and return its id; the reply is streamed on ``/events``.

        A message that **is** one of the fixed sight phrases (``"what do you see"``, ``"¿qué ves"``,
        ``"look at me"``, ``"mírame"``, on a lowercased and accent-folded whole-message form) is
        answered by :meth:`~allice_core.agent.ChatAgent.run_vision_turn`: one frame, one vision-slot
        request, the same ``reply.*`` events. Every other message is the chat turn it always was,
        including one that merely contains a phrase. The phrase list is checked here, at the one
        HTTP edge where a chat message enters, so it can never shadow a skill match or a voice turn.
        """
        turn_id = uuid.uuid4().hex
        if agent.vision is not None and is_vision_request(request.message):
            task = asyncio.create_task(
                agent.run_vision_turn(turn_id, request.message, request.history),
                name=f"vision-turn-{turn_id}",
            )
        else:
            task = asyncio.create_task(
                agent.run_turn(turn_id, request.message, request.history),
                name=f"chat-turn-{turn_id}",
            )
        turns.add(task)
        task.add_done_callback(_turn_finished)
        return ChatAccepted(turnId=turn_id)

    @app.get("/audio/devices", tags=["voice"])
    async def audio_devices() -> AudioDevicesResponse:
        """Input/output devices for the Voice tab.

        PortAudio enumeration is a blocking driver call, so it runs off the event loop; a
        machine with no audio backend still gets a well-formed answer (``available=false``).
        """
        if voice_runtime is None:
            return AudioDevicesResponse(
                inputs=[],
                outputs=[],
                defaultInput=None,
                defaultOutput=None,
                available=False,
                detail="voice is disabled in this process",
            )
        return _devices_response(await asyncio.to_thread(voice_runtime.devices))

    @app.get("/voice/status", tags=["voice"])
    async def voice_status() -> VoiceStatusResponse:
        """What the voice pipeline is doing: models, capture, trigger mode, settings."""
        if voice_runtime is None:
            return VoiceStatusResponse(
                enabled=False,
                mode="disabled",
                state="idle",
                detail="voice is disabled in this process",
                pushToTalk=False,
                hotkey="",
                triggerMode="open-mic",
                vadReady=False,
                sttReady=False,
                sttModel="",
                sttDevice=None,
                sttComputeType=None,
                captureRunning=False,
                captureDevice=None,
                capturedFrames=0,
                droppedFrames=0,
                assetsComplete=False,
                ttsReady=False,
                ttsModel="",
                ttsVoices=0,
                ttsVoice="",
                ttsDetail=None,
                ttsPlaying=False,
            )
        return _voice_status_response(voice_runtime.status())

    @app.get("/voice/voices", tags=["voice"])
    async def voice_voices() -> VoiceCatalogResponse:
        """The TTS voices the loaded model ships, grouped by language (picker options).

        Read from ``kokoro.get_voices()`` on every call: a model swap changes the list without a
        restart, and the tab never ships a hardcoded catalogue.
        """
        if voice_runtime is None:
            return VoiceCatalogResponse(
                available=False,
                groups=[],
                default="",
                english="",
                spanish="",
                detail="voice is disabled in this process",
            )
        return _voice_catalog_response(voice_runtime.voices())

    @app.get("/voice/latency", tags=["voice"])
    async def voice_latency(limit: LatencyLimit = LATENCY_TURNS_DEFAULT) -> VoiceLatencyResponse:
        """Rolling latency of the last turns: p50/p95 per mark plus the newest records.

        Read from the in-process recorder the loop writes into — no estimation, no re-reading of
        logs. The window is bounded (``window`` turns) and the ``turns`` list is capped by
        ``limit``, so the response is the same size after a thousand turns as after ten.
        """
        if voice_runtime is None:
            return _latency_response(LatencyStats.empty(detail="voice is disabled in this process"))
        return _latency_response(voice_runtime.latency(limit=limit))

    @app.post("/voice/preview", tags=["voice"])
    async def voice_preview(request: VoicePreviewRequest) -> VoicePreviewResponse:
        """Speak a short sample through one voice (the picker's Preview button)."""
        if voice_runtime is None:
            raise HTTPException(status_code=409, detail="voice is disabled in this process")
        try:
            choice = await voice_runtime.preview(request.voice)
        except VoiceUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return VoicePreviewResponse(voice=choice.voice, language=choice.language, note=choice.note)

    @app.post("/voice/listen", tags=["voice"])
    async def voice_listen() -> VoiceListenResponse:
        """Manual trigger: the global hotkey, the tray item and the API all land here."""
        if voice_runtime is None:
            raise HTTPException(status_code=409, detail="voice is disabled in this process")
        try:
            state = await voice_runtime.request_listen()
        except VoiceUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return VoiceListenResponse(state=state)

    @app.post("/voice/cancel", tags=["voice"])
    async def voice_cancel() -> VoiceCancelResponse:
        """Drop the turn in flight and return to ``idle`` (mirrors ``/voice/listen``)."""
        if voice_runtime is None:
            raise HTTPException(status_code=409, detail="voice is disabled in this process")
        try:
            state = await voice_runtime.request_cancel()
        except VoiceUnavailable as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return VoiceCancelResponse(state=state)

    # SP-8 node 4.2: the model-acquisition job. Deliberately **outside** the ``voice_runtime is
    # None`` guard — it writes files, it does not need the audio engine, and a fresh install whose
    # first turn is still on the CPU must be able to fetch its weights and its GPU payload.
    # Nothing calls ``start`` except the POST below: no boot hook, no settings listener, no
    # failure path. The two routes add no SSE name and no CORS method.
    prefetch_job = PrefetchJob()

    @app.get("/voice/prefetch", tags=["voice"])
    async def voice_prefetch_status() -> VoicePrefetchResponse:
        """The job's state, each family's state, and what is on disk when nothing has run."""
        return _prefetch_response(prefetch_job.status())

    @app.post("/voice/prefetch", tags=["voice"])
    async def voice_prefetch_start(
        request: VoicePrefetchRequest | None = None,
    ) -> VoicePrefetchResponse:
        """Start one acquisition job; while it runs, a second POST returns the same job."""
        families = DEFAULT_FAMILIES if request is None or not request.families else request.families
        force = request is not None and request.force
        return _prefetch_response(prefetch_job.start(families, force=force))

    # ------------------------------------------------------------------ memory
    #
    # Memory is a feature that can be off, cold or unopenable while the app is fine, so the read
    # side answers 200 with ``available: false`` and a ``detail`` — that is a state the tab has
    # to draw, not an error. Only a *hard* failure of an otherwise-available memory is an
    # ``HTTPException``. Every mutation is a POST: ``DELETE``/``PATCH`` are outside the app's CORS
    # method list, and the WebView's preflight would refuse them before they left the app.

    def _memory_unavailable() -> str:
        """Why there is no memory collaborator (for the ``available: false`` answers)."""
        if memory_service is None:
            return "memory is disabled in this process"
        return memory_service.detail or "memory is unavailable"

    @app.get("/memory/status", tags=["memory"])
    async def memory_status() -> MemoryStatusResponse:
        """Availability, counts and the extraction scheduler's state."""
        if memory_service is None:
            return _memory_off_status("memory is disabled in this process")
        return _memory_status_response(await asyncio.to_thread(memory_service.status))

    @app.get("/memory/search", tags=["memory"])
    async def memory_search(q: str = "", limit: MemoryLimit = 20) -> MemorySearchResponse:
        """Facts and episodes matching ``q`` (literal, case-insensitive)."""
        if memory_service is None or not memory_service.available:
            return MemorySearchResponse(
                available=False, detail=_memory_unavailable(), query=q, facts=[], episodes=[]
            )
        result = await asyncio.to_thread(memory_service.find, q, limit=limit)
        return MemorySearchResponse(
            available=True,
            detail=None,
            query=q,
            facts=[_fact_model(fact) for fact in result.facts],
            episodes=[_episode_model(episode) for episode in result.episodes],
        )

    @app.get("/memory/facts", tags=["memory"])
    async def memory_facts(limit: MemoryLimit = 100) -> MemoryFactListResponse:
        """The live facts, newest first."""
        if memory_service is None or not memory_service.available:
            return MemoryFactListResponse(
                available=False, detail=_memory_unavailable(), total=0, facts=[]
            )
        facts = await asyncio.to_thread(memory_service.facts, limit=limit)
        return MemoryFactListResponse(
            available=True,
            detail=None,
            total=len(facts),
            facts=[_fact_model(fact) for fact in facts],
        )

    @app.get("/memory/episodes", tags=["memory"])
    async def memory_episodes(limit: MemoryLimit = 50) -> MemoryEpisodeListResponse:
        """The recorded sessions, newest first."""
        if memory_service is None or not memory_service.available:
            return MemoryEpisodeListResponse(
                available=False, detail=_memory_unavailable(), total=0, episodes=[]
            )
        episodes = await asyncio.to_thread(memory_service.episodes, limit=limit)
        return MemoryEpisodeListResponse(
            available=True,
            detail=None,
            total=len(episodes),
            episodes=[_episode_model(episode) for episode in episodes],
        )

    @app.post("/memory/facts/{fact_id}", tags=["memory"])
    async def memory_edit_fact(
        fact_id: int, request: MemoryFactEditRequest
    ) -> MemoryFactResponse:
        """Rewrite one fact's text (and re-embed it)."""
        if memory_service is None or not memory_service.available:
            return MemoryFactResponse(
                available=False, detail=_memory_unavailable(), fact=None
            )
        try:
            fact = await asyncio.to_thread(memory_service.edit_fact, fact_id, request.text)
        except MemoryInvalid as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except MemoryUnavailable as exc:
            return MemoryFactResponse(available=False, detail=str(exc), fact=None)
        if fact is None:
            raise HTTPException(status_code=404, detail=f"fact {fact_id} does not exist")
        return MemoryFactResponse(available=True, detail=None, fact=_fact_model(fact))

    @app.post("/memory/facts/{fact_id}/forget", tags=["memory"])
    async def memory_forget_fact(fact_id: int) -> MemoryForgetResponse:
        """Forget one fact: the row is kept soft-deleted, its vector row goes away."""
        if memory_service is None or not memory_service.available:
            return MemoryForgetResponse(
                available=False, detail=_memory_unavailable(), id=fact_id, forgotten=False
            )
        try:
            forgotten = await asyncio.to_thread(memory_service.forget_fact, fact_id)
        except MemoryUnavailable as exc:
            return MemoryForgetResponse(
                available=False, detail=str(exc), id=fact_id, forgotten=False
            )
        if not forgotten:
            raise HTTPException(status_code=404, detail=f"fact {fact_id} does not exist")
        return MemoryForgetResponse(available=True, detail=None, id=fact_id, forgotten=True)

    @app.post("/memory/reset", tags=["memory"])
    async def memory_reset(request: MemoryResetRequest) -> MemoryResetResponse:
        """Erase messages, episodes and facts. Refuses without the typed confirmation."""
        if memory_service is None or not memory_service.available:
            return MemoryResetResponse(
                available=False, detail=_memory_unavailable(), deleted=0, facts=0
            )
        if request.confirm != MEMORY_RESET_CONFIRMATION:
            raise HTTPException(
                status_code=409,
                detail=f'send {{"confirm": "{MEMORY_RESET_CONFIRMATION}"}} to erase all memory',
            )
        try:
            report = await asyncio.to_thread(memory_service.reset)
        except MemoryUnavailable as exc:
            return MemoryResetResponse(available=False, detail=str(exc), deleted=0, facts=0)
        return MemoryResetResponse(
            available=True, detail=None, deleted=report.total, facts=report.facts
        )

    @app.post("/memory/rebuild", tags=["memory"])
    async def memory_rebuild() -> MemoryRebuildResponse:
        """Re-embed every live fact (the recovery path after a lost vector table).

        Runs in a worker thread: it embeds every fact, and doing that on the event loop would
        stall every SSE stream (including the reply being spoken) for the whole rebuild.
        """
        if memory_service is None or not memory_service.available:
            return MemoryRebuildResponse(available=False, detail=_memory_unavailable(), facts=0)
        try:
            count = await asyncio.to_thread(memory_service.rebuild_index)
        except MemoryUnavailable as exc:
            return MemoryRebuildResponse(available=False, detail=str(exc), facts=0)
        return MemoryRebuildResponse(available=True, detail=None, facts=count)

    # ------------------------------------------------------------------ skills
    #
    # The Skills tab's surface: the list, one trust change at a time, the re-arm that is the only
    # way out of quarantine, and the reveal button. It follows ``/memory/*``'s discipline — a
    # library that cannot be read is a 200 with ``available: false`` and a truthful ``detail``,
    # never a 500 — because the skills folder and the trust table are both things that can be
    # missing while the rest of the app works. The two answers a person can act on are status
    # codes instead: an unknown skill is 404 and a transition the ladder does not have is 409,
    # with the refused pair in the body. Every mutation is a POST (CORS admits GET/POST/OPTIONS).

    def _skills_unavailable() -> str:
        """Why there is no skills library (used when no collaborator exists at all).

        A library that exists but cannot read its trust table reports its own reason instead
        (``status.detail`` / the exception's message).
        """
        return (
            "skills are unavailable because the memory database is not open in this process; "
            "skill trust is stored there"
        )

    def _runner_unavailable() -> str:
        """Why Run Now cannot start anything in this process (no runner was built).

        The runner needs the trust ladder the library owns, so a sidecar with no memory database has
        neither: it cannot know whether a skill is a draft (ask), trusted (run) or quarantined
        (refuse), and guessing is exactly what the ladder exists to prevent.
        """
        return (
            "skills cannot be run because this process has no skill runner; it is built with the "
            "skills library, so the memory database has to be open"
        )

    @app.get("/skills", tags=["skills"])
    async def skills_list() -> SkillsResponse:
        """Every skill, rescanned on this request, with the trust level in force."""
        library = skill_library
        if library is None:
            return SkillsResponse(
                available=False, detail=_skills_unavailable(), skills=[], runner=False
            )
        status = await asyncio.to_thread(library.status)
        if not status.available:
            return SkillsResponse(
                available=False,
                detail=status.detail or _skills_unavailable(),
                skills=[],
                runner=False,
            )
        try:
            entries = await asyncio.to_thread(library.list)
        except SkillLibraryUnavailable as exc:
            return SkillsResponse(available=False, detail=str(exc), skills=[], runner=False)
        return SkillsResponse(
            available=True,
            detail=None,
            skills=[_skill_model(entry) for entry in entries],
            # True exactly when a runner exists to start one: without a trust table (no memory)
            # there is no ladder to ask, so the tab draws no Run Now rather than a dead button.
            runner=skill_runner is not None,
        )

    @app.post("/skills/{name}/trust", tags=["skills"])
    async def skills_set_trust(name: str, request: SkillTrustRequest) -> SkillActionResponse:
        """Apply one legal rung of the ladder (or a quarantine).

        A 409 means the ladder has no such edge — ``draft → trusted``, ``trusted → reviewed``, or
        ``quarantined → draft`` (that one comes back only through ``POST /skills/{name}/rearm``) —
        and the body names the pair and what the current level does allow. A 409 is also the answer
        when the skill's originating proposal recorded a blocking dry run: ``reviewed → trusted``
        is a legal edge, but the skill must not reach the one level that runs silently after a dry
        run that failed (GR-035, node 8.2).
        """
        library = skill_library
        if library is None:
            return SkillActionResponse(
                available=False, detail=_skills_unavailable(), skill=None
            )
        try:
            entry = await asyncio.to_thread(library.set_trust, name, request.trust)
        except UnknownSkill as exc:
            raise HTTPException(
                status_code=404, detail=f"the skill {name!r} does not exist"
            ) from exc
        except DryRunBlocked as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except InvalidTrustTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SkillLibraryUnavailable as exc:
            return SkillActionResponse(available=False, detail=str(exc), skill=None)
        return SkillActionResponse(available=True, detail=None, skill=_skill_model(entry))

    @app.post("/skills/{name}/rearm", tags=["skills"])
    async def skills_rearm(name: str) -> SkillActionResponse:
        """Bring a quarantined skill back to ``draft`` (the only exit from quarantine).

        The re-arm is deliberately not a ``trust`` request with ``{"trust": "draft"}``: it is a
        separate, explicit action (GR-028), so no client can lift a quarantine by walking the
        ordinary promotion path. A skill that is not quarantined has nothing to re-arm → 409.
        """
        library = skill_library
        if library is None:
            return SkillActionResponse(
                available=False, detail=_skills_unavailable(), skill=None
            )
        try:
            entry = await asyncio.to_thread(library.rearm, name)
        except UnknownSkill as exc:
            raise HTTPException(
                status_code=404, detail=f"the skill {name!r} does not exist"
            ) from exc
        except InvalidTrustTransition as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SkillLibraryUnavailable as exc:
            return SkillActionResponse(available=False, detail=str(exc), skill=None)
        return SkillActionResponse(available=True, detail=None, skill=_skill_model(entry))

    @app.post("/skills/reveal", tags=["skills"])
    async def skills_reveal() -> SkillRevealResponse:
        """Open the skills folder in the file manager (the tab's "Open folder" button).

        The folder is the one the sidecar computed, never a path from the request: this is the
        person's own click in their own settings window, so it does not go through the capability
        gate (it is not a tool call) and it cannot be pointed anywhere else.
        """
        library = skill_library
        if library is None:
            return SkillRevealResponse(
                available=False, detail=_skills_unavailable(), path=None
            )
        try:
            root = await asyncio.to_thread(library.reveal)
        except SkillLibraryUnavailable as exc:
            return SkillRevealResponse(available=False, detail=str(exc), path=None)
        return SkillRevealResponse(available=True, detail=None, path=str(root))

    @app.post("/skills/{name}/run", tags=["skills"])
    async def skills_run(name: str) -> SkillRunResponse:
        """Start one run of a skill (the tab's Run Now button).

        The answer is "a run started", not "the run succeeded": the run's first step may be the
        run-level confirmation, which waits up to 90 s for the person, so holding this request open
        would time it out behind their own click. Everything after this point is the existing
        ``task.*`` stream under the returned ``taskId``, which the chat task panel renders with no
        extra front end.

        ``available: false`` with a ``taskId: null`` is the normal double-click answer ("that skill
        is already running"), not an error; an unknown skill is still a 404, because that is a name
        the person can correct.
        """
        runner = skill_runner
        if runner is None:
            return SkillRunResponse(
                available=False,
                detail=_runner_unavailable(),
                taskId=None,
                runner=False,
            )
        try:
            handle: RunHandle = await runner.start(name)
        except UnknownSkill as exc:
            raise HTTPException(
                status_code=404, detail=f"the skill {name!r} does not exist"
            ) from exc
        except SkillLibraryUnavailable as exc:
            return SkillRunResponse(
                available=False, detail=str(exc), taskId=None, runner=True
            )
        return SkillRunResponse(
            available=handle.available,
            detail=handle.detail,
            taskId=handle.task_id,
            runner=True,
        )

    # ------------------------------------------------------------------ proposals (4.2)
    #
    # The review card's two routes: the queue the chat page (and the Skills tab) lists, and the one
    # decision a person makes about an entry. They follow the same discipline as the rest of
    # ``/skills``: a sidecar with no library answers ``available: false`` with a truthful detail
    # rather than a 500, the two answers a person can act on are status codes — 409 for a proposal
    # that is gone or already decided, 422 for one the loader refuses — and every mutation is a POST
    # (CORS admits GET/POST/OPTIONS only). Accept is *not* an idempotent retry: a second accept is a
    # 409, because the first one already wrote the skill, promoted its row and committed.

    def _proposals_unavailable() -> str:
        """Why there is no review queue in this process (the ``available: false`` answer)."""
        return (
            "skill proposals are unavailable because the memory database is not open in this "
            "process; accepting one writes a skill whose trust is stored there"
        )

    @app.get("/skills/proposals", tags=["skills"])
    async def skills_proposals() -> SkillProposalsResponse:
        """The proposals waiting for review, newest first, with their diffs and verdicts.

        A missing proposals folder is an **empty queue**, not a failure: a person who has never had
        a proposal has nothing to review. Each entry carries the status on disk, so a card whose
        two buttons were pressed in an earlier session shows the decision instead of offering it
        again.
        """
        reviewer = proposal_reviewer
        if reviewer is None:
            return SkillProposalsResponse(
                available=False, detail=_proposals_unavailable(), proposals=[]
            )
        models = await asyncio.to_thread(
            lambda: [_proposal_model(proposal) for proposal in reviewer.list()]
        )
        return SkillProposalsResponse(available=True, detail=None, proposals=models)

    @app.post("/skills/proposals/{proposal_id}", tags=["skills"])
    async def skills_decide_proposal(
        proposal_id: str, request: ProposalDecisionRequest
    ) -> ProposalDecisionResponse:
        """Accept or dismiss one proposal (the card's two buttons).

        ``accept`` copies the proposal into the library, promotes the new skill to ``reviewed``
        through the trust ladder and commits the library, then answers with all three facts — the
        commit included, because "saved, but not committed" is a state the card has to be able to
        say. ``dismiss`` writes nothing at all.

        A 409 means the proposal cannot be decided in the state it is in (already accepted or
        dismissed, deleted, or its name is now taken) and the body says which. A 422 means the
        loader refused the copied folder: the copy is removed and the body is the loader's own
        sentence, so nothing half-loaded stays in the library.
        """
        reviewer = proposal_reviewer
        if reviewer is None:
            return ProposalDecisionResponse(
                available=False,
                detail=_proposals_unavailable(),
                proposal=None,
                skill=None,
                git=None,
            )
        try:
            outcome = await asyncio.to_thread(
                reviewer.decide, proposal_id, request.decision
            )
        except UnknownProposal as exc:
            raise HTTPException(
                status_code=409,
                detail=f"the proposal {proposal_id!r} does not exist",
            ) from exc
        except ProposalConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ProposalRejected as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except ProposalStoreUnavailable as exc:
            # Sometimes the skill *was* written and only the marker failed: the sentence says so,
            # and the alternative (a 500 after a successful copy) would be a lie about the library.
            return ProposalDecisionResponse(
                available=False, detail=str(exc), proposal=None, skill=None, git=None
            )
        return ProposalDecisionResponse(
            available=True,
            detail=None,
            proposal=_proposal_model(outcome.proposal),
            skill=_skill_model(outcome.skill) if outcome.skill is not None else None,
            git=(
                GitCommitModel(ok=outcome.git.ok, detail=outcome.git.detail)
                if outcome.git is not None
                else None
            ),
        )

    # ------------------------------------------------------------------ control
    #
    # The confirmation channel and the task loop. The bus announces that a request exists
    # (``permission.request``) and the answer comes back over HTTP — the bus is fan-out with no
    # reply channel — so the decision route is the only way a person's click reaches the gate. The
    # reads degrade as data exactly like ``/memory/*`` (200 + ``available: false`` + ``detail``, an
    # empty queue); the decision and the cancel refuse with a status code, because once control is
    # off or the process is shutting down there is nobody left to decide or stop anything. Nothing
    # here blocks: the gate's pending map and the task registry are loop-only state.

    def _control_unavailable() -> str:
        """Why there is nothing to control right now (for the ``available: false`` answers)."""
        return control_service.detail or "computer control is unavailable"

    @app.get("/control/status", tags=["control"])
    async def control_status() -> ControlStatusResponse:
        """Availability, the UIA backend, the vision switch, the planner model and live steps.

        Read from the settings document on this request (never captured at boot), so a switch the
        user flips applies to the next task without a restart.
        """
        status = control_service.status()
        return ControlStatusResponse(
            available=status.available,
            enabled=status.enabled,
            detail=status.detail,
            pending=status.pending,
            uia=status.uia,
            grounding=ControlGroundingStatus(
                enabled=status.grounding.enabled,
                available=status.grounding.available,
                detail=status.grounding.detail,
                calls=status.grounding.calls,
            ),
            planner=ControlPlannerStatus(
                slot=status.planner.slot,
                model=status.planner.model,
            ),
            stepsInFlight=status.steps_in_flight,
        )

    @app.post("/control/tasks", tags=["control"])
    async def control_start_task(request: ControlTaskRequest) -> ControlTaskAccepted:
        """Start one task from a natural-language request; the progress flows on ``/events``.

        The route does not run the task: it announces ``task.started`` and returns the id, exactly
        like ``POST /chat`` returns a ``turnId``. A task that cannot start (control off, no model,
        no bus) still answers 200 with ``available: false`` and the reason.
        """
        accepted = await control_service.start_task(request.text)
        return ControlTaskAccepted(
            taskId=accepted.task_id,
            available=accepted.task_id is not None,
            detail=accepted.detail,
        )

    @app.post("/control/tasks/{task_id}/cancel", tags=["control"])
    async def control_cancel_task(task_id: str) -> ControlCancelResponse:
        """Stop a running task: the next step is refused and the current await is cancelled.

        The terminal ``task.done {ok: false}`` is published by the planner itself, so there is one
        writer per ending and the panel cannot be told twice. An unknown id — or a task that already
        ended — is a 404: there is nothing to cancel, and pretending otherwise would make the
        button lie.
        """
        if not control_service.available:
            raise HTTPException(status_code=409, detail=_control_unavailable())
        if not await control_service.cancel(task_id):
            raise HTTPException(status_code=404, detail=f"task {task_id} is not running")
        return ControlCancelResponse(cancelled=True)

    @app.get("/control/pending", tags=["control"])
    async def control_pending() -> ControlPendingResponse:
        """The confirmations waiting for an answer, oldest first (the confirm window's queue)."""
        if not control_service.available:
            return ControlPendingResponse(
                available=False, detail=_control_unavailable(), requests=[]
            )
        return ControlPendingResponse(
            available=True,
            detail=None,
            requests=[_control_pending_model(pending) for pending in control_service.pending],
        )

    @app.post("/control/requests/{request_id}", tags=["control"])
    async def control_decide(
        request_id: str, request: ControlDecisionRequest
    ) -> ControlDecisionResponse:
        """Answer one pending confirmation — the confirm window's Approve and Deny buttons.

        The status codes carry the distinction the gate deliberately does not: an accepted answer
        is 200, a second answer to the same request is 409 (the click was real, the request is
        over), an id this process never issued — or one that already timed out — is 404, and a
        malformed body is 422 from the model before this function runs.
        """
        confirmed: Confirmation = "approved" if request.decision == "approve" else "denied"
        outcome = control_service.resolve(request_id, confirmed)
        if outcome == "unavailable":
            raise HTTPException(status_code=409, detail=_control_unavailable())
        if outcome == "unknown":
            raise HTTPException(status_code=404, detail=f"request {request_id} is not pending")
        if outcome == "decided":
            raise HTTPException(
                status_code=409,
                detail=f"request {request_id} was already decided or has expired",
            )
        return ControlDecisionResponse(
            requestId=request_id, decision=confirmed, resolved=True
        )

    # ------------------------------------------------------------------ vision
    #
    # The camera: one still, one clip, and a watch that holds the device open while it runs. This
    # block is the *only* HTTP surface the camera has — there is no SSE event and no chat chip
    # (GR-027): the shell learns whether the camera is busy by polling ``GET /vision/status`` once
    # a second and swapping the tray icon, which is why that route must answer 200 with
    # ``cameraActive: false`` even while the switch is off. "Off" is a state; a failed poll is not.
    #
    # Every route that opens the device runs in a worker thread: a DirectShow open plus a 5 s clip
    # is blocking work, and holding the event loop would starve SSE, chat and voice at once. The
    # switch inside the service is the only gate — no capability, no confirmation, no audit row —
    # and every refusal is a 200 with ``available: false`` and the reason, exactly like ``/memory``.

    @app.post("/vision/capture", tags=["vision"])
    async def vision_capture() -> VisionCaptureResponse:
        """One still as base64 JPEG; the camera is released before this returns."""
        frame: Frame = await asyncio.to_thread(webcam_service.capture)
        return VisionCaptureResponse(
            available=frame.available,
            detail=frame.detail,
            image=frame.encoded(),
            width=frame.width,
            height=frame.height,
            capturedAt=frame.captured_at,
        )

    @app.post("/vision/clip", tags=["vision"])
    async def vision_clip() -> VisionClipResponse:
        """Record the plan's 5 s clip under the data home and answer its absolute path."""
        clip: Clip = await asyncio.to_thread(webcam_service.clip)
        return VisionClipResponse(
            available=clip.available,
            detail=clip.detail,
            path=str(clip.path) if clip.path is not None else None,
            durationSeconds=clip.duration_seconds,
            frames=clip.frames,
            width=clip.width,
            height=clip.height,
            capturedAt=clip.captured_at,
        )

    @app.post("/vision/watch", tags=["vision"])
    async def vision_watch() -> VisionStatusResponse:
        """Start the watch: one capture held open and read at ~1.5 fps.

        A second call while one runs answers the current state instead of opening a second capture
        (a webcam is exclusive), so a double click cannot put two readers on the device.
        """
        state: WatchState = await asyncio.to_thread(webcam_service.start_watch)
        return _vision_status_model(state)

    @app.post("/vision/watch/stop", tags=["vision"])
    async def vision_watch_stop() -> VisionStatusResponse:
        """Stop the watch and wait for the camera to be released before answering."""
        state: WatchState = await asyncio.to_thread(webcam_service.stop_watch)
        return _vision_status_model(state)

    @app.get("/vision/status", tags=["vision"])
    async def vision_status() -> VisionStatusResponse:
        """Whether the camera is in use. Never opens it — the tray polls this once a second.

        Deliberately not ``to_thread``: this reads two integers behind a lock and the settings
        document, so it is microseconds, and the poll must stay cheap for the whole app's life.
        """
        return _vision_status_model(webcam_service.status())

    # ------------------------------------------------------------------ diagnostics
    #
    # SP-8 node 5.2. Two routes, two shapes, two explicit actions:
    #
    # * ``GET /diagnostics`` is the one document the Diagnostics tab draws and "Copy diagnostics"
    #   exports. It runs the GPU probe on purpose — a live number, not a cached one — in a worker
    #   thread, because the probe may spend its whole 2 s timeout; nothing else here blocks.
    # * ``POST /diagnostics/endpoint`` is separate because it is the only route that touches the
    #   network. Keeping it out of the GET is what lets the tab reload the first one freely without
    #   turning a page load into a request to opencode-go.

    @app.get("/diagnostics", tags=["system"])
    async def diagnostics_report() -> DiagnosticsResponse:
        """Identity, the four subsystems, the GPU, the last endpoint check and the error ring."""
        settings = settings_provider()
        gpu = await asyncio.to_thread(diagnostics_service.gpu)
        memory_report = await asyncio.to_thread(_diagnostics_memory, memory_service)
        return DiagnosticsResponse(
            sidecar=DiagnosticsSidecar(
                version=diagnostics_service.version,
                pid=diagnostics_service.pid,
                port=diagnostics_service.port,
            ),
            voice=_diagnostics_voice(voice_runtime),
            memory=memory_report,
            control=_diagnostics_control(control_service),
            vision=_diagnostics_vision(webcam_service, settings),
            models=HealthModels(
                chat=settings.models.chat,
                vision=settings.models.vision,
                utility=settings.models.utility,
            ),
            gpu=_diagnostics_gpu(gpu),
            endpoint=_diagnostics_endpoint(diagnostics_service.endpoint),
            errors=[
                DiagnosticsError(at=record.at, level=record.level, logger=record.logger,
                                 message=record.message)
                for record in diagnostics_service.errors()
            ],
        )

    @app.post("/diagnostics/endpoint", tags=["system"])
    async def diagnostics_check_endpoint() -> DiagnosticsEndpointResponse:
        """Make exactly one ``GET .../v1/models`` and report the HTTP status it answered.

        One request per POST, no retry and no fallback URL. ``status`` is ``None`` only when no
        answer arrived at all (``state: "unreachable"``); a 401, a 404 or a 500 is an answer and is
        reported with its code, because "the gateway said 500" and "there is no network" send a
        person to two different places. The subscription key is never sent by this probe.
        """
        info = await asyncio.to_thread(diagnostics_service.check_endpoint)
        return _diagnostics_endpoint(info)

    return app


app = create_app()
