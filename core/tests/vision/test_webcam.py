"""Node 5.1 — the webcam capture service and its five ``/vision/*`` routes.

**Nothing here opens a camera.** ``cv2`` is replaced by :class:`FakeCamera`, a module stand-in that
records every call the service makes and answers with a synthetic frame, so the file can prove the
exact OpenCV contract (``VideoCapture(0, CAP_DSHOW)``, the bounded warm-up, ``imencode(".jpg", …,
[IMWRITE_JPEG_QUALITY, 85])``, the writer's codec/fps/size) without a device. The clock and the
watch's pause are injected for the same reason: a "5 s" clip is recorded in microseconds, and a
watch turns over in milliseconds. The fake can also *spend* time — on its constructor and on every
read — which is how a test shows the warm-up stopping on the elapsed-time budget rather than after
a fixed number of frames.

What each section proves, against the node's accept line:

* a still is base64 JPEG with ``width``/``height``/``capturedAt``, and the camera is **released
  before** the answer (measured *at the moment* ``capture()`` returns, not afterwards);
* the warm-up is bounded by time as well as by frame count: a cold, slow open spends the budget, so
  the first frame in hand is encoded instead of reading on;
* ``cameraActive`` is true for the **whole** window in which the device is held — including the
  ``VideoCapture`` constructor — and false again as soon as the device is released, or the open
  fails; a refused capture never counts as a holder at all;
* a clip is written under the data home and its path returned — with the MJPEG fallback when the
  MP4 writer refuses the stream;
* a start/stop watch holds exactly **one** capture open and reports ``cameraActive``/``frames``;
* ``permissions.webcam`` false makes every entry point answer ``available: false`` with one
  sentence, and turning it off during a watch releases the device within one frame;
* ``cameraActive`` is the *device's* answer, not the switch's: a clip that is already recording when
  the switch goes off keeps the camera reported active — while ``available`` stays false — for the
  whole held window, and the next read after its release says false (the defect the tester measured
  as 4715.5 ms of "camera off" over a lit LED);
* ``GET /vision/status`` answers 200 with ``cameraActive: false`` while the switch is off — the
  distinction the tray poll needs between "off" (a state) and "unreachable" (a failed poll);
* the background OpenCV warm-up (the D1 fix pass) imports the library off the boot path, in one
  named daemon thread per process, opens nothing, reads no permission, and swallows a failed
  import as one log line — proved with loaders this file controls, never with thread timing.

Real-hardware behaviour is *not* claimed here: the fake proves the code path, and the timing bound
on this machine's fake (<1 s) is not evidence about a real sensor. The one real measurement the
warm-up exists for lives in the worklog, not in this file.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Final

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

from allice_core import paths
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.vision.webcam import (
    CAMERA_INDEX,
    CLIP_SECONDS,
    DEFAULT_OPENCV_WARMUP,
    JPEG_QUALITY,
    WARMUP_BUDGET_SECONDS,
    WARMUP_FRAMES,
    WARMUP_THREAD_NAME,
    WEB_CAM_OFF_DETAIL,
    Clip,
    Frame,
    OpenCvWarmup,
    WebcamService,
)

#: Module root (``core/``) so a probe subprocess imports ``allice_core`` the way pytest does.
CORE_ROOT: Final = Path(__file__).resolve().parents[2]

#: The probe run in a fresh interpreter: importing the module must not pull OpenCV in.
_IMPORT_PROBE: Final = "import sys, allice_core.vision.webcam;print('cv2' in sys.modules)"

#: The probe run in a fresh interpreter for the warm-up's own contract: it imports ``cv2`` and
#: touches nothing else. A fake module whose ``VideoCapture`` records and raises is installed first,
#: so any device open — the one thing a warm-up must never do — would fail the probe loudly.
_WARMUP_PROBE: Final = textwrap.dedent(
    """
    import sys
    import types

    opened = []

    fake = types.ModuleType("cv2")

    def VideoCapture(*args, **kwargs):
        opened.append(args)
        raise AssertionError("the warm-up opened the camera")

    fake.VideoCapture = VideoCapture
    sys.modules["cv2"] = fake

    from allice_core.vision.webcam import OpenCvWarmup

    worker = OpenCvWarmup().start()
    if worker is not None:
        worker.join(60.0)
    print(f"warm={worker is not None} cv2={'cv2' in sys.modules} opened={len(opened)}")
    """
)

#: The five routes the node adds, with the verb each one must answer. Every mutation is a POST:
#: CORS admits GET/POST/OPTIONS only.
VISION_ROUTES: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("/vision/capture", "POST"),
        ("/vision/clip", "POST"),
        ("/vision/watch", "POST"),
        ("/vision/watch/stop", "POST"),
        ("/vision/status", "GET"),
    }
)

#: The keys ``POST /vision/capture`` must carry — no more (a caller builds a data URL from these).
CAPTURE_KEYS = frozenset({"available", "detail", "image", "width", "height", "capturedAt"})

#: The keys ``POST /vision/clip`` must carry.
CLIP_KEYS = frozenset(
    {
        "available",
        "detail",
        "path",
        "durationSeconds",
        "frames",
        "width",
        "height",
        "capturedAt",
    }
)

#: The keys ``/vision/status`` and the two watch routes must carry. ``cameraActive`` is the one the
#: tray poll reads, which is why it is spelt out here instead of being inferred from the service.
STATUS_KEYS = frozenset({"available", "detail", "cameraActive", "frames"})

#: The bytes ``imencode`` "returns": not a real JPEG, only a needle a test can find after base64.
FAKE_JPEG: Final = b"\xff\xd8FAKE-JPEG\xff\xd9"


# ---------------------------------------------------------------------------------------------
# The fake camera
# ---------------------------------------------------------------------------------------------


class FakeFrame:
    """The only thing the service asks of a frame: ``shape`` (height, width, channels)."""

    def __init__(self, width: int, height: int, index: int = 0) -> None:
        self.shape = (height, width, 3)
        #: Which read produced this frame — the fake's way of knowing how "warm" it is.
        self.index = index


class FakeWriter:
    """A ``cv2.VideoWriter`` that writes a real file, so "the path returned" is checkable."""

    def __init__(
        self,
        path: Path,
        fourcc: int,
        fps: float,
        size: tuple[int, int],
        *,
        opened: bool,
    ) -> None:
        self.path = path
        self.fourcc = fourcc
        self.fps = fps
        self.size = size
        self.opened = opened
        self.written: list[FakeFrame] = []
        self.released = False
        if opened:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")

    def isOpened(self) -> bool:
        return self.opened

    def write(self, frame: FakeFrame) -> None:
        self.written.append(frame)

    def release(self) -> None:
        self.released = True
        if self.opened:
            # The file's content is the frame count, so a test can prove the bytes on disk belong
            # to *this* recording rather than merely that a file appeared.
            self.path.write_text(f"{len(self.written)} frames", encoding="utf-8")


class FakeCapture:
    """A ``cv2.VideoCapture``: records reads and, above all, whether it was released."""

    def __init__(self, camera: FakeCamera, index: int, api: int) -> None:
        self.camera = camera
        self.index = index
        self.api = api
        self.released = False
        self.reads = 0

    def isOpened(self) -> bool:
        return self.camera.open_ok

    def read(self) -> tuple[bool, FakeFrame | None]:
        if self.released:
            # A read after release is the failure this whole module exists to prevent.
            self.camera.reads_after_release += 1
            return False, None
        self.reads += 1
        if self.camera.read_gate is not None:
            # The real ``read()`` blocks until the sensor delivers a frame. A test holds the read
            # here — the same trick as ``open_gate`` on the constructor — to look at ``status()``
            # from inside a recording that is already under way. Set the event to let it through.
            self.camera.read_entered.set()
            self.camera.read_gate.wait(timeout=10.0)
        self.camera.spend(self.camera.read_cost)
        stopped = self.camera.fail_after is not None and self.reads > self.camera.fail_after
        if not self.camera.read_ok or stopped:
            return False, None
        return True, FakeFrame(self.camera.width, self.camera.height, self.reads - 1)

    def get(self, prop: int) -> float:
        self.camera.get_calls.append(prop)
        return self.camera.fps

    def release(self) -> None:
        self.released = True


class FakeCamera:
    """A ``cv2`` module stand-in: every call recorded, no device, no DLL."""

    CAP_DSHOW = 700
    CAP_PROP_FPS = 5
    IMWRITE_JPEG_QUALITY = 1
    FOURCC: Final[dict[str, int]] = {"mp4v": 0x7634706D, "MJPG": 0x47504A4D}

    def __init__(
        self,
        *,
        width: int = 640,
        height: int = 480,
        fps: float = 30.0,
        open_ok: bool = True,
        read_ok: bool = True,
        encode_ok: bool = True,
        writable: tuple[str, ...] = ("mp4v", "MJPG"),
        fail_after: int | None = None,
        dark_frames: int = 0,
        clock: FakeClock | None = None,
        open_cost: float = 0.0,
        read_cost: float = 0.0,
        open_error: Exception | None = None,
    ) -> None:
        self.width = width
        self.height = height
        self.fps = fps
        self.open_ok = open_ok
        self.read_ok = read_ok
        self.encode_ok = encode_ok
        self.writable = writable
        #: Reads after which the device "stops delivering" — the mid-clip dropout shape.
        self.fail_after = fail_after
        #: How many leading frames are black, the way DirectShow sometimes starts.
        self.dark_frames = dark_frames
        #: A clock the fake spends time on. ``open_cost`` is what the real constructor costs
        #: (0.43-0.54 s on the reference machine) and ``read_cost`` one camera frame interval.
        self.clock = clock
        self.open_cost = open_cost
        self.read_cost = read_cost
        #: A constructor that raises is the "the device vanished mid-open" shape.
        self.open_error = open_error
        #: Set the moment the fake constructor is entered, so a test can look inside the window in
        #: which the real one holds the device; ``open_gate`` keeps it there until the test is done.
        self.open_entered = threading.Event()
        self.open_gate: threading.Event | None = None
        #: The same pair for ``read()``: a test can hold a running capture inside a frame, which is
        #: where a clip spends the whole rest of its recording (and where a real one keeps the LED
        #: lit after the switch goes off).
        self.read_entered = threading.Event()
        self.read_gate: threading.Event | None = None
        self.jpeg = FAKE_JPEG
        self.open_args: list[tuple[int, int]] = []
        self.captures: list[FakeCapture] = []
        self.encode_args: list[tuple[str, FakeFrame, list[int]]] = []
        self.get_calls: list[int] = []
        self.mean_calls: list[int] = []
        self.writers: list[FakeWriter] = []
        self.reads_after_release = 0

    def spend(self, seconds: float) -> None:
        """Let ``seconds`` pass on the fake clock, as a real open or read would."""
        if self.clock is not None and seconds:
            self.clock.now += seconds

    # The OpenCV names below (``VideoCapture``, ``imencode``, ``VideoWriter_fourcc``,
    # ``VideoWriter``) are the contract, so they keep their casing.

    def VideoCapture(self, index: int = -1, api_preference: int = 0) -> FakeCapture:
        self.open_args.append((index, api_preference))
        self.open_entered.set()
        if self.open_gate is not None:
            # The real constructor holds the device while it runs. A test blocks here to read
            # ``status()`` from inside that window.
            self.open_gate.wait(timeout=10.0)
        self.spend(self.open_cost)
        if self.open_error is not None:
            raise self.open_error
        capture = FakeCapture(self, index, api_preference)
        self.captures.append(capture)
        return capture

    def imencode(
        self, extension: str, frame: FakeFrame, params: list[int]
    ) -> tuple[bool, bytes]:
        self.encode_args.append((extension, frame, params))
        if not self.encode_ok:
            return False, b""
        return True, self.jpeg

    def mean(self, frame: FakeFrame) -> tuple[float, float, float, float]:
        """The luminance probe: a frame is black while its index is under ``dark_frames``."""
        self.mean_calls.append(frame.index)
        if frame.index < self.dark_frames:
            return (0.0, 0.0, 0.0, 0.0)
        return (120.0, 120.0, 120.0, 0.0)

    def VideoWriter_fourcc(self, *codec: str) -> int:
        return self.FOURCC.get("".join(codec), 0)

    def VideoWriter(
        self, path: str, fourcc: int, fps: float, size: tuple[int, int]
    ) -> FakeWriter:
        opened = any(self.FOURCC[name] == fourcc for name in self.writable)
        writer = FakeWriter(Path(path), fourcc, fps, size, opened=opened)
        self.writers.append(writer)
        return writer


class FakeSwitch:
    """A settings provider whose ``permissions.webcam`` a test can flip between calls."""

    def __init__(self, webcam: bool) -> None:
        self.settings = _settings(webcam)

    def __call__(self) -> Settings:
        return self.settings

    def set(self, webcam: bool) -> None:
        self.settings = _settings(webcam)


class FakeClock:
    """A monotonic clock that advances on every read, so a "5 s" clip costs nothing."""

    def __init__(self, step: float = 1.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def _settings(webcam: bool) -> Settings:
    """A document with the camera switch set and memory off (no database is opened)."""
    return Settings.model_validate(
        {"memory": {"enabled": False}, "permissions": {"webcam": webcam}}
    )


def _quick_wait(clock: FakeClock) -> Callable[[float], None]:
    """A watch pause a test can afford: the interval on the fake clock, 1 ms of real time."""

    def wait(seconds: float) -> None:
        clock.now += seconds
        time.sleep(0.001)

    return wait


def _service(switch: FakeSwitch, clock: FakeClock | None = None) -> WebcamService:
    tick = clock if clock is not None else FakeClock()
    return WebcamService(switch, clock=tick, wait=_quick_wait(tick))


def _until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    """Wait for a background property (a watch reads its first frames on another thread)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.002)
    raise AssertionError("the condition did not hold in time")


