"""The voice runtime: lifecycle, settings reconciliation and the app-facing status.

The sidecar must print its port line and answer ``/health`` within a couple of seconds, so
nothing here runs at import time. :meth:`VoiceRuntime.start` only schedules a supervisor task;
that task *re-reads* ``settings.json`` on every tick (never a cached copy, matching
:mod:`allice_core.config`), and only when ``voice.enabled`` is true does it load models — in a
worker thread, after the handshake, announcing ``backend.status`` ``loading`` → ``ready`` or
``error``.

Every change the Voice tab can make is picked up by the same reconcile pass, so nothing needs a
restart:

* ``enabled`` toggles the whole pipeline (capture, models, loop task);
* ``inputDevice`` reopens the microphone without a restart (``None`` = the system default);
* ``outputDevice`` reopens the speakers on the next utterance;
* ``pushToTalk`` is the single mode switch: ``true`` = a turn starts only from the shell's
  trigger (hotkey, tray, ``POST /voice/listen``); ``false`` = open-mic, the VAD starts it;
* ``ttsVoice``/``ttsVoiceEn``/``ttsVoiceEs`` are read at the *start of each turn*
  (:class:`~allice_core.voice.speech.VoiceSpeechPipeline`), so a picker change is heard on the
  next sentence without touching the loop;
* ``hotkey`` is only *reported* here — the Tauri shell owns the registration, because the
  global binding has to exist without a WebView.

A failure is always soft: a missing model file or an unplugged microphone becomes a
``backend.status`` error with an actionable detail, the app keeps running, and the voice loop
simply stays out of the way. Recognition and synthesis fail independently — without Kokoro a
spoken turn still becomes a chat turn, its reply just is not read out.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias

from allice_core.config import SettingsProvider, VoiceSettings, load_settings
from allice_core.ipc.bus import EventBus
from allice_core.ipc.events import BACKEND_STATUS, BackendStatus
from allice_core.voice.assets import (
    DEFAULT_STT_MODEL_SIZE,
    VoiceAssets,
    discover_assets,
    downloaded_stt_sizes,
    resolve_stt_model_size,
    stt_model_dir,
)
from allice_core.voice.audio import DEFAULT_BUFFER_FRAMES, FrameBuffer
from allice_core.voice.capture import (
    DeviceBackend,
    DeviceList,
    MicCapture,
    SourceFactory,
    default_source_factory,
    enumerate_devices,
    split_frames,
)
from allice_core.voice.latency import LATENCY_TURNS_DEFAULT, LatencyRecorder, LatencyStats
from allice_core.voice.loop import (
    FrameProcessor,
    SpeechPipeline,
    VoiceEvent,
    VoiceLoop,
    VoiceState,
)
from allice_core.voice.speech import (
    Player,
    SilentPlayer,
    TurnFailed,
    TurnRunner,
    VoiceSpeechPipeline,
)
from allice_core.voice.stt import (
    PREFETCH_COMMAND,
    WhisperStt,
    load_whisper,
    register_cuda_libraries,
)
from allice_core.voice.tts import (
    KOKORO_SAMPLE_RATE,
    KokoroTts,
    PlaybackSink,
    SoundDeviceSink,
    SpeechPlayer,
    VoiceChoice,
    VoiceGroup,
    load_kokoro,
    resolve_voice,
)
from allice_core.voice.vad import SileroVad, StreamingVad

__all__ = [
    "LoadedModels",
    "ModelLoader",
    "TriggerMode",
    "VoiceCatalog",
    "VoiceMode",
    "VoiceRuntime",
    "VoiceStatus",
    "VoiceUnavailable",
    "load_models",
]

logger = logging.getLogger(__name__)

VoiceMode: TypeAlias = Literal["disabled", "loading", "ready", "error"]

#: How a turn starts, as ``GET /voice/status`` reports it (derived from ``voice.pushToTalk``).
TriggerMode: TypeAlias = Literal["push-to-talk", "open-mic"]

#: Settings re-read cadence. 1 s is cheap (one small JSON read) and fast enough that a picker
#: change is heard immediately.
DEFAULT_TICK_SECONDS: Final = 1.0

#: After a failed device open, wait this long before hammering the driver again.
CAPTURE_RETRY_SECONDS: Final = 15.0

#: Pause between re-opening a stalled microphone (see ``CAPTURE_STALL_SECONDS``). On macOS a
#: stream on a device that is also the speaker can die when the output stream opens; once the
#: output is up, re-opening the input works, so a stall is first treated as recoverable.
CAPTURE_STALL_RESTART_SECONDS: Final = 5.0

#: How many 32 ms frames the processor drains at a time.
#:
#: One, deliberately (node 5.4): a batch of 8 puts up to 224 ms between a frame arriving in the
#: ring buffer and the VAD scoring it, which lands directly on ``eou_ms`` and on the barge-in path.
#: The thread still yields when the buffer is empty (:data:`PROCESSOR_IDLE_SECONDS`), so this costs
#: a wake-up per frame, not a busy loop.
PROCESSOR_BATCH_FRAMES: Final = 1

#: Idle wait of the processor thread when the buffer is empty.
PROCESSOR_IDLE_SECONDS: Final = 0.005


class VoiceUnavailable(RuntimeError):
    """A voice action was requested while the pipeline is not running."""


@dataclass(frozen=True, slots=True)
class LoadedModels:
    """Everything the loop needs from disk, loaded once and reloaded only if assets change.

    ``stt`` and ``tts`` are optional on purpose: recognition and synthesis are the parts that can
    be absent (no download yet, a CUDA stack that will not start, a corrupt ONNX graph) without
    taking speech detection down with it. When one is ``None``, its ``*_error`` says why, in
    words a user can act on.
    """

    assets: VoiceAssets
    vad: SileroVad
    stt: WhisperStt | None = None
    stt_error: str | None = None
    tts: KokoroTts | None = None
    tts_error: str | None = None


#: Builds :class:`LoadedModels`; injected in tests so no ONNX file is ever opened.
ModelLoader: TypeAlias = Callable[[VoiceAssets], LoadedModels]


def load_models(assets: VoiceAssets) -> LoadedModels:
    """Load the Silero VAD graph (CPU), whisper (GPU) and Kokoro (GPU when available, else CPU).

    For the VAD a raise is right: without speech detection there is no loop. For whisper and
    Kokoro a *returned* error is right: the app must stay usable with triggers and VAD intact, and
    the runtime turns ``stt_error``/``tts_error`` into a ``backend.status`` error.
    """
    if not assets.complete:
        raise FileNotFoundError(f"voice models are missing: {', '.join(assets.missing)}")
    vad_path = assets.vad
    if vad_path is None:
        raise FileNotFoundError("voice models are incomplete")
    vad = SileroVad(vad_path)

    stt: WhisperStt | None = None
    stt_error: str | None = None
    if assets.stt is None:
        expected = stt_model_dir(assets.stt_model)
        stt_error = (
            f"whisper {assets.stt_model} is not downloaded ({expected} has no weights): "
            f"run `{PREFETCH_COMMAND} --kind stt --model {assets.stt_model}`"
        )
        logger.warning(stt_error)
    else:
        try:
            stt = load_whisper(assets.stt, model_size=assets.stt_model)
        except Exception as exc:
            stt_error = f"speech recognition could not start: {exc}"
            logger.warning(stt_error)

    tts: KokoroTts | None = None
    tts_error: str | None = None
    if assets.tts is None:
        tts_error = (
            "speech synthesis is not installed (the kokoro graph is missing): "
            f"run `{PREFETCH_COMMAND} --kind tts`"
        )
        logger.warning(tts_error)
    else:
        # ONNX Runtime's CUDA execution provider loads cudart/cuBLAS/cuDNN/cuFFT/cuRAND by name on
        # the first session it builds. ctranslate2 only needed the first three, so the registry
        # used to be installed by ``load_whisper`` alone — which would leave the Kokoro session
        # falling back to the CPU whenever whisper was unavailable. Register before either.
        register_cuda_libraries()
        try:
            tts = load_kokoro(assets.tts)
        except Exception as exc:
            tts_error = f"speech synthesis could not start: {exc}"
            logger.warning(tts_error)

    return LoadedModels(
        assets=assets,
        vad=vad,
        stt=stt,
        stt_error=stt_error,
        tts=tts,
        tts_error=tts_error,
    )


@dataclass(frozen=True, slots=True)
class VoiceCatalog:
    """``GET /voice/voices``: the picker options, grouped by language.

    ``default`` is the configured ``voice.ttsVoice`` exactly as persisted, so a stale id stays
    visible (and selectable) in the tab instead of being silently replaced; ``english`` and
    ``spanish`` are the *effective* ids for those languages, with the fallback chain applied.
    """

    available: bool
    groups: tuple[VoiceGroup, ...]
    default: str
    english: str
    spanish: str
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class VoiceStatus:
    """Everything ``GET /voice/status`` reports, read fresh from the settings document."""

    enabled: bool
    mode: VoiceMode
    state: VoiceState
    detail: str | None
    push_to_talk: bool
    hotkey: str
    trigger_mode: TriggerMode
    vad_ready: bool
    stt_ready: bool
    stt_model: str
    stt_device: str | None
    stt_compute_type: str | None
    capture_running: bool
    capture_device: str | None
    captured_frames: int
    dropped_frames: int
    assets_complete: bool
    tts_ready: bool
    tts_model: str
    tts_voices: int
    tts_voice: str
    tts_detail: str | None
    tts_playing: bool
    #: Set while the microphone is blocked (digital silence or no audio): what the user must do.
    microphone_hint: str | None = None
    #: What ``auto`` resolves to on this platform, and the whisper sizes already on disk.
    stt_default: str = DEFAULT_STT_MODEL_SIZE
    stt_downloaded: tuple[str, ...] = ()


class _AudioProcessor(threading.Thread):
    """Drains the ring buffer and runs VAD off the event loop."""

    def __init__(
        self,
        *,
        buffer: FrameBuffer,
        processor: FrameProcessor,
        emit: Callable[[VoiceEvent], None],
    ) -> None:
        super().__init__(name="allice-voice-processor", daemon=True)
        self._buffer = buffer
        self._processor = processor
        self._emit = emit
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            block = self._buffer.take(max_frames=PROCESSOR_BATCH_FRAMES)
            if block.size == 0:
                self._stop.wait(PROCESSOR_IDLE_SECONDS)
                continue
            try:
                for frame in split_frames(block):
                    for event in self._processor.process(frame):
                        self._emit(event)
            except Exception:  # pragma: no cover - a model failure must not kill the thread
                logger.exception("voice processor failed on an audio block")

    def stop(self, timeout: float = 2.0) -> None:
        self._stop.set()
        if self.is_alive():
            self.join(timeout)


def microphone_silence_hint(platform: str | None = None, *, stalled: bool = False) -> str:
    """What to do when the microphone delivers exact zeros (see ``DIGITAL_SILENCE_SECONDS``),
    or — ``stalled`` — no audio at all (see ``CAPTURE_STALL_SECONDS``)."""
    current: str = sys.platform if platform is None else platform
    symptom = (
        "no audio arrives from the microphone"
        if stalled
        else ("the microphone delivers only silence")
    )
    if current == "darwin":
        return (
            f"voice: {symptom} — macOS is probably blocking it. Allow "
            "Allice (or, under `tauri dev`, your terminal) in System Settings → Privacy & "
            "Security → Microphone, then restart Allice."
        )
    return (
        f"voice: {symptom} — check that it is not muted or disabled, "
        "and that apps may use it in the system privacy settings."
    )


class VoiceRuntime:
    """Owns capture, models and the loop task; the only object ``app.py`` wires."""

    def __init__(
        self,
        bus: EventBus,
        settings_provider: SettingsProvider = load_settings,
        *,
        assets_provider: Callable[[], VoiceAssets] | None = None,
        model_loader: ModelLoader = load_models,
        source_factory: SourceFactory = default_source_factory,
        device_backend: DeviceBackend | None = None,
        pipeline: SpeechPipeline | None = None,
        agent: TurnRunner | None = None,
        sink_factory: Callable[[str | None], PlaybackSink] = SoundDeviceSink,
        tick_seconds: float = DEFAULT_TICK_SECONDS,
        buffer_frames: int = DEFAULT_BUFFER_FRAMES,
        latency: LatencyRecorder | None = None,
    ) -> None:
        self._bus = bus
        self._settings_provider = settings_provider
        self._assets_provider = (
            assets_provider if assets_provider is not None else self._discover_assets
        )
        self._model_loader = model_loader
        self._source_factory = source_factory
        self._device_backend = device_backend
        self._pipeline = pipeline
        self._agent = agent
        self._sink_factory = sink_factory
        self._tick_seconds = tick_seconds
        # One recorder for the whole process: the loop opens/closes turns, the speak pipeline and
        # the player stamp the boundaries they own, and ``GET /voice/latency`` reads the window.
        self._latency: LatencyRecorder = latency if latency is not None else LatencyRecorder()

        self._mode: VoiceMode = "disabled"
        self._detail: str | None = None
        self._assets: VoiceAssets | None = None
        self._models: LoadedModels | None = None
        self._load_signature: tuple[str, ...] | None = None
        self._load_error: str | None = None
        # Recognition and synthesis can be absent while the rest of the loop works; kept apart
        # from ``_detail`` so the capture's "listening on ..." message cannot overwrite them.
        self._stt_error: str | None = None
        self._tts_error: str | None = None

        self._buffer = FrameBuffer(capacity_frames=buffer_frames)
        self._processor: FrameProcessor | None = None
        self._processor_thread: _AudioProcessor | None = None
        self._capture: MicCapture | None = None
        #: The current capture replaced a stalled one: keep the hint up until audio flows.
        self._restarted_after_stall = False
        self._capture_error: str | None = None
        self._capture_retry_at = 0.0

        self._loop_driver: VoiceLoop | None = None
        self._supervisor: asyncio.Task[None] | None = None
        self._stopping = False

        # One output device for the process: opening a stream per utterance would cost ~30 ms and
        # a gap on every sentence boundary.
        self._sink: PlaybackSink | None = None
        self._output_device: str | None = None
        #: Set once the output stream has been opened for this sink/device (see :meth:`_warm_sink`).
        self._sink_warm = False
        # The audio path owned by this runtime (``_pipeline`` is an injected override).
        self._speech: VoiceSpeechPipeline | None = None
        self._player: SpeechPlayer | None = None

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Schedule the supervisor. Returns immediately; models load in the background."""
        if self._supervisor is not None:
            return
        self._stopping = False
        self._supervisor = asyncio.create_task(self._supervise(), name="allice-voice-supervisor")

    async def stop(self) -> None:
        """Stop the supervisor, capture and the loop task. Safe to call twice."""
        self._stopping = True
        supervisor = self._supervisor
        self._supervisor = None
        if supervisor is not None:
            supervisor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await supervisor
        await self._stop_audio()
        await self._stop_loop()
        await self._stop_sink()

    async def _supervise(self) -> None:
        while not self._stopping:
            try:
                await self.reconcile()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - the supervisor must never die
                logger.exception("voice reconcile failed")
            await asyncio.sleep(self._tick_seconds)

    # ------------------------------------------------------------------ reconciliation

    async def reconcile(self, settings: VoiceSettings | None = None) -> None:
        """Re-read the settings document and apply it. Called every tick, and by tests."""
        current = settings if settings is not None else self._settings_provider().voice
        if not current.enabled:
            await self._stop_audio()
            await self._stop_loop()
            # The stream is pre-opened at boot (node 5.3), so disabling voice has to close it:
            # an app with voice off must not hold the speakers. Enabling again re-creates and
            # re-opens it on the next tick.
            await self._stop_sink()
            self._mode = "disabled"
            self._detail = None
            self._capture_error = None
            return

        await self._ensure_models()
        if self._models is None:
            return
        await self._ensure_loop(current)
        await self._ensure_capture(current)
        self._apply_settings(current)
        # After the settings have re-pointed the device, so the stream that is pre-opened is the
        # one the next turn will write to (see ``_warm_sink``).
        await self._warm_sink()
        # Last, so a missing model is what the status says: capture reports "listening", which
        # would otherwise hide the fact that speech cannot be understood or answered.
        await self._report_model_errors()

    async def _ensure_models(self) -> None:
        assets = self._assets_provider()
        self._assets = assets
        signature = assets.signature
        if self._models is not None and signature == self._load_signature:
            # The models survive a disable/enable cycle; so does their health.
            self._stt_error = self._models.stt_error
            self._tts_error = self._models.tts_error
            return
        if self._load_error is not None and signature == self._load_signature:
            # Same broken asset set: do not reload (or re-log) on every tick. Dropping the file
            # into place changes the signature and recovers without a restart.
            return

        if self._models is not None:
            # A different asset set (the model file was replaced): the running processor still
            # holds the old graph, so tear the audio path down and let this pass rebuild it.
            await self._stop_audio()
            await self._stop_loop()
            self._models = None

        await self._report("loading", "voice: loading the speech models (VAD + whisper + kokoro)")
        try:
            models = await asyncio.to_thread(self._model_loader, assets)
        except Exception as exc:
            self._load_signature = signature
            self._load_error = str(exc) or type(exc).__name__
            self._stt_error = None
            self._tts_error = None
            logger.warning("voice models unavailable: %s", self._load_error)
            await self._report("error", f"voice: {self._load_error}")
            return

        self._models = models
        self._load_signature = signature
        self._load_error = None
        self._stt_error = models.stt_error
        self._tts_error = models.tts_error
        detail = "voice: ready, speech detection loaded"
        if models.stt is not None:
            detail = f"{detail}; {models.stt.backend.detail}"
        if models.tts is not None:
            detail = f"{detail}; {models.tts.backend.detail}"
        await self._report("ready", detail)

    async def _ensure_loop(self, settings: VoiceSettings) -> None:
        if self._loop_driver is not None:
            return
        self._loop_driver = VoiceLoop(
            self._bus,
            pipeline=self._pipeline if self._pipeline is not None else self._build_pipeline(),
            open_mic=not settings.push_to_talk,
            latency=self._latency,
        )
        await self._loop_driver.start()

    def _build_pipeline(self) -> SpeechPipeline | None:
        """The real audio path when recognition is loaded; ``None`` keeps the honest stub.

        Synthesis is optional *inside* the pipeline (:class:`SilentPlayer`), so a missing Kokoro
        graph still lets a spoken question become a chat turn — it simply is not read out.
        """
        models = self._models
        if models is None or models.stt is None or self._agent is None:
            return None
        player: Player = (
            SpeechPlayer(
                self._bus,
                models.tts,
                self._ensure_sink(),
                latency=self._latency,
                on_playback=self._note_playback,
            )
            if models.tts is not None
            else SilentPlayer()
        )
        self._player = player if isinstance(player, SpeechPlayer) else None
        speech = VoiceSpeechPipeline(
            bus=self._bus,
            player=player,
            stt=models.stt,
            runner=self._agent,
            settings_provider=self._settings_provider,
            latency=self._latency,
        )
        self._speech = speech
        return speech

    def _note_playback(self, kind: str) -> None:
        """Forward a playback boundary from the player to the loop's echo guard (node 5.4).

        Bound in :meth:`_build_pipeline`, which runs *before* the loop exists, so the driver is
        looked up when the callback fires rather than captured. The callback runs on the event loop
        inside ``SpeechPlayer.speak``, which is why it needs no ``call_soon_threadsafe``.
        """
        driver = self._loop_driver
        if driver is not None:
            driver.note_playback(kind)

    def _ensure_sink(self, settings: VoiceSettings | None = None) -> PlaybackSink:
        """The process-wide output device, created once (the stream opens on the first utterance).

        Constructing a sink opens nothing — ``start`` does — so creating it with the loop is free
        and it makes a later device change a single rebind instead of a rebuild.
        """
        if self._sink is None:
            current = settings if settings is not None else self._settings_provider().voice
            self._output_device = current.output_device
            self._sink = self._sink_factory(self._output_device)
        return self._sink

    async def _stop_sink(self) -> None:
        sink = self._sink
        self._sink = None
        self._sink_warm = False
        if sink is not None:
            with contextlib.suppress(Exception):
                sink.close()

    async def _warm_sink(self) -> None:
        """Open the output stream once, at boot, instead of on the first utterance.

        Opening a WASAPI stream costs ~0.5 s on this machine, and it used to be paid *inside* the
        first turn's ``playback_start_ms``. Nothing is played here: the callback feeds silence
        until a chunk is queued, and :meth:`SoundDeviceSink.start` is a no-op when the stream is
        already open, so the first real turn only re-registers its level callback.

        Best effort by design: a machine with no speakers must still boot, and the failure will be
        reported by the turn that tries to speak. The flag records the *attempt* so a broken
        device is not re-opened on every one-second reconcile tick; it is cleared whenever the
        sink is closed or re-pointed at another device.

        Nothing is opened while there is nothing to speak with (no Kokoro graph): the speakers
        belong to the synthesis path, and a voice-less install must not hold an audio device.
        """
        models = self._models
        if self._sink_warm or models is None or models.tts is None:
            return
        self._sink_warm = True
        sink = self._ensure_sink()
        with contextlib.suppress(Exception):
            await asyncio.to_thread(sink.start, KOKORO_SAMPLE_RATE)

    async def _report_model_errors(self) -> None:
        """Surface a missing/broken model without stopping anything else."""
        if self._capture_error is not None:
            return
        problems = [error for error in (self._stt_error, self._tts_error) if error]
        if problems:
            await self._report("error", f"voice: {'; '.join(problems)}")

    async def _ensure_capture(self, settings: VoiceSettings) -> None:
        wanted = settings.input_device
        if (
            self._capture is not None
            and self._capture.running
            and self._capture.device == wanted
            and self._capture_error is None
            and not self._capture.stalled
        ):
            return
        if time.monotonic() < self._capture_retry_at:
            return

        stalled = self._capture is not None and self._capture.stalled
        if stalled:
            logger.warning("voice: no audio from %s; re-opening the microphone", wanted)
        await self._stop_audio()
        try:
            source = self._source_factory(wanted)
        except Exception as exc:
            # A missing device, a busy driver, a closed PortAudio stream: all of them are
            # reported and retried later; none of them may take the sidecar down.
            self._capture_error = str(exc) or type(exc).__name__
            self._capture_retry_at = time.monotonic() + CAPTURE_RETRY_SECONDS
            await self._report("error", f"voice: microphone unavailable ({self._capture_error})")
            return

        self._buffer.clear()
        self._buffer.reset_counters()
        self._capture_error = None
        self._capture_retry_at = (
            time.monotonic() + CAPTURE_STALL_RESTART_SECONDS if stalled else 0.0
        )
        self._restarted_after_stall = stalled
        self._capture = MicCapture(
            source=source,
            buffer=self._buffer,
            device=wanted,
            on_error=self._capture_failed,
        )
        self._start_processor()
        self._capture.start()
        await self._report(
            "ready",
            f"voice: listening on {wanted or 'the default microphone'}",
        )

    def _discover_assets(self) -> VoiceAssets:
        """The models on disk for the whisper size ``voice.stt`` currently names."""
        size = resolve_stt_model_size(self._settings_provider().voice.stt)
        return discover_assets(stt_model=size)

    def _start_processor(self) -> None:
        models = self._models
        if models is None:
            return
        self._processor = FrameProcessor(vad=StreamingVad(models.vad))
        self._processor_thread = _AudioProcessor(
            buffer=self._buffer,
            processor=self._processor,
            emit=self._emit_from_audio_thread,
        )
        self._processor_thread.start()

    def _apply_settings(self, settings: VoiceSettings) -> None:
        """Push the settings the loop and the device can honour without a restart.

        The trigger mode is a reducer flag; the output device is only re-resolved when it actually
        changed, because closing a PortAudio stream is audible in the worst case and pointless in
        every other one. Voice selection needs no push at all: the pipeline reads the document at
        the start of each turn.
        """
        driver = self._loop_driver
        if driver is not None:
            driver.set_open_mic(not settings.push_to_talk)
        self._ensure_sink(settings)
        if settings.output_device != self._output_device:
            self._output_device = settings.output_device
            sink = self._sink
            if sink is not None:
                with contextlib.suppress(Exception):
                    sink.select(settings.output_device)
                # ``select`` closes the stream when the device changed, so the next reconcile
                # tick pre-opens it again on the new device (a turn in between opens it itself).
                self._sink_warm = False

    def _capture_failed(self, message: str) -> None:
        """Capture thread error callback: remember it, report on the next tick."""
        self._capture_error = message
        self._capture_retry_at = time.monotonic() + CAPTURE_RETRY_SECONDS

    async def _stop_audio(self) -> None:
        capture = self._capture
        self._capture = None
        if capture is not None:
            # A stalled stream can hold its blocking read until the stream closes: off the loop.
            await asyncio.to_thread(capture.stop)
        thread = self._processor_thread
        self._processor_thread = None
        if thread is not None:
            thread.stop()
        self._processor = None

    async def _stop_loop(self) -> None:
        driver = self._loop_driver
        self._loop_driver = None
        if driver is not None:
            await driver.stop()
        speech = self._speech
        self._speech = None
        self._player = None
        if speech is not None:
            await speech.stop()

    async def _report(self, mode: VoiceMode, detail: str) -> None:
        """Publish a ``backend.status`` change, coalescing identical repeats."""
        if mode == self._mode and detail == self._detail:
            return
        self._mode = mode
        self._detail = detail
        state: Literal["loading", "ready", "error"] = (
            "error" if mode == "error" else ("loading" if mode == "loading" else "ready")
        )
        await self._bus.publish(BACKEND_STATUS, BackendStatus(state=state, detail=detail))

    # ------------------------------------------------------------------ app-facing API

    def _silence_hint(self) -> str | None:
        """The blocked-microphone explanation while the capture hears digital silence or nothing."""
        capture = self._capture
        if capture is None or not capture.running:
            return None
        if capture.stalled or (self._restarted_after_stall and capture.frames_captured <= 1):
            return microphone_silence_hint(stalled=True)
        if capture.digital_silence:
            return microphone_silence_hint()
        return None

    def status(self) -> VoiceStatus:
        """Snapshot for ``GET /voice/status`` (settings re-read, never cached)."""
        settings = self._settings_provider().voice
        driver = self._loop_driver
        capture = self._capture
        assets = self._assets if self._assets is not None else self._assets_provider()
        models = self._models
        stt = models.stt if models is not None else None
        backend = stt.backend if stt is not None else None
        tts = models.tts if models is not None else None
        tts_backend = tts.backend if tts is not None else None
        player = self._player
        hint = self._silence_hint()
        return VoiceStatus(
            enabled=settings.enabled,
            mode=self._mode,
            state=driver.state if driver is not None else "idle",
            detail=self._capture_error or hint or self._detail,
            microphone_hint=hint,
            stt_downloaded=downloaded_stt_sizes(),
            push_to_talk=settings.push_to_talk,
            hotkey=settings.hotkey,
            trigger_mode="push-to-talk" if settings.push_to_talk else "open-mic",
            vad_ready=models is not None,
            stt_ready=stt is not None,
            stt_model=backend.model if backend is not None else assets.stt_model,
            stt_device=backend.device if backend is not None else None,
            stt_compute_type=backend.compute_type if backend is not None else None,
            capture_running=capture.running if capture is not None else False,
            capture_device=capture.device if capture is not None else None,
            captured_frames=capture.frames_captured if capture is not None else 0,
            dropped_frames=self._buffer.dropped_frames,
            assets_complete=assets.complete and assets.stt_present and assets.tts_present,
            tts_ready=tts is not None,
            tts_model=tts_backend.model if tts_backend is not None else "",
            tts_voices=tts_backend.voices if tts_backend is not None else 0,
            tts_voice=self._effective_voice(settings, tts),
            tts_detail=tts_backend.detail if tts_backend is not None else self._tts_error,
            tts_playing=player.playing if player is not None else False,
        )

    def _effective_voice(self, settings: VoiceSettings, tts: KokoroTts | None) -> str:
        """The voice the next turn will use, with the settings' fallback chain applied."""
        available = tts.voices if tts is not None else ()
        return resolve_voice(
            default=settings.tts_voice,
            english=settings.tts_voice_en,
            spanish=settings.tts_voice_es,
            available=available,
        ).voice

    def voices(self) -> VoiceCatalog:
        """The picker's options: the model's own voice list, grouped by language."""
        models = self._models
        tts = models.tts if models is not None else None
        settings = self._settings_provider().voice
        if tts is None:
            return VoiceCatalog(
                available=False,
                groups=(),
                default=settings.tts_voice,
                english=settings.tts_voice_en or settings.tts_voice,
                spanish=settings.tts_voice_es or settings.tts_voice,
                detail=self._tts_error or "speech synthesis is not loaded",
            )
        available = tts.voices
        english = resolve_voice(
            default=settings.tts_voice,
            english=settings.tts_voice_en,
            spoken_language="en",
            available=available,
        ).voice
        spanish = resolve_voice(
            default=settings.tts_voice,
            spanish=settings.tts_voice_es,
            spoken_language="es",
            available=available,
        ).voice
        return VoiceCatalog(
            available=True,
            groups=tts.groups(),
            default=settings.tts_voice,
            english=english,
            spanish=spanish,
        )

    async def preview(self, voice: str | None = None) -> VoiceChoice:
        """Speak a short sample through the configured (or requested) voice."""
        speech = self._speech
        if speech is None or self._models is None or self._models.tts is None:
            raise VoiceUnavailable(
                "speech synthesis is not loaded; run `uv run python -m "
                "allice_core.voice.prefetch --kind tts`"
            )
        try:
            return await speech.preview(voice)
        except TurnFailed as exc:
            raise VoiceUnavailable(str(exc)) from exc

    def devices(self) -> DeviceList:
        """Audio devices for the Settings pickers."""
        return enumerate_devices(self._device_backend)

    def latency(self, limit: int = LATENCY_TURNS_DEFAULT) -> LatencyStats:
        """The rolling per-turn latency window (``GET /voice/latency``).

        Available even before the first turn (an empty, well-formed series) and while voice is
        disabled, so a diagnostics surface never has to special-case "nothing yet".
        """
        return self._latency.stats(limit=limit)

    async def request_listen(self) -> VoiceState:
        """Manual trigger (hotkey, tray, ``POST /voice/listen``): start listening now."""
        driver = self._loop_driver
        if driver is None:
            raise VoiceUnavailable("voice is not running; enable it in Settings first")
        await driver.dispatch(VoiceEvent(kind="manual_listen"))
        return driver.state

    async def request_cancel(self) -> VoiceState:
        """Drop the turn in flight and return to ``idle`` (tray toggle, ``POST /voice/cancel``)."""
        driver = self._loop_driver
        if driver is None:
            raise VoiceUnavailable("voice is not running; enable it in Settings first")
        await driver.dispatch(VoiceEvent(kind="cancel"))
        return driver.state

    def _emit_from_audio_thread(self, event: VoiceEvent) -> None:
        driver = self._loop_driver
        if driver is not None:
            driver.submit_threadsafe(event)
