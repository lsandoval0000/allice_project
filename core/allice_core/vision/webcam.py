"""On-demand webcam capture for the ``vision`` model slot (SP-7 node 5.1).

Three ways to see through the camera, each one strictly on demand and each one behind
``permissions.webcam``:

* :meth:`WebcamService.capture` — one JPEG frame, handed back as bytes; the device is released
  before the method returns, so the answer can never outlive the capture;
* :meth:`WebcamService.clip` — a short silent video written under the data home
  (``<data home>/clips``), its path returned;
* :meth:`WebcamService.start_watch` / :meth:`WebcamService.stop_watch` — **one** capture held open
  and read at ~1.5 fps, so ``GET /vision/status`` can report ``cameraActive``/``frames`` while it
  runs. The tray icon polls that route once a second; there is deliberately no SSE event and no
  chat chip for the camera (GR-027).

Four rules shape the module:

* **The switch is read per capture and per frame** — never at boot. ``permissions.webcam`` is the
  only gate here: there is no capability, no confirmation and no audit row, because the camera is
  the person's own device and that switch *is* their answer. With it off every entry point answers
  ``available: false`` with the same sentence, and a running watch notices on its next frame.
  ``cameraActive`` is the device's truth rather than the switch's, so a still or a clip already
  holding the camera stays reported as active — while ``available`` stays false — until its release
  completes: an icon that said "off" over a lit LED would be the one lie this indicator can tell.
* **OpenCV is imported lazily — then warmed in the background.** Importing this module must stay
  cheap and must not fail on a machine where ``cv2`` is missing or its DLLs are broken, so the
  import lives inside :func:`_opencv`, never at module import. ``create_app`` then hands that one
  import to :class:`OpenCvWarmup`, which performs it on a daemon thread: the first still after a
  fresh sidecar used to pay 178-180 ms for it *inside* its own second, and warming it at start-up
  takes that cost off the capture without opening anything. A missing library stays an answer
  (``available: false``), and a failing warm-up is one log line, not a crash or a retry loop.
* **``cv2`` never runs on the event loop.** Every public method here is one blocking OpenCV
  session; the routes call them through ``asyncio.to_thread``. Holding the loop for a 5 s clip
  would starve SSE, chat and voice at once.
* **Windows wants ``cv2.CAP_DSHOW``.** The Media Foundation backend spends seconds initialising a
  webcam, which is enough to miss the sub-second still the plan promises; DirectShow is far
  cheaper. Its first frames are often black, hence the warm-up discards — but a discard is only
  worth its time if there is time to spare, so the warm-up is bounded by an elapsed-time budget as
  well as by a frame count, and a spent budget encodes the frame already in hand.

Privacy: a still is returned in the response and never written to disk. A clip is written because
the caller asked for a file. Nothing here keeps a frame after the answer, and ``release()`` runs
in a ``finally`` on every path — a camera light left on would be the worst failure this module
can produce.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from allice_core.config import SettingsProvider
from allice_core.paths import clips_dir

__all__ = [
    "CAMERA_INDEX",
    "CLIP_SECONDS",
    "DEFAULT_OPENCV_WARMUP",
    "JPEG_QUALITY",
    "WARMUP_BUDGET_SECONDS",
    "WARMUP_FRAMES",
    "WARMUP_THREAD_NAME",
    "WATCH_FPS",
    "WEB_CAM_OFF_DETAIL",
    "Clip",
    "Frame",
    "OpenCvWarmup",
    "WatchState",
    "WebcamService",
]

logger = logging.getLogger(__name__)

#: The camera OpenCV is asked for. ``0`` is the system default; a second camera is a later idea.
CAMERA_INDEX: Final = 0

#: How long ``POST /vision/clip`` records. The plan's five seconds, in one named place.
CLIP_SECONDS: Final = 5.0

#: JPEG quality for a still: 85 keeps a 1280x720 frame near 120 KB, small enough for a vision turn.
JPEG_QUALITY: Final = 85

#: Frames thrown away before the one that is kept, at most: DirectShow's first frames are often
#: black while the graph settles. A *secondary* bound — the time budget below is the one that
#: decides, because frames cost seconds on a device whose first read blocks.
WARMUP_FRAMES: Final = 5

#: How long the warm-up may keep reading, in seconds, timed from **before** the device is opened.
#: One still has one second (the plan's clause), and on the reference machine the DirectShow open
#: alone takes 0.43-0.54 s and the release another 0.26 s, so a warm-up that ignored the open would
#: spend the budget twice. A quarter of a second is enough for a graph that really starts black, and
#: when it is gone the frame already in hand is encoded: a dark photo beats a late or refused one.
WARMUP_BUDGET_SECONDS: Final = 0.25

#: A frame whose mean luminance is below this counts as one of those black warm-up frames.
DARK_FRAME_MEAN: Final = 8.0

#: How often a watch reads a frame. 1.5 fps is the middle of the plan's 1-2 fps band.
WATCH_FPS: Final = 1.5

#: Frame rate written into a clip when the camera does not report a sane one.
CLIP_FPS_FALLBACK: Final = 20.0

#: How long ``stop_watch`` waits for the worker to reach its ``finally`` (one frame plus slack).
WATCH_STOP_TIMEOUT: Final = 5.0

#: Name of the watch worker: a thread dump should say what it is.
WATCH_THREAD_NAME: Final = "allice-webcam-watch"

#: Name of the background OpenCV warm-up thread: a thread dump or a traceback should say what it is.
WARMUP_THREAD_NAME: Final = "allice-webcam-warmup"

#: The one sentence every entry point answers while the switch is off.
WEB_CAM_OFF_DETAIL: Final = "the webcam is switched off in Settings"

_CLOSED_DETAIL: Final = "the webcam is unavailable because the sidecar is shutting down"
_UNREADABLE_SWITCH_DETAIL: Final = (
    "the webcam permission could not be read, so the camera stays closed: {error}"
)
_NO_CAMERA_DETAIL: Final = "no camera is available: OpenCV could not open the default device"
_NO_FRAME_DETAIL: Final = "the camera did not deliver a frame"
_UNREADABLE_FRAME_DETAIL: Final = "the camera delivered a frame without a usable image"
_ENCODE_DETAIL: Final = "the camera frame could not be encoded as a JPEG"
_NO_WRITER_DETAIL: Final = (
    "the clip could not be recorded: neither an MP4 nor an MJPEG writer accepted the stream"
)

#: Codecs tried in order. ``mp4v``/``.mp4`` plays everywhere; ``MJPG``/``.avi`` is the fallback for
#: an OpenCV build whose FFmpeg cannot write MPEG-4 part 2 (some minimal wheels cannot).
_CLIP_CODECS: Final[tuple[tuple[str, str], ...]] = (("mp4v", ".mp4"), ("MJPG", ".avi"))


class WebcamUnavailable(RuntimeError):
    """OpenCV is missing or unusable. Raised inside; every public method answers it as data."""


@dataclass(frozen=True, slots=True)
class Frame:
    """One still: the JPEG bytes and the facts a caller needs to draw or send it.

    ``available`` is ``False`` for every refusal and every device failure, with ``detail`` saying
    which; ``jpeg`` is then ``None`` and ``width``/``height`` are ``0``.
    """

    available: bool
    detail: str | None = None
    jpeg: bytes | None = None
    width: int = 0
    height: int = 0
    captured_at: str | None = None

    def encoded(self) -> str | None:
        """The wire form of the still: base64 (ASCII) JPEG, or ``None`` when there is no frame."""
        if self.jpeg is None:
            return None
        return base64.b64encode(self.jpeg).decode("ascii")


@dataclass(frozen=True, slots=True)
class Clip:
    """One recorded clip: where it landed, and how much actually reached the file.

    ``duration_seconds`` is the *requested* length (5 s for the route); ``frames`` is what the
    camera delivered, so a device that dropped out early is visible rather than rounded away.
    """

    available: bool
    detail: str | None = None
    path: Path | None = None
    duration_seconds: float = 0.0
    frames: int = 0
    width: int = 0
    height: int = 0
    captured_at: str | None = None


@dataclass(frozen=True, slots=True)
class WatchState:
    """Whether the camera is in use right now, and how many frames a watch has read.

    ``active`` is true for **any** holder — a still, a clip or a watch — and for the whole window
    in which the device is held: it is taken *before* ``VideoCapture`` is constructed (the open is
    the longest stretch of a still) and dropped only after ``release()`` has returned. The tray
    reports the device, not the watch, and it is **not** derived from ``permissions.webcam``:
    turning the switch off refuses the next capture, it does not un-hold a running one.
    ``frames`` is the running watch's count and survives the stop, so a caller can see what it got.
    """

    available: bool
    detail: str | None = None
    active: bool = False
    frames: int = 0


def _timestamp() -> str:
    """UTC ISO-8601 with milliseconds and a ``Z`` suffix (the shape ``audit.jsonl`` uses)."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _opencv() -> Any:
    """Import OpenCV lazily: a missing or broken ``cv2`` must degrade, never crash the sidecar."""
    try:
        # Deliberately lazy: ``cv2`` pulls its own DLLs and a machine can have a broken install.
        import cv2
    except ImportError as exc:
        raise WebcamUnavailable(
            f"the camera is unavailable because OpenCV could not be imported: {exc}"
        ) from exc
    except OSError as exc:  # a DLL that will not load raises OSError, not ImportError
        raise WebcamUnavailable(
            f"the camera is unavailable because OpenCV could not be loaded: {exc}"
        ) from exc
    return cv2