@pytest.fixture
def camera(monkeypatch: pytest.MonkeyPatch) -> FakeCamera:
    """Install the fake ``cv2`` module: ``import cv2`` inside the service finds this instead."""
    fake = FakeCamera()
    monkeypatch.setitem(sys.modules, "cv2", fake)
    return fake


# ---------------------------------------------------------------------------------------------
# (a) a still
# ---------------------------------------------------------------------------------------------


def test_a_still_is_a_base64_jpeg_with_its_size_and_timestamp(camera: FakeCamera) -> None:
    """The still's four documented facts: base64 JPEG, width, height, ``capturedAt``."""
    service = _service(FakeSwitch(True))

    started = time.perf_counter()
    frame = service.capture()
    elapsed = time.perf_counter() - started

    assert frame.available is True, frame.detail
    assert frame.detail is None
    assert (frame.width, frame.height) == (640, 480)
    assert frame.jpeg == FAKE_JPEG
    assert base64.b64decode(frame.encoded() or "") == FAKE_JPEG
    assert frame.captured_at is not None
    assert frame.captured_at.endswith("Z")
    # It parses as the timestamp it claims to be, not just as a string.
    assert datetime.fromisoformat(frame.captured_at.replace("Z", "+00:00")).year >= 2026
    # The plan's sub-second bound, on this machine and this fake (see the module docstring: the
    # real-sensor timing is a hardware measurement, never this one).
    assert elapsed < 1.0, elapsed
    # A still is never written: it exists only in the answer.
    assert not paths.clips_dir().exists()


