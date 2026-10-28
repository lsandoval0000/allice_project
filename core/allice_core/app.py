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
from datetime import UTC, datetime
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
    routing_model_provider,
)
from allice_core.config import Settings, SettingsProvider, load_settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import (
    BACKEND_STATUS,
    BackendState,
    BackendStatus,
    LatencyStatus,
)
from allice_core.ipc.sse import event_stream
from allice_core.llm import keys
from allice_core.llm.catalog_fetch import CatalogFetchError, fetch_catalog
from allice_core.llm.providers import PROVIDERS, ProviderId, ProviderKind
from allice_core.voice.capture import AudioDevice, DeviceList
from allice_core.voice.latency import (
    LATENCY_METRICS,
    LATENCY_TURNS_DEFAULT,
    LATENCY_TURNS_MAX,
    LatencyStats,
    MetricStats,
    TurnLatency,
)
from allice_core.voice.runtime import (
    VoiceCatalog,
    VoiceRuntime,
    VoiceStatus,
    VoiceUnavailable,
)

__all__ = [
    "ALLOWED_ORIGINS",
    "AudioDeviceModel",
    "AudioDevicesResponse",
    "ChatAccepted",
    "ChatRequest",
    "HealthResponse",
    "LatencyMetricModel",
    "LatencyTurnModel",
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


class ProviderStatusModel(BaseModel):
    """One provider as the Settings window sees it. Never carries a key, not even a prefix."""

    id: ProviderId
    label: str
    kind: ProviderKind
    enabled: bool
    needsKey: bool
    configured: bool
    keySource: keys.KeySource | None
    baseUrl: str


class ProvidersResponse(BaseModel):
    providers: list[ProviderStatusModel]


class ProviderModelModel(BaseModel):
    id: str
    modality: str


class ProviderModelsResponse(BaseModel):
    models: list[ProviderModelModel]
    fetchedAt: str


class ProviderTestResponse(BaseModel):
    ok: bool
    detail: str


class ProviderKeyRequest(BaseModel):
    # No length constraints here on purpose: a pydantic 422 echoes the rejected input, which
    # would send the key back. ``keys.set_key`` validates it and its errors never quote it.
    key: str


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
    microphoneHint: str | None = None
    sttDefault: str = ""
    sttDownloaded: list[str] = Field(default_factory=list)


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
        microphoneHint=status.microphone_hint,
        sttDefault=status.stt_default,
        sttDownloaded=list(status.stt_downloaded),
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


# How often the core re-derives ``backend.status`` (settings and keychain change outside it).
STATUS_POLL_SECONDS: Final = 2.0


def _status_snapshot(settings: Settings) -> tuple[BackendState, str]:
    """The ``backend.status`` a fresh subscriber receives immediately.

    Only the chat slot's provider decides it: a missing key for a provider nobody selected is
    not an error worth a header notice.
    """
    provider = settings.models.providers.chat
    spec = PROVIDERS[provider]
    if not spec.needs_key or keys.key_source(provider) is not None:
        return "ready", f"allice-core {__version__}"
    return (
        "error",
        f"{spec.key_env} is not set: chat is unavailable until the {spec.label} key is configured.",
    )


def _provider_status(settings: Settings, provider: ProviderId) -> ProviderStatusModel:
    spec = PROVIDERS[provider]
    if provider == "opencode":
        # opencode-go predates the switch: it is on whenever no other provider replaced it.
        enabled, base_url = True, settings.opencode.base_url
    else:
        section = getattr(settings.providers, provider)
        enabled, base_url = section.enabled, section.base_url
    source = keys.key_source(provider)
    return ProviderStatusModel(
        id=provider,
        label=spec.label,
        kind=spec.kind,
        enabled=enabled,
        needsKey=spec.needs_key,
        configured=not spec.needs_key or source is not None,
        keySource=source,
        baseUrl=base_url or spec.default_base_url,
    )


def create_app(
    *,
    settings_provider: SettingsProvider = load_settings,
    model_provider: ModelProvider | None = None,
    bus: EventBus | None = None,
    voice: VoiceRuntime | None = None,
    enable_voice: bool = True,
    status_poll_seconds: float | None = STATUS_POLL_SECONDS,
) -> FastAPI:
    """Build the sidecar ASGI application.

    Kept as a factory so tests (and the Rust supervisor) can build an app without relying on
    module-level state, and so every collaborator can be replaced by a fake.

    ``voice`` is the whole audio pipeline; ``enable_voice=False`` leaves it out entirely (the
    unit tests of the HTTP/chat surface do not want a supervisor task). The default runtime
    loads nothing at construction, and only starts loading if ``voice.enabled`` is set in the
    settings document.

    ``status_poll_seconds`` paces the ``backend.status`` watcher: the settings document and the
    keychain change outside the core (the Settings window writes the file directly), so the
    status is re-derived on that interval and published only when it changes. ``None`` disables
    the watcher (tests that assert exact event sequences).
    """
    event_bus = bus if bus is not None else EventBus()
    provider = (
        model_provider if model_provider is not None else routing_model_provider(settings_provider)
    )
    agent = ChatAgent(event_bus, model_provider=provider)
    if voice is not None:
        voice_runtime: VoiceRuntime | None = voice
    elif enable_voice:
        voice_runtime = VoiceRuntime(event_bus, settings_provider, agent=agent)
    else:
        voice_runtime = None
    turns: set[asyncio.Task[None]] = set()
    last_status: list[tuple[BackendState, str]] = []

    async def _publish_status_if_changed() -> None:
        snapshot = _status_snapshot(settings_provider())
        if last_status and last_status[-1] == snapshot:
            return
        last_status[:] = [snapshot]
        state, detail = snapshot
        await event_bus.publish(BACKEND_STATUS, BackendStatus(state=state, detail=detail))

    async def _watch_status(interval: float) -> None:
        while True:
            try:
                await _publish_status_if_changed()
            except Exception as error:  # a bad read must not kill the watcher
                logger.warning("backend status refresh failed: %s", keys.redact(str(error)))
            await asyncio.sleep(interval)

    def _turn_finished(task: asyncio.Task[None]) -> None:
        turns.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            # run_turn() reports failures as events; this only fires on a bug in that contract.
            logger.error("chat turn task crashed: %s", error)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "allice-core %s starting (%d subscribers)", __version__, event_bus.subscriber_count
        )
        if voice_runtime is not None:
            await voice_runtime.start()
        watcher = (
            asyncio.create_task(_watch_status(status_poll_seconds), name="backend-status-watch")
            if status_poll_seconds is not None
            else None
        )
        try:
            yield
        finally:
            if watcher is not None:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            if voice_runtime is not None:
                await voice_runtime.stop()
            pending = tuple(turns)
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
        # PUT/DELETE are the provider key routes; the origin allow-list is unchanged.
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Content-Type"],
        # Never combined with a wildcard origin, and the sidecar has no cookies/session.
        allow_credentials=False,
        max_age=600,
    )
    # Exposed so shutdown and tests can await in-flight turns.
    app.state.pending_turns = turns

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
        state, detail = _status_snapshot(settings_provider())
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
        """Accept a turn and return its id; the reply is streamed on ``/events``."""
        turn_id = uuid.uuid4().hex
        task = asyncio.create_task(
            agent.run_turn(turn_id, request.message, request.history),
            name=f"chat-turn-{turn_id}",
        )
        turns.add(task)
        task.add_done_callback(_turn_finished)
        return ChatAccepted(turnId=turn_id)

    async def _republish_status() -> None:
        state, detail = _status_snapshot(settings_provider())
        last_status[:] = [(state, detail)]
        await event_bus.publish(BACKEND_STATUS, BackendStatus(state=state, detail=detail))

    def _known_provider(provider: str) -> ProviderId:
        if provider not in PROVIDERS:
            raise HTTPException(status_code=404, detail=f"unknown provider {provider!r}")
        return provider  # type: ignore[return-value]  # membership checked above

    @app.get("/providers", tags=["providers"])
    async def providers() -> ProvidersResponse:
        """Every provider with its key status (``configured``/``keySource``), never the key."""
        settings = settings_provider()
        return ProvidersResponse(
            providers=[_provider_status(settings, provider) for provider in PROVIDERS]
        )

    @app.put("/providers/{provider}/key", tags=["providers"])
    async def set_provider_key(provider: str, request: ProviderKeyRequest) -> ProviderStatusModel:
        """Store a key in the system keychain. Write-only: no route ever returns it."""
        known = _known_provider(provider)
        try:
            keys.set_key(known, request.key)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except keys.KeychainUnavailableError as exc:
            raise HTTPException(status_code=503, detail=keys.redact(str(exc))) from exc
        await _republish_status()
        return _provider_status(settings_provider(), known)

    @app.delete("/providers/{provider}/key", tags=["providers"])
    async def delete_provider_key(provider: str) -> ProviderStatusModel:
        """Forget the stored key. An environment variable, if set, still applies."""
        known = _known_provider(provider)
        keys.delete_key(known)
        await _republish_status()
        return _provider_status(settings_provider(), known)

    @app.get("/providers/{provider}/models", tags=["providers"])
    async def provider_models(provider: str) -> ProviderModelsResponse:
        """The provider's model list, for the Settings window to store as its catalog."""
        known = _known_provider(provider)
        try:
            models = await fetch_catalog(known, settings_provider())
        except CatalogFetchError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail) from exc
        return ProviderModelsResponse(
            models=[ProviderModelModel(id=m.id, modality=m.modality) for m in models],
            fetchedAt=datetime.now(UTC).isoformat(timespec="seconds"),
        )

    @app.post("/providers/{provider}/test", tags=["providers"])
    async def provider_test(provider: str) -> ProviderTestResponse:
        """Cheapest real check (a model listing). A diagnostic: always 200, never a 5xx."""
        known = _known_provider(provider)
        try:
            models = await fetch_catalog(known, settings_provider())
        except CatalogFetchError as exc:
            return ProviderTestResponse(ok=False, detail=exc.detail)
        return ProviderTestResponse(
            ok=True, detail=f"{PROVIDERS[known].label} answered with {len(models)} models."
        )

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

    return app


app = create_app()