class OpenCvWarmup:
    """Import OpenCV on a daemon thread, once per process, and never wait for it.

    The still's one second was partly spent on the import itself: on the reference machine
    ``import cv2`` costs 178-180 ms, and the first still after a fresh sidecar measured
    1121.9-1222.3 ms while every later one measured 890.1-935.9 ms. Warming the import while the
    sidecar starts serving takes that cost off the first capture — with the import already warm the
    same still measured 950.4-958.3 ms over five fresh processes — without touching the device.

    Four rules, each a decision rather than an accident:

    * **Off the boot path.** :meth:`start` hands the import to a thread and returns immediately, so
      ``create_app`` never waits for it and chat, voice and memory start exactly when they would.
    * **Import only.** The default loader is :func:`_opencv`, which does nothing but ``import cv2``:
      no ``VideoCapture``, no camera device, no read of ``permissions.webcam``. The camera light
      stays off, and the switch remains the only authority on whether the camera may be used.
    * **A failure is a log line, never a boot failure.** A missing DLL, a corrupt wheel or a missing
      VC++ redistributable is a common enough state: the thread logs once and ends, and the camera
      keeps behaving exactly as it did. The import is attempted again by the first capture, which
      then answers ``available: false`` with the reason. Nothing retries it here, because an install
      that is broken now is broken a second later too.
    * **One warm-up per process.** The instance is shared (:data:`DEFAULT_OPENCV_WARMUP`) and
      :meth:`start` answers ``None`` once it has one, so a second app in the same process spawns no
      competing thread and logs nothing twice. The import is idempotent in itself; this is about not
      leaking a thread per app.

    The thread is a daemon, so a test run or a quit is never held open by it, and it is named
    :data:`WARMUP_THREAD_NAME`, which is what makes it identifiable in a traceback.
    """

    def __init__(self, load: Callable[[], object] | None = None) -> None:
        """``load`` is the warm-up body; the default is the plain OpenCV import."""
        self._load: Callable[[], object] = _opencv if load is None else load
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def thread(self) -> threading.Thread | None:
        """The daemon thread that performs the import, or ``None`` before :meth:`start`."""
        return self._thread

    def start(self) -> threading.Thread | None:
        """Start the import on one daemon thread, or answer ``None`` when it already runs."""
        with self._lock:
            if self._thread is not None:
                return None
            worker = threading.Thread(target=self._warm, name=WARMUP_THREAD_NAME, daemon=True)
            self._thread = worker
        try:
            worker.start()
        except RuntimeError as exc:
            # A process out of threads is a slow first still, not a sidecar that cannot boot.
            with self._lock:
                self._thread = None
            logger.warning("the OpenCV warm-up thread could not start: %s", exc)
            return None
        return worker

    def _warm(self) -> None:
        """The one import attempt. Nothing here may raise into the thread or the caller."""
        try:
            self._load()
        except Exception as exc:  # a broken OpenCV install is an answer, not a crash
            logger.warning(
                "the OpenCV warm-up failed; the camera reports it when it is used: %s", exc
            )
            return
        logger.debug("the OpenCV import is warm")