def test_the_still_uses_cap_dshow_and_quality_85(camera: FakeCamera) -> None:
    """``CAP_DSHOW``, one brightness probe per frame kept, and ``imencode`` at quality 85."""
    _service(FakeSwitch(True)).capture()

    assert camera.open_args == [(CAMERA_INDEX, FakeCamera.CAP_DSHOW)]
    # A device that hands back a good first frame costs exactly one read: the warm-up is a *bound*,
    # not a fixed tax on a sub-second still.
    assert camera.captures[0].reads == 1
    assert camera.mean_calls == [0]
    assert len(camera.encode_args) == 1
    extension, frame, params = camera.encode_args[0]
    assert extension == ".jpg"
    assert isinstance(frame, FakeFrame)
    assert params == [FakeCamera.IMWRITE_JPEG_QUALITY, JPEG_QUALITY]


def test_the_still_skips_directshow_s_black_warm_up_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Black frames are discarded, at most :data:`WARMUP_FRAMES` of them.

    The clock does not move here, so the elapsed-time budget never fires and the frame count is the
    only bound in play — the pair is tested separately below.
    """
    clock = FakeClock(step=0.0)
    fake = FakeCamera(dark_frames=3, clock=clock)
    monkeypatch.setitem(sys.modules, "cv2", fake)

    frame = _service(FakeSwitch(True), clock).capture()

    assert frame.available is True
    assert camera_reads(fake) == 4  # three black frames, then the first usable one
    assert fake.mean_calls == [0, 1, 2, 3]
    # The encoded frame is the bright one, not one of the discarded black ones.
    assert fake.encode_args[0][1].index == 3


def test_the_warm_up_stops_when_the_time_budget_is_spent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The budget is *time*, not frames: a slow read stops the skipping early.

    Two shapes, one per half of the rule:

    * an open that fits inside the budget but leaves a little of it: the fake camera reads on until
      :data:`WARMUP_BUDGET_SECONDS` is gone (2 reads here) instead of exhausting
      :data:`WARMUP_FRAMES` (6 reads with a free clock);
    * an open that costs more than the whole budget — the cold DirectShow graph on this machine —
      where the very first frame is the one encoded, because there is nothing left to spend.

    Both are a *photo of a dark scene*, not a refusal: the frame already in hand is kept.
    """
    clock = FakeClock(step=0.0)
    fake = FakeCamera(dark_frames=99, clock=clock, open_cost=0.05, read_cost=0.10)
    monkeypatch.setitem(sys.modules, "cv2", fake)

    frame = _service(FakeSwitch(True), clock).capture()

    assert frame.available is True, frame.detail
    assert camera_reads(fake) == 2  # 0.05 open + two 0.10 reads crosses the 0.25 budget
    assert fake.mean_calls == [0, 1]
    assert fake.encode_args[0][1].index == 1  # the latest frame it already held

    # The cold-open shape: the budget is already spent when the first frame arrives.
    clock = FakeClock(step=0.0)
    slow = FakeCamera(dark_frames=99, clock=clock, open_cost=0.30, read_cost=0.04)
    monkeypatch.setitem(sys.modules, "cv2", slow)

    frame = _service(FakeSwitch(True), clock).capture()

    assert frame.available is True, frame.detail
    assert camera_reads(slow) == 1
    assert slow.encode_args[0][1].index == 0


def test_the_time_budget_is_a_quarter_of_the_still_s_second() -> None:
    """The constant the warm-up is bounded by, pinned so it cannot drift into the whole clause."""
    assert 0.0 < WARMUP_BUDGET_SECONDS <= 0.25


def test_a_dark_room_is_photographed_not_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scene that stays dark is a photo, not a refusal: at most five frames are thrown away."""
    clock = FakeClock(step=0.0)
    fake = FakeCamera(dark_frames=99, clock=clock)
    monkeypatch.setitem(sys.modules, "cv2", fake)

    frame = _service(FakeSwitch(True), clock).capture()

    assert frame.available is True, frame.detail
    assert camera_reads(fake) == WARMUP_FRAMES + 1
    assert fake.encode_args[0][1].index == WARMUP_FRAMES


def camera_reads(fake: FakeCamera) -> int:
    """The reads made on the one capture this test opened."""
    return fake.captures[0].reads


def test_the_camera_is_released_before_the_answer(camera: FakeCamera) -> None:
    """The release happens in the ``finally``, so it is done when ``capture()`` returns."""
    service = _service(FakeSwitch(True))

    frame = service.capture()

    assert frame.available is True
    assert camera.captures[0].released is True
    assert camera.reads_after_release == 0
    assert service.status().active is False


def _capture_in_a_thread(service: WebcamService) -> tuple[threading.Thread, list[Frame]]:
    """Run ``capture()`` on another thread so the test can look at ``status()`` mid-call."""
    answers: list[Frame] = []
    worker = threading.Thread(target=lambda: answers.append(service.capture()), daemon=True)
    worker.start()
    return worker, answers


def test_the_camera_is_reported_active_while_the_device_is_being_acquired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``cameraActive`` covers the ``VideoCapture`` constructor, not just the frames.

    On the reference machine that constructor takes 0.43-0.54 s of a ~0.9 s still, and the device is
    in use for all of it: the tray must paint the camera-marked icon for the whole window, so the
    holder count is taken before the constructor runs.
    """
    fake = FakeCamera()
    fake.open_gate = threading.Event()  # keeps the constructor inside "the device is held"
    monkeypatch.setitem(sys.modules, "cv2", fake)
    service = _service(FakeSwitch(True))

    worker, answers = _capture_in_a_thread(service)
    try:
        _until(fake.open_entered.is_set)
        assert fake.captures == []  # the constructor has not even returned yet
        assert service.status().active is True
    finally:
        fake.open_gate.set()
        worker.join(timeout=10.0)

    assert worker.is_alive() is False
    assert answers and answers[0].available is True, answers
    assert service.status().active is False


def test_a_failed_open_does_not_leave_the_camera_reported_as_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``isOpened()`` answering ``False`` gives the holder back: no stuck ``cameraActive: true``."""
    fake = FakeCamera(open_ok=False)
    fake.open_gate = threading.Event()
    monkeypatch.setitem(sys.modules, "cv2", fake)
    service = _service(FakeSwitch(True))

    worker, answers = _capture_in_a_thread(service)
    try:
        _until(fake.open_entered.is_set)
        assert service.status().active is True  # the device is held while the open is in flight
    finally:
        fake.open_gate.set()
        worker.join(timeout=10.0)

    assert answers and answers[0].available is False
    assert answers[0].detail is not None and "no camera is available" in answers[0].detail
    assert fake.captures[0].released is True
    # And the failure is over: the tray is back to the default icon.
    assert service.status().active is False


def test_a_constructor_that_raises_does_not_leave_the_camera_reported_as_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A constructor that raises is the same window, with the same obligation to clear it."""
    fake = FakeCamera(open_error=OSError("the device vanished"))
    fake.open_gate = threading.Event()
    monkeypatch.setitem(sys.modules, "cv2", fake)
    service = _service(FakeSwitch(True))

    worker, answers = _capture_in_a_thread(service)
    try:
        _until(fake.open_entered.is_set)
        assert service.status().active is True
    finally:
        fake.open_gate.set()
        worker.join(timeout=10.0)

    assert answers and answers[0].available is False
    assert answers[0].detail is not None and "the device vanished" in answers[0].detail
    assert service.status().active is False


def test_a_refused_capture_never_counts_as_a_holder(camera: FakeCamera) -> None:
    """The switch is read *before* the device: a refused still takes no holder and opens nothing."""
    switch = FakeSwitch(False)
    service = _service(switch)

    assert service.capture().available is False
    # Turning the switch back on must not reveal a holder left behind by the refusal.
    switch.set(True)
    assert service.status().active is False
    assert camera.open_args == []


def test_a_missing_camera_is_an_answer_not_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """A machine with no webcam answers ``available: false``; the failed open is released."""
    fake = FakeCamera(open_ok=False)
    monkeypatch.setitem(sys.modules, "cv2", fake)
    service = _service(FakeSwitch(True))

    frame = service.capture()

    assert frame.available is False
    assert frame.detail is not None
    assert "no camera is available" in frame.detail
    assert frame.jpeg is None
    assert fake.captures[0].released is True
    assert service.status().active is False


def test_a_frame_that_never_arrives_is_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """A capture that opened but delivers nothing is a refusal with a reason, not a crash."""
    monkeypatch.setitem(sys.modules, "cv2", FakeCamera(read_ok=False))

    frame = _service(FakeSwitch(True)).capture()

    assert frame.available is False
    assert frame.detail is not None
    assert "did not deliver a frame" in frame.detail


def test_an_unencodable_frame_is_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """``imencode`` answering ``False`` is reported, and the device is still released."""
    fake = FakeCamera(encode_ok=False)
    monkeypatch.setitem(sys.modules, "cv2", fake)

    frame = _service(FakeSwitch(True)).capture()

    assert frame.available is False
    assert frame.detail is not None
    assert "could not be encoded" in frame.detail
    assert fake.captures[0].released is True