#: The process-wide warm-up: ``create_app`` starts this one unless a test hands in its own.
DEFAULT_OPENCV_WARMUP: Final = OpenCvWarmup()


def _frame_size(frame: Any) -> tuple[int, int]:
    """``(width, height)`` of a BGR frame, or ``(0, 0)`` when it does not look like one."""
    try:
        height, width = frame.shape[:2]
    except Exception:  # a backend that returned something unexpected is a failed capture
        return 0, 0
    return int(width), int(height)


def _jpeg_bytes(buffer: Any) -> bytes:
    """The bytes of ``cv2.imencode``'s buffer (a numpy array in production, ``bytes`` in a fake)."""
    to_bytes = getattr(buffer, "tobytes", None)
    if callable(to_bytes):
        encoded: bytes = to_bytes()
        return encoded
    plain: bytes = bytes(buffer)
    return plain


class WebcamService:
    """The camera, as one collaborator the routes and the vision turn share.

    Args:
        settings: Zero-argument provider of the current document. ``permissions.webcam`` is read
            **per capture and per frame**, so switching it off applies to the next frame instead of
            the next launch — which is what "stops capture within one frame" means.
        clock: Monotonic seconds, used to bound a clip. Overridable so a test can record a "5 s"
            clip without spending five seconds.
        wait: Pauses the watch between frames (``time.sleep`` in production). Overridable for the
            same reason: a test's watch can turn over in milliseconds.

    Nothing is opened at construction. The device is opened only by :meth:`capture`,
    :meth:`clip` and :meth:`start_watch`, and every one of them is a single blocking session the
    caller must run off the event loop (``asyncio.to_thread``).
    """

    def __init__(
        self,
        settings: SettingsProvider,
        *,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._wait = wait
        # Guards the three pieces of state below; never held across an OpenCV call.
        self._lock = threading.Lock()
        # How many capture/clip/watch sessions currently hold the device (0 or 1 in practice).
        self._holders = 0
        # Frames read by the current (or most recent) watch.
        self._frames = 0
        self._watch: threading.Thread | None = None
        self._watch_stop: threading.Event | None = None
        self._closed = False

    # ------------------------------------------------------------------ availability

    def status(self) -> WatchState:
        """What the camera is doing right now. Never opens the device (polled once a second).

        The two halves of the answer are independent, and each reports its own truth:

        * ``available``/``detail`` are the **switch's**: with ``permissions.webcam`` off every entry
          point — this one included — refuses, and no new capture can start.
        * ``active`` is the **device's**: it stays true for as long as a still, a clip or a watch
          holds (or is still acquiring) the camera, even when the switch is turned off in the middle
          of that capture, because the light is still on and the tray icon polls exactly this field.

        Turning the switch off cannot un-hold a device a running capture already has; it only
        refuses the next one. Masking ``active`` behind the refusal made the icon say "camera off"
        over a lit LED for the whole remaining length of a clip (measured: 4715.5 ms, 146 frames).
        """
        refused = self._refusal()
        with self._lock:
            active = self._holders > 0
            frames = self._frames
        if refused is not None:
            return WatchState(available=False, detail=refused, active=active, frames=frames)
        return WatchState(available=True, detail=None, active=active, frames=frames)

    def close(self) -> None:
        """Stop a running watch and mark the service closed (the lifespan's shutdown path).

        Idempotent. Called before the other collaborators close, because releasing a camera is the
        one shutdown action a person can *see* on the device itself.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._stop_watch()

    # ------------------------------------------------------------------ a still

    def capture(self) -> Frame:
        """One still: warm up, keep a frame, JPEG-encode it, release the camera, answer.

        The device is released in a ``finally`` **before** the ``Frame`` reaches the caller, so no
        response can be built while the camera light is still on. The clock is read before the
        device is opened, because the open is part of what the warm-up has to fit inside.
        """
        refused = self._refusal()
        if refused is not None:
            return Frame(available=False, detail=refused)
        try:
            cv2 = _opencv()
        except WebcamUnavailable as exc:
            return Frame(available=False, detail=str(exc))
        started = self._clock()
        # The holder count goes up inside ``_open_capture``, before ``VideoCapture`` is built: the
        # device is in use for the whole open, so ``cameraActive`` must say so.
        capture, failure = self._open_capture(cv2)
        if failure is not None:
            return Frame(available=False, detail=failure)
        try:
            return self._capture_from(cv2, capture, started)
        finally:
            # Release first, then drop the holder: ``cameraActive`` must never deny a device that is
            # still open, nor claim one that is already free.
            self._end_session(capture)

    def _capture_from(self, cv2: Any, capture: Any, started: float) -> Frame:
        """The half of :meth:`capture` that runs while the device is open."""
        frame, failure = self._read_frame(cv2, capture, started)
        if failure is not None:
            return Frame(available=False, detail=failure)
        width, height = _frame_size(frame)
        if width <= 0 or height <= 0:
            return Frame(available=False, detail=_UNREADABLE_FRAME_DETAIL)
        jpeg, failure = self._encode(cv2, frame)
        if jpeg is None:
            return Frame(available=False, detail=failure or _ENCODE_DETAIL)
        return Frame(
            available=True,
            detail=None,
            jpeg=jpeg,
            width=width,
            height=height,
            captured_at=_timestamp(),
        )

    # ------------------------------------------------------------------ a clip

    def clip(self, duration: float = CLIP_SECONDS) -> Clip:
        """Record ``duration`` seconds to a file under ``<data home>/clips`` and answer its path.

        The camera is asked for its own frame rate, so the file plays at the speed it was recorded;
        a camera that does not report a sane rate falls back to :data:`CLIP_FPS_FALLBACK`. An MP4
        writer is tried first; an MJPEG ``.avi`` takes over when the OpenCV build cannot write
        MPEG-4 part 2.
        """
        refused = self._refusal()
        if refused is not None:
            return Clip(available=False, detail=refused, duration_seconds=duration)
        try:
            cv2 = _opencv()
        except WebcamUnavailable as exc:
            return Clip(available=False, detail=str(exc), duration_seconds=duration)
        started = self._clock()
        capture, failure = self._open_capture(cv2)
        if failure is not None:
            return Clip(available=False, detail=failure, duration_seconds=duration)
        try:
            return self._clip_from(cv2, capture, duration, started)
        finally:
            self._end_session(capture)

    def _clip_from(self, cv2: Any, capture: Any, duration: float, started: float) -> Clip:
        """The half of :meth:`clip` that runs while the device is open."""
        frame, failure = self._read_frame(cv2, capture, started)
        if failure is not None:
            return Clip(available=False, detail=failure, duration_seconds=duration)
        width, height = _frame_size(frame)
        if width <= 0 or height <= 0:
            return Clip(available=False, detail=_UNREADABLE_FRAME_DETAIL, duration_seconds=duration)
        writer, failure = self._open_writer(cv2, capture, width, height)
        if writer is None:
            return Clip(
                available=False, detail=failure or _NO_WRITER_DETAIL, duration_seconds=duration
            )
        path, video = writer
        captured_at = _timestamp()
        deadline = self._clock() + max(duration, 0.0)
        frames = 0
        try:
            while True:
                # ``read()`` on a real device blocks until the next frame, which is the pacing: a
                # sleep here would record the camera's own cadence twice over.
                video.write(frame)
                frames += 1
                if self._clock() >= deadline:
                    break
                ok, following = capture.read()
                if not ok or following is None:
                    # The device dropped out mid-clip: stop and report what was written, rather
                    # than pretending the file is the length that was asked for.
                    logger.warning("the camera stopped delivering frames; the clip ends early")
                    break
                frame = following
        except Exception as exc:
            logger.warning("the clip could not be written: %s", exc)
            if frames == 0:
                return Clip(
                    available=False,
                    detail=f"the clip could not be written: {exc}",
                    duration_seconds=duration,
                )
        finally:
            video.release()
        return Clip(
            available=True,
            detail=None,
            path=path,
            duration_seconds=duration,
            frames=frames,
            width=width,
            height=height,
            captured_at=captured_at,
        )

    def _open_writer(
        self, cv2: Any, capture: Any, width: int, height: int
    ) -> tuple[tuple[Path, Any] | None, str | None]:
        """A writer that accepted the stream, with its path, or the reason every codec refused."""
        fps = self._capture_fps(cv2, capture)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        root = clips_dir()
        failure = _NO_WRITER_DETAIL
        for codec, extension in _CLIP_CODECS:
            path = root / f"clip-{stamp}{extension}"
            try:
                # Created here, at the first clip: the accessor is computed-and-never-created, so a
                # person who never records one never finds an empty folder in their data home.
                path.parent.mkdir(parents=True, exist_ok=True)
                video = cv2.VideoWriter(
                    str(path), cv2.VideoWriter_fourcc(*codec), fps, (width, height)
                )
            except Exception as exc:
                failure = f"the {codec} clip writer could not be created: {exc}"
                logger.warning("%s", failure)
                continue
            if video.isOpened():
                return (path, video), None
            video.release()
            # A refused writer may still have left an empty file behind; do not litter ``clips/``.
            path.unlink(missing_ok=True)
            failure = (
                f"the {codec} clip writer refused the stream ({width}x{height} at {fps:g} fps)"
            )
            logger.warning("%s", failure)
        return None, failure

    def _capture_fps(self, cv2: Any, capture: Any) -> float:
        """The camera's own frame rate, or :data:`CLIP_FPS_FALLBACK` when it reports nonsense."""
        try:
            fps = float(capture.get(cv2.CAP_PROP_FPS))
        except Exception:  # a backend without ``get`` is simply not asked again
            return CLIP_FPS_FALLBACK
        # ``0.0`` and ``1000.0`` are the two values DSHOW is known to answer; both are unusable.
        return fps if 1.0 <= fps <= 120.0 else CLIP_FPS_FALLBACK

    # ------------------------------------------------------------------ a watch

    def start_watch(self) -> WatchState:
        """Open **one** capture and keep reading it at ~1.5 fps until :meth:`stop_watch`.

        One device, one thread: a second call while a watch runs answers the current state instead
        of opening a second capture (a webcam is exclusive; the second open would fail anyway).
        """
        refused = self._refusal()
        if refused is not None:
            return WatchState(available=False, detail=refused)
        with self._lock:
            watching = self._watch is not None and self._watch.is_alive()
        if watching:
            return self.status()
        try:
            cv2 = _opencv()
        except WebcamUnavailable as exc:
            return WatchState(available=False, detail=str(exc))
        capture, failure = self._open_capture(cv2)
        if failure is not None:
            return WatchState(available=False, detail=failure)
        stop = threading.Event()
        worker = threading.Thread(
            target=self._watch_loop,
            args=(capture, stop),
            name=WATCH_THREAD_NAME,
            daemon=True,
        )
        with self._lock:
            self._frames = 0
            self._watch = worker
            self._watch_stop = stop
        try:
            worker.start()
        except Exception as exc:  # a thread that cannot start must not leave the device open
            self._end_session(capture)
            with self._lock:
                self._watch = None
                self._watch_stop = None
            return WatchState(available=False, detail=f"the camera watch could not start: {exc}")
        return WatchState(available=True, detail=None, active=True, frames=0)

    def stop_watch(self) -> WatchState:
        """Stop the watch, wait for its ``finally`` (so the device is really free), answer."""
        self._stop_watch()
        return self.status()

    def _watch_loop(self, capture: Any, stop: threading.Event) -> None:
        """Read the open capture once per :data:`WATCH_FPS` until stopped or switched off."""
        interval = 1.0 / WATCH_FPS
        try:
            while not stop.is_set():
                # Read per frame, not once at start: this is how turning the switch off releases
                # the camera within one frame instead of at the end of the watch.
                if not self._enabled():
                    logger.info("the webcam switch is off; the watch released the camera")
                    break
                ok, frame = capture.read()
                if ok and frame is not None:
                    with self._lock:
                        self._frames += 1
                self._wait(interval)
        except Exception as exc:  # a broken backend ends the watch, never the sidecar
            logger.warning("the camera watch stopped: %s", exc)
        finally:
            self._end_session(capture)

    def _stop_watch(self) -> None:
        """Set the stop flag and join the worker, bounded by :data:`WATCH_STOP_TIMEOUT`."""
        with self._lock:
            stop = self._watch_stop
            worker = self._watch
            self._watch_stop = None
            self._watch = None
        if stop is not None:
            stop.set()
        if worker is not None and worker.is_alive():
            worker.join(timeout=WATCH_STOP_TIMEOUT)
            if worker.is_alive():
                # Only a device stuck inside ``read()`` can get here; say so instead of claiming a
                # clean stop. ``status()`` keeps reporting the device as held, because it is.
                logger.warning(
                    "the camera watch did not finish within %.1f s", WATCH_STOP_TIMEOUT
                )

    # ------------------------------------------------------------------ device plumbing

    def _open_capture(self, cv2: Any) -> tuple[Any, str | None]:
        """Open the default camera through DirectShow, or answer the reason it could not.

        The holder count is taken **before** ``VideoCapture`` runs, because the device is already
        in use while the constructor is inside the driver: the tray's ``cameraActive`` is true for
        the whole open (0.43-0.54 s on the reference machine) and not only from the first frame.
        Every failure path gives the holder back — a failed open must never paint a camera that is
        not there.
        """
        self._acquire()
        try:
            capture = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_DSHOW)
        except Exception as exc:
            self._release()
            return None, f"the camera could not be opened: {exc}"
        try:
            opened = capture.isOpened()
        except Exception as exc:
            self._abandon(capture)
            return None, f"the camera could not be opened: {exc}"
        if not opened:
            self._abandon(capture)
            return None, _NO_CAMERA_DETAIL
        return capture, None

    def _read_frame(self, cv2: Any, capture: Any, started: float) -> tuple[Any, str | None]:
        """Read until a usable frame, bounded by the frame count **and** by the time budget.

        DirectShow's first frames are often black while the graph settles, so a black frame is
        thrown away — but only while there is still budget for it. ``started`` is the clock read
        taken before the device was opened, so on a cold, slow open the budget is already spent and
        the very first frame is the one encoded: the plan's second belongs to the open and the
        release, not to a warm-up nobody asked for. A dark scene therefore costs only the frames the
        budget pays for, and the last one is kept — a dark photo, never a refusal.
        """
        discarded = 0
        while True:
            ok, frame = capture.read()
            if not ok or frame is None:
                return None, _NO_FRAME_DETAIL
            if not self._is_dark(cv2, frame):
                return frame, None
            if discarded >= WARMUP_FRAMES:
                return frame, None
            if self._clock() - started >= WARMUP_BUDGET_SECONDS:
                return frame, None
            discarded += 1

    def _is_dark(self, cv2: Any, frame: Any) -> bool:
        """Whether this frame is one of DirectShow's black warm-up frames (mean luminance)."""
        try:
            return float(cv2.mean(frame)[0]) < DARK_FRAME_MEAN
        except Exception:  # a backend without ``mean`` simply skips no frames
            return False

    def _encode(self, cv2: Any, frame: Any) -> tuple[bytes | None, str | None]:
        """JPEG-encode one frame at :data:`JPEG_QUALITY`, or answer why it could not."""
        try:
            ok, buffer = cv2.imencode(
                ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY]
            )
        except Exception as exc:
            return None, f"the camera frame could not be encoded as a JPEG: {exc}"
        if not ok:
            return None, _ENCODE_DETAIL
        return _jpeg_bytes(buffer), None

    # ------------------------------------------------------------------ the switch

    def _refusal(self) -> str | None:
        """Why the camera may not be used, or ``None``. Read fresh on every call."""
        with self._lock:
            closed = self._closed
        if closed:
            return _CLOSED_DETAIL
        try:
            webcam = self._settings().permissions.webcam
        except Exception as exc:  # a broken document is a *no*, and the log says why
            logger.warning(
                "the webcam permission could not be read; the camera stays closed: %s", exc
            )
            return _UNREADABLE_SWITCH_DETAIL.format(error=exc)
        return None if webcam else WEB_CAM_OFF_DETAIL

    def _enabled(self) -> bool:
        """The quiet form of the switch read, for the watch loop's once-per-frame check.

        It never logs: a document that cannot be parsed would otherwise write a warning line per
        frame. A closed service answers ``False`` too, so a watch cannot outlive its shutdown.
        """
        with self._lock:
            closed = self._closed
        if closed:
            return False
        try:
            return bool(self._settings().permissions.webcam)
        except Exception:  # the refusal path (with the reason) is what a caller sees
            return False

    def _acquire(self) -> None:
        with self._lock:
            self._holders += 1

    def _release(self) -> None:
        with self._lock:
            self._holders = max(0, self._holders - 1)

    def _abandon(self, capture: Any) -> None:
        """Release a capture whose open was refused, then drop its holder — in that order."""
        try:
            capture.release()
        except Exception as exc:  # a backend that cannot release still must not keep the holder
            logger.warning("the camera could not be released after a failed open: %s", exc)
        finally:
            self._release()

    def _end_session(self, capture: Any) -> None:
        """Release the device, then drop its holder, whatever ``release()`` does.

        ``cameraActive`` is the tray's only view of the device, so the holder must come down even
        when a backend's ``release()`` raises: a stuck ``true`` would paint a camera that is off.
        """
        try:
            capture.release()
        except Exception as exc:
            logger.warning("the camera could not be released cleanly: %s", exc)
        finally:
            self._release()