def test_opencv_missing_is_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """No ``cv2`` at all: every entry point answers, and the sidecar keeps running."""
    # ``None`` in ``sys.modules`` makes ``import cv2`` raise ImportError, as a missing wheel does.
    monkeypatch.setitem(sys.modules, "cv2", None)
    service = _service(FakeSwitch(True))

    frame = service.capture()
    clip = service.clip()
    watch = service.start_watch()

    for answer in (frame, clip, watch):
        assert answer.available is False
        assert answer.detail is not None
        assert "OpenCV" in answer.detail


# ---------------------------------------------------------------------------------------------
# (b) a clip
# ---------------------------------------------------------------------------------------------


def test_a_clip_is_written_under_the_data_home(camera: FakeCamera) -> None:
    """Five seconds, one file under ``<data home>/clips``, its path in the answer."""
    service = _service(FakeSwitch(True))

    clip = service.clip()

    assert clip.available is True, clip.detail
    assert clip.duration_seconds == CLIP_SECONDS == 5.0
    assert clip.path is not None
    assert clip.path.is_relative_to(paths.clips_dir())
    assert clip.path.suffix == ".mp4"
    assert clip.path.read_text(encoding="utf-8") == "5 frames"
    assert clip.frames == 5
    assert (clip.width, clip.height) == (640, 480)
    assert clip.captured_at is not None and clip.captured_at.endswith("Z")

    writer = camera.writers[0]
    assert writer.fourcc == FakeCamera.FOURCC["mp4v"]
    # The camera's own rate is written into the file, so playback is not silently sped up.
    assert writer.fps == 30.0
    assert camera.get_calls == [FakeCamera.CAP_PROP_FPS]
    assert writer.size == (640, 480)
    assert len(writer.written) == 5
    assert writer.released is True
    assert camera.captures[0].released is True


def test_a_clip_falls_back_to_mjpeg_when_mp4_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An OpenCV build without MPEG-4 part 2 still records: ``MJPG`` into an ``.avi``."""
    fake = FakeCamera(writable=("MJPG",))
    monkeypatch.setitem(sys.modules, "cv2", fake)

    clip = _service(FakeSwitch(True)).clip()

    assert clip.available is True, clip.detail
    assert clip.path is not None
    assert clip.path.suffix == ".avi"
    assert [writer.fourcc for writer in fake.writers] == [
        FakeCamera.FOURCC["mp4v"],
        FakeCamera.FOURCC["MJPG"],
    ]
    # The refused MP4 writer left no empty file behind: the folder holds the clip that exists.
    assert [path.suffix for path in paths.clips_dir().iterdir()] == [".avi"]


def test_a_clip_is_an_answer_when_no_writer_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both codecs refused: a refusal with the reason, no file, no exception."""
    monkeypatch.setitem(sys.modules, "cv2", FakeCamera(writable=()))

    clip = _service(FakeSwitch(True)).clip()

    assert clip.available is False
    assert clip.detail is not None
    assert "refused the stream" in clip.detail
    assert clip.path is None
    assert clip.frames == 0
    # The folder may have been created for the attempt; nothing was recorded in it.
    assert list(paths.clips_dir().iterdir()) == []


def test_a_clip_reports_the_requested_length_even_when_the_camera_drops_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A camera that stops mid-clip yields a shorter file whose ``frames`` say so.

    ``durationSeconds`` stays the 5 s the route asked for — it is the request, not a measurement —
    and ``frames`` is what actually reached the disk. That pair is how a caller can tell a full
    recording from a truncated one without opening the file.
    """
    fake = FakeCamera(fail_after=2)  # the first frame, one more, then the device gives out
    monkeypatch.setitem(sys.modules, "cv2", fake)

    clip = _service(FakeSwitch(True)).clip()

    assert clip.available is True, clip.detail
    assert clip.duration_seconds == CLIP_SECONDS
    assert clip.frames == 2
    assert clip.path is not None
    assert clip.path.read_text(encoding="utf-8") == "2 frames"
    assert fake.captures[0].released is True


def test_a_clip_with_no_usable_first_frame_is_an_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A device that opens but never delivers the first frame is a refusal, not an empty file."""
    monkeypatch.setitem(sys.modules, "cv2", FakeCamera(read_ok=False))
    before = set(paths.clips_dir().iterdir()) if paths.clips_dir().exists() else set()

    clip = _service(FakeSwitch(True)).clip()

    assert clip.available is False
    assert clip.detail is not None and "did not deliver a frame" in clip.detail
    assert clip.path is None
    after = set(paths.clips_dir().iterdir()) if paths.clips_dir().exists() else set()
    assert after == before  # nothing was created for a clip that has no frames


# ---------------------------------------------------------------------------------------------
# (c) a watch
# ---------------------------------------------------------------------------------------------


def test_a_watch_holds_one_capture_and_reports_frames(camera: FakeCamera) -> None:
    """Start holds **one** capture open, status counts its frames, stop releases it."""
    service = _service(FakeSwitch(True))

    started = service.start_watch()

    try:
        assert started.available is True, started.detail
        assert started.active is True
        assert started.frames == 0
        assert len(camera.captures) == 1

        _until(lambda: service.status().frames >= 2)
        status = service.status()
        assert status.available is True
        assert status.active is True
        assert status.frames >= 2
        # One device for the whole watch, not one open per frame.
        assert len(camera.captures) == 1

        # A second start is idempotent: a webcam is exclusive, so a double click must not open it
        # twice (the second open would fail on real hardware and lie about it).
        again = service.start_watch()
        assert again.active is True
        assert len(camera.captures) == 1
    finally:
        stopped = service.stop_watch()

    assert stopped.available is True
    assert stopped.active is False
    assert stopped.frames >= 2
    assert camera.captures[0].released is True
    assert camera.reads_after_release == 0


def test_the_watch_releases_within_one_frame_when_the_switch_turns_off(
    camera: FakeCamera,
) -> None:
    """The switch is read per frame: off during a watch releases after at most one more read."""
    switch = FakeSwitch(True)
    service = _service(switch)
    service.start_watch()
    _until(lambda: service.status().frames >= 2)
    capture = camera.captures[0]
    reads_before = capture.reads

    switch.set(False)
    # The holder is dropped *after* ``release()`` returns, so wait for the whole hand-back rather
    # than for the fake flag alone: ``cameraActive`` must not outlive the device, and must not be
    # denied while it is still open either (the switch is not consulted for it).
    _until(lambda: capture.released and service.status().active is False)

    # At most the read that was already in flight: the next loop iteration sees the switch first.
    assert capture.reads - reads_before <= 1
    status = service.status()
    assert status.available is False
    assert status.detail == WEB_CAM_OFF_DETAIL
    assert status.active is False
    assert camera.reads_after_release == 0


def test_stop_watch_without_a_watch_answers_the_current_state(camera: FakeCamera) -> None:
    """Stopping nothing is not an error, and it does not open the camera to find out."""
    service = _service(FakeSwitch(True))

    state = service.stop_watch()

    assert state.available is True
    assert state.active is False
    assert state.frames == 0
    assert camera.open_args == []


def test_status_never_opens_the_camera(camera: FakeCamera) -> None:
    """The tray polls this once a second: it must be a read, not a capture."""
    service = _service(FakeSwitch(True))

    for _ in range(3):
        status = service.status()

    assert status.available is True
    assert status.active is False
    assert camera.open_args == []


def test_closing_releases_the_watch_and_refuses_further_captures(camera: FakeCamera) -> None:
    """Shutdown is a release plus a refusal — never a camera left lit after the process ends."""
    service = _service(FakeSwitch(True))
    service.start_watch()
    _until(lambda: service.status().frames >= 1)

    service.close()

    assert camera.captures[0].released is True
    assert service.status().available is False
    late = service.capture()
    assert late.available is False
    assert late.detail is not None and "shutting down" in late.detail
    service.close()  # idempotent
    assert camera.open_args == [(CAMERA_INDEX, FakeCamera.CAP_DSHOW)]


# ---------------------------------------------------------------------------------------------
# (d) the switch
# ---------------------------------------------------------------------------------------------


def test_the_switch_is_read_per_capture_not_at_boot(camera: FakeCamera) -> None:
    """A service built while the camera was off opens it on the next call once it is on."""
    switch = FakeSwitch(False)
    service = _service(switch)

    assert service.capture().available is False
    switch.set(True)
    assert service.capture().available is True
    switch.set(False)
    assert service.capture().available is False

    # Only the allowed capture reached the device at all.
    assert len(camera.captures) == 1


def test_with_the_webcam_off_every_entry_point_answers_the_same(camera: FakeCamera) -> None:
    """Five entry points, one sentence, and not one open of the device."""
    service = _service(FakeSwitch(False))

    answers = (
        service.capture(),
        service.clip(),
        service.start_watch(),
        service.stop_watch(),
        service.status(),
    )

    for answer in answers:
        assert answer.available is False
        assert answer.detail == WEB_CAM_OFF_DETAIL
    assert camera.open_args == []


def test_a_clip_still_holding_the_device_is_reported_active_with_the_switch_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``cameraActive`` is the **device's** truth: switching off does not un-hold a running clip.

    The defect this pins (measured by the tester, 2026-10-29): a clip started with the switch on
    kept writing 146 frames — with the camera LED lit — for the whole remaining 4715.5 ms, while
    ``status()`` answered ``cameraActive: false`` for all of it, because the answer was masked by
    the switch's refusal. The tray icon polls exactly this field, so the icon said "camera off"
    over a lit camera.

    ``available`` and ``active`` are two different questions and must be able to disagree: the
    switch refuses (``available: false``, its sentence) while the device is honestly busy. Turning
    the switch off refuses the *next* capture; it cannot retroactively free one already running.
    """
    clock = FakeClock()  # one fake second per read: the clip is paced by the gate, not by time
    fake = FakeCamera(clock=clock)
    fake.read_gate = threading.Event()  # holds the clip inside a frame, mid-recording
    monkeypatch.setitem(sys.modules, "cv2", fake)
    switch = FakeSwitch(True)
    service = _service(switch, clock)

    answers: list[Clip] = []
    worker = threading.Thread(target=lambda: answers.append(service.clip()), daemon=True)
    worker.start()
    try:
        assert fake.read_entered.wait(timeout=10.0) is True  # the clip is recording
        switch.set(False)  # the person turns the camera off in Settings, mid-clip

        # Polled the way the tray polls: for as long as the device is held, refused *and* active.
        for _ in range(5):
            status = service.status()
            assert status.available is False
            assert status.detail == WEB_CAM_OFF_DETAIL
            assert status.active is True
            assert fake.captures[0].released is False  # the device really is still open
    finally:
        fake.read_gate.set()
        worker.join(timeout=10.0)

    assert worker.is_alive() is False
    assert answers and answers[0].available is True, answers
    assert fake.captures[0].released is True
    # The release completed: the next read is false — no stale "camera on" after the LED goes out.
    status = service.status()
    assert status.available is False
    assert status.detail == WEB_CAM_OFF_DETAIL
    assert status.active is False


def test_a_settings_document_that_cannot_be_read_keeps_the_camera_closed(
    camera: FakeCamera,
) -> None:
    """Fail closed: an unreadable document is a *no*, and the reason reaches the caller."""

    def broken() -> Settings:
        raise RuntimeError("settings.json is unreadable")

    frame = WebcamService(broken).capture()

    assert frame.available is False
    assert frame.detail is not None
    assert "could not be read" in frame.detail
    assert camera.open_args == []


def test_importing_the_module_does_not_import_opencv() -> None:
    """Importing the module stays cheap; OpenCV is warmed later, on a background thread.

    Amended in the D1 fix pass (user decision, 2026-10-29): ``create_app`` now warms ``import cv2``
    on a daemon thread at sidecar start, so the "lazy import" rule narrowed rather than vanished —
    the import still never happens at *module* import and still never happens synchronously inside
    the factory. This probe pins the part that survives, and the part that keeps importing
    ``allice_core.app`` cheap; the warm-up's own contract (off the boot path, import-only, one
    thread, failures swallowed) is proved in section (f) with loaders this file controls.
    """
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        cwd=CORE_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False", result.stdout


# ---------------------------------------------------------------------------------------------
# (e) the five routes
# ---------------------------------------------------------------------------------------------


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


def _app(switch: FakeSwitch) -> FastAPI:
    """The production factory, with the camera's clock and pause made instant."""
    clock = FakeClock()
    return create_app(
        settings_provider=switch,
        webcam=WebcamService(switch, clock=clock, wait=_quick_wait(clock)),
        enable_voice=False,
    )


def test_the_five_vision_routes_exist_with_their_verbs() -> None:
    """The surface the tray poll and the vision turn rely on: GET status, four POSTs."""
    app = create_app(settings_provider=FakeSwitch(True), enable_voice=False)

    routes = {
        (route.path, method)
        for route in app.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
    }

    assert VISION_ROUTES.issubset(routes)


def test_create_app_builds_a_camera_that_opens_nothing(camera: FakeCamera) -> None:
    """The service is built unconditionally and the switch is still off: status is a 200."""
    app = create_app(settings_provider=FakeSwitch(False), enable_voice=False)

    assert isinstance(app.state.webcam, WebcamService)
    assert camera.open_args == []


async def test_status_answers_200_with_the_camera_off(camera: FakeCamera) -> None:
    """``cameraActive: false`` + 200 while the switch is off — "off" is a state, not a failure.

    The tray poll treats a non-200 as "the sidecar is unreachable", so this shape is what keeps the
    default icon on a normal off state and lets the two-consecutive-failures rule mean what it says.
    """
    async with _client(_app(FakeSwitch(False))) as client:
        response = await client.get("/vision/status")

    body = response.json()
    assert response.status_code == 200
    assert set(body) == STATUS_KEYS
    assert body["available"] is False
    assert body["detail"] == WEB_CAM_OFF_DETAIL
    assert body["cameraActive"] is False
    assert body["frames"] == 0
    assert camera.open_args == []


async def test_the_status_route_reports_a_clip_that_outlives_the_switch(
    camera: FakeCamera,
) -> None:
    """The tray's own query while a clip outlives the switch: 200, refused, and *busy*.

    Same held window as the service-level test in section (d), read through the route the Rust poll
    actually calls — a truthful service behind a masking route would still paint the wrong icon,
    and a non-200 here would read as "the sidecar is unreachable" instead of "the camera is off".
    """
    switch = FakeSwitch(True)
    clock = FakeClock()
    service = WebcamService(switch, clock=clock, wait=_quick_wait(clock))
    camera.read_gate = threading.Event()
    app = create_app(settings_provider=switch, webcam=service, enable_voice=False)

    async with _client(app) as client:
        recording = asyncio.create_task(client.post("/vision/clip"))
        try:
            assert await asyncio.to_thread(camera.read_entered.wait, 10.0) is True
            switch.set(False)
            for _ in range(5):
                response = await client.get("/vision/status")
                body = response.json()
                assert response.status_code == 200
                assert set(body) == STATUS_KEYS
                assert body["available"] is False
                assert body["detail"] == WEB_CAM_OFF_DETAIL
                assert body["cameraActive"] is True
                assert camera.captures[0].released is False
        finally:
            camera.read_gate.set()
            recorded = (await recording).json()

        released = await client.get("/vision/status")

    assert recorded["available"] is True, recorded["detail"]
    assert recorded["frames"] >= 1
    body = released.json()
    assert released.status_code == 200
    assert body["available"] is False
    assert body["cameraActive"] is False


async def test_a_still_comes_back_as_base64_jpeg_over_the_wire(camera: FakeCamera) -> None:
    """The route's body is exactly the documented six keys, and the image is the JPEG bytes."""
    async with _client(_app(FakeSwitch(True))) as client:
        response = await client.post("/vision/capture")

    body = response.json()
    assert response.status_code == 200
    assert set(body) == CAPTURE_KEYS
    assert body["available"] is True
    assert body["detail"] is None
    assert base64.b64decode(body["image"]) == FAKE_JPEG
    assert (body["width"], body["height"]) == (640, 480)
    assert body["capturedAt"].endswith("Z")
    assert camera.captures[0].released is True


async def test_a_clip_is_recorded_and_its_path_returned_over_the_wire(camera: FakeCamera) -> None:
    """``POST /vision/clip``: five seconds, a real file under the data home, its absolute path."""
    async with _client(_app(FakeSwitch(True))) as client:
        response = await client.post("/vision/clip")

    body = response.json()
    assert response.status_code == 200
    assert set(body) == CLIP_KEYS
    assert body["available"] is True
    assert body["durationSeconds"] == CLIP_SECONDS
    assert body["frames"] == 5
    path = Path(body["path"])
    assert path.is_absolute()
    assert path.is_relative_to(paths.clips_dir())
    assert path.exists()


async def test_the_watch_holds_the_camera_over_the_wire(camera: FakeCamera) -> None:
    """Start → status says ``cameraActive: true`` with growing frames → stop releases it."""
    app = _app(FakeSwitch(True))
    async with _client(app) as client:
        started = (await client.post("/vision/watch")).json()
        assert set(started) == STATUS_KEYS
        assert started["available"] is True
        assert started["cameraActive"] is True

        for _ in range(500):
            status = (await client.get("/vision/status")).json()
            if status["frames"] >= 2:
                break
            await asyncio.sleep(0.005)
        assert status["cameraActive"] is True
        assert status["frames"] >= 2

        stopped = (await client.post("/vision/watch/stop")).json()

    assert set(stopped) == STATUS_KEYS
    assert stopped["available"] is True
    assert stopped["cameraActive"] is False
    assert stopped["frames"] >= 2
    assert camera.captures[0].released is True


async def test_every_vision_route_answers_available_false_with_the_webcam_off(
    camera: FakeCamera,
) -> None:
    """The accept line's switch clause, over HTTP: five routes, five refusals, no device."""
    app = _app(FakeSwitch(False))
    async with _client(app) as client:
        capture = (await client.post("/vision/capture")).json()
        clip = (await client.post("/vision/clip")).json()
        watch = (await client.post("/vision/watch")).json()
        stop = (await client.post("/vision/watch/stop")).json()
        status = (await client.get("/vision/status")).json()

    for body in (capture, clip, watch, stop, status):
        assert body["available"] is False
        assert body["detail"] == WEB_CAM_OFF_DETAIL
    # The device-specific fields stay at their empty values rather than inventing a frame.
    assert capture["image"] is None
    assert (capture["width"], capture["height"]) == (0, 0)
    assert clip["path"] is None
    assert clip["frames"] == 0
    assert watch["cameraActive"] is False
    assert status["cameraActive"] is False
    assert camera.open_args == []


# ---------------------------------------------------------------------------------------------
# (f) the background OpenCV warm-up (the D1 fix pass)
# ---------------------------------------------------------------------------------------------


def _warm_up_threads() -> list[threading.Thread]:
    """Every live thread named after the warm-up — a leaked second one shows up here."""
    return [worker for worker in threading.enumerate() if worker.name == WARMUP_THREAD_NAME]


def test_create_app_does_not_wait_for_the_warm_up() -> None:
    """A blocked import cannot hold the factory: ``create_app`` returns with the gate still shut.

    The loader blocks on a gate that only the ``finally`` below opens, so a factory that awaited the
    warm-up could not return at all. That is the assertion — "prompt against an import that never
    finishes" — not a timing threshold that a slow machine could trip.
    """
    entered = threading.Event()
    release = threading.Event()

    def blocked_import() -> None:
        entered.set()
        release.wait(timeout=30.0)

    warmup = OpenCvWarmup(blocked_import)
    worker: threading.Thread | None = None
    try:
        started = time.perf_counter()
        app = create_app(
            settings_provider=FakeSwitch(True),
            enable_voice=False,
            opencv_warmup=warmup,
        )
        elapsed = time.perf_counter() - started

        assert elapsed < 2.0, elapsed  # the gate is still shut, so nothing waited for it
        assert entered.wait(timeout=5.0) is True  # but the import really did start
        worker = warmup.thread
        assert worker is not None and worker.is_alive()
        # Daemon + a name: a test run or a quit is never held open, and a dump says what it is.
        assert worker.daemon is True
        assert worker.name == WARMUP_THREAD_NAME
        assert app.state.opencv_warmup is warmup
    finally:
        release.set()
        worker = warmup.thread
        if worker is not None:
            worker.join(timeout=10.0)
    assert worker is not None and worker.is_alive() is False


async def test_a_failing_warm_up_is_one_log_line_and_leaves_the_app_healthy(
    camera: FakeCamera,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing DLL / corrupt wheel is swallowed: boot, the routes and a still all still work."""
    calls: list[int] = []

    def broken_import() -> None:
        calls.append(1)
        raise OSError("the cv2 DLLs could not be loaded")

    caplog.set_level(logging.WARNING, logger="allice_core.vision.webcam")
    warmup = OpenCvWarmup(broken_import)
    app = create_app(
        settings_provider=FakeSwitch(True),
        enable_voice=False,
        opencv_warmup=warmup,
    )
    worker = warmup.thread
    assert worker is not None
    worker.join(timeout=10.0)

    assert worker.is_alive() is False
    assert calls == [1]  # one attempt: the thread ends, so there is no retry loop to count
    failures = [record for record in caplog.records if "warm-up failed" in record.getMessage()]
    assert len(failures) == 1, [record.getMessage() for record in caplog.records]
    assert "the cv2 DLLs could not be loaded" in failures[0].getMessage()

    # The app is healthy, and the camera behaves exactly as it did before the warm-up existed:
    # status is a 200 read, and the next still is the one that imports cv2 (here: the fake).
    async with _client(app) as client:
        status = await client.get("/vision/status")
    assert status.status_code == 200
    frame = app.state.webcam.capture()
    assert frame.available is True, frame.detail


def test_two_apps_share_one_warm_up_and_spawn_one_thread() -> None:
    """A second app in one process starts nothing: no competing import, no extra thread."""
    held = threading.Event()
    calls: list[int] = []

    def held_import() -> None:
        calls.append(1)
        held.wait(timeout=30.0)

    warmup = OpenCvWarmup(held_import)
    # A warm-up another test left running would make the counts below ambiguous; land it first.
    for leftover in _warm_up_threads():
        leftover.join(timeout=120.0)
    before = len(_warm_up_threads())
    assert before == 0
    try:
        first = create_app(
            settings_provider=FakeSwitch(True),
            enable_voice=False,
            opencv_warmup=warmup,
        )
        _until(lambda: len(calls) == 1)
        second = create_app(
            settings_provider=FakeSwitch(True),
            enable_voice=False,
            opencv_warmup=warmup,
        )

        assert first.state.opencv_warmup is warmup
        assert second.state.opencv_warmup is warmup
        assert warmup.start() is None  # a third start is a no-op too
        assert len(_warm_up_threads()) - before == 1
    finally:
        held.set()
        for worker in _warm_up_threads():
            worker.join(timeout=10.0)
    assert calls == [1]  # no second import body ran while the first was blocked
    assert len(_warm_up_threads()) == before  # nothing leaked past the joins


def test_the_warm_up_is_started_even_with_the_webcam_switched_off() -> None:
    """The switch is never consulted: warming is an import, not a decision to open the camera.

    ``create_app`` starts the process-wide warm-up by default. A document with ``webcam: false``
    still gets it, because reading the switch here would be a permission read at boot (the switch
    belongs to ``capture``), and because a person who turns the camera on five minutes later should
    not be the one who pays for the import.
    """
    app = create_app(settings_provider=FakeSwitch(False), enable_voice=False)

    assert app.state.opencv_warmup is DEFAULT_OPENCV_WARMUP
    worker = DEFAULT_OPENCV_WARMUP.thread
    assert worker is not None
    worker.join(timeout=120.0)
    assert worker.is_alive() is False


def test_the_default_warm_up_imports_opencv_and_opens_no_device() -> None:
    """The production loader is the import and nothing else: the fake ``cv2`` records no open.

    Run in a fresh interpreter, because the warm-up is one per process: only a process that has not
    warmed anything can show what the *default* loader does. The fake module's ``VideoCapture``
    records and raises, so a device open during the warm-up would make this probe fail loudly rather
    than merely report a slower boot.
    """
    result = subprocess.run(
        [sys.executable, "-c", _WARMUP_PROBE],
        cwd=CORE_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "warm=True cv2=True opened=0", result.stdout
