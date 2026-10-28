"""Screen capture: physical-pixel geometry, PNG bytes in memory, and nothing written to disk.

**Units.** Every rectangle this module reports is a **physical** pixel with the virtual desktop's
top-left as the origin, in the same frame :mod:`allice_core.control.uia` reports element rectangles
and :mod:`allice_core.control.input` accepts coordinates. ``control/__init__.py`` made the process
per-monitor DPI aware before ``mss`` was imported, otherwise a 150 % display would be captured at a
virtualised size and a click at the same coordinate would miss.

**Monitors.** ``mss`` numbers the displays ``1..n`` and puts the union of every display at index
``0``. A capture carries the rectangle it actually used, so a later grounding step can map a pixel
in the image back to a screen coordinate with :data:`Capture.monitor` — never by assuming the
origin is ``(0, 0)``. That assumption is exactly wrong on this machine, where display 2 starts at
``x = 1920``.

**Bytes, never a file.** ``mss.tools.to_png`` returns a PNG ``bytes`` object when it is not given an
``output`` path, and this module never gives it one. A screenshot of whatever is on screen is the
most sensitive thing the control stack touches; spooling it to a temp file in the data home would
leave it there for a backup or a crash dump to find, so the payload stays in memory and is handed
straight to the vision call.

**One worker, bounded.** ``mss`` is fast but it owns a device context per session, and a display
driver that stops answering must not park a task forever. Every capture runs on the single
module-level worker below with :data:`CAPTURE_TIMEOUT_SECONDS`; on a timeout the worker is abandoned
and replaced (the same discipline as :mod:`allice_core.control.uia`), and the caller gets
``status="timeout"`` rather than a hung task.

**Degrade as data.** :func:`capture` is the primitive and raises :class:`ScreenUnavailable` for a
monitor that does not exist. :func:`capture_screen` is the async tool boundary: it turns that typed
error — and a missing backend — into ``Observation(status="unavailable")`` with
``data["available"] = False`` and an honest detail, exactly like the memory routes answer
``available: false`` instead of failing the request.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Final, TypedDict, cast

from allice_core.control.capabilities import Capability
from allice_core.control.redact import redact_text
from allice_core.control.registry import Observation

__all__ = [
    "CAPABILITIES",
    "CAPTURE_TIMEOUT_DETAIL",
    "CAPTURE_TIMEOUT_SECONDS",
    "Capture",
    "MonitorRect",
    "ScreenUnavailable",
    "capture",
    "capture_screen",
]

logger = logging.getLogger(__name__)

#: The capability a capture exercises. A ``ToolSpec`` wrapping :func:`capture_screen` declares this
#: set, and ``policy_for`` refuses it while ``permissions.screenCapture`` is off (node 3.4 c).
CAPABILITIES: Final[frozenset[Capability]] = frozenset({"screen.capture"})

#: How long one capture may take before its worker is abandoned and replaced.
CAPTURE_TIMEOUT_SECONDS: Final = 5.0

#: What a timed-out capture's detail says; kept here so the planner's advice and the tests agree.
CAPTURE_TIMEOUT_DETAIL: Final = (
    "the screen did not answer the capture in time; the worker was abandoned and replaced"
)


class MonitorRect(TypedDict):
    """A display's rectangle in physical pixels, as ``mss`` reports it."""

    left: int
    top: int
    width: int
    height: int


class Capture(TypedDict):
    """One screenshot, complete enough to hand to the vision call and to click back into.

    ``monitor`` is the rectangle that was grabbed: ``left``/``top`` are screen coordinates, so a
    target at image pixel ``(u, v)`` is the screen pixel ``(monitor.left + u, monitor.top + v)``.
    """

    png: bytes
    width: int
    height: int
    monitor: MonitorRect


class ScreenUnavailable(RuntimeError):
    """No such monitor, no display session, or ``mss`` could not produce a PNG."""


class _Worker:
    """The single thread every capture runs on, replaceable after a timeout.

    ``mss`` opens a device context per session and is not safe to fan across threads; a session
    that wedges cannot be interrupted from Python. The pool is created on first use, and a timed-out
    job is abandoned rather than waited on, so the next capture never queues behind a stuck one.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self._generation = 0

    @property
    def generation(self) -> int:
        """How many pools have been used; it grows by one per timeout (the swap is observable)."""
        with self._lock:
            return self._generation

    def _current(self) -> ThreadPoolExecutor:
        """The live pool, created on first use."""
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="screen-worker"
                )
            return self._pool

    async def run(self, job: Callable[[], object], *, timeout: float) -> object:
        """Run ``job`` on the worker; raise ``TimeoutError`` after abandoning a stuck one."""
        pool = self._current()
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(pool, job)
        try:
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            self._abandon(pool)
            raise

    def _abandon(self, pool: ThreadPoolExecutor) -> None:
        """Retire a pool whose only worker is stuck, and count the swap."""
        with self._lock:
            if self._pool is not pool:  # pragma: no cover - only a timeout swaps a pool
                return
            self._pool = None
            self._generation += 1
        logger.warning("a screen capture timed out; the worker thread was abandoned and replaced")
        pool.shutdown(wait=False, cancel_futures=True)


_worker: Final = _Worker()


def capture(monitor: int = 0) -> Capture:
    """Grab one monitor and return its PNG bytes and geometry — blocking, no file written.

    Args:
        monitor: ``0`` for the union of every display, ``1..n`` for one display.

    Returns:
        :data:`Capture` with the PNG bytes, the pixel width/height, and the grabbed rectangle.

    Raises:
        ScreenUnavailable: the monitor does not exist, there is no display session, or the backend
            produced no PNG. This is the typed error :func:`capture_screen` turns into data.
    """
    return _capture_job(monitor)


async def capture_screen(monitor: int = 0) -> Observation:
    """Capture one monitor as the async tool boundary (node 3.4 a-d).

    Returns:
        ``Observation(status="ok")`` with ``data`` = the :data:`Capture` fields plus ``available``,
        ``byteSize`` and ``durationMs``. ``png`` is the raw PNG — the grounding call's payload — and
        the byte size is in the summary so the cost of a vision request is a measured number rather
        than a guess. A missing monitor or backend is ``status="unavailable"`` with
        ``available: False`` and the reason; a stuck capture is ``status="timeout"``.
    """
    if isinstance(monitor, bool) or not isinstance(monitor, int) or monitor < 0:
        return Observation(
            status="error",
            summary="invalid capture arguments",
            detail=f"monitor must be a non-negative integer, not {monitor!r}",
        )
    started = time.perf_counter()
    try:
        result = await _worker.run(
            functools.partial(_capture_job, monitor),
            timeout=CAPTURE_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        return Observation(
            status="timeout",
            summary=f"capturing monitor {monitor} timed out after {CAPTURE_TIMEOUT_SECONDS:g} s",
            detail=CAPTURE_TIMEOUT_DETAIL,
            data={"available": False, "monitor": monitor},
        )
    except ScreenUnavailable as exc:
        return Observation(
            status="unavailable",
            summary=f"monitor {monitor} is not available",
            detail=redact_text(str(exc)),
            data={"available": False, "monitor": monitor},
        )
    except Exception as exc:
        # A missing DLL, a locked session or a driver error: data for the planner, not a crash.
        logger.debug("screen capture failed", exc_info=True)
        return Observation(
            status="unavailable",
            summary="screen capture is unavailable",
            detail=redact_text(f"{type(exc).__name__}: {exc}"),
            data={"available": False, "monitor": monitor},
        )
    shot = cast(Capture, result)
    png = shot["png"]
    return Observation(
        status="ok",
        summary=(
            f"captured monitor {monitor}: {shot['width']}x{shot['height']} px, "
            f"{len(png)} PNG bytes"
        ),
        data={
            **shot,
            "available": True,
            "byteSize": len(png),
            "durationMs": _elapsed_ms(started),
        },
    )


# ---------------------------------------------------------------------------- blocking job
# Everything below runs on the capture worker. It is the only place that imports mss.


def _capture_job(monitor: int) -> Capture:
    """Grab ``monitor`` with one short-lived ``mss`` session and render it to PNG bytes.

    ``MSS`` is used instead of the ``mss.mss()`` alias because that alias emits a
    ``DeprecationWarning`` on mss 10.2 (measured); it is the same session class. The import is
    function-local so importing this module loads no capture DLL and no device context.

    Raises:
        ScreenUnavailable: the monitor index is outside ``0..len(monitors)-1``, or no PNG came back.
    """
    from mss import MSS
    from mss.tools import to_png

    with MSS() as session:
        monitors = list(session.monitors)
        if monitor < 0 or monitor >= len(monitors):
            displays = max(0, len(monitors) - 1)
            raise ScreenUnavailable(
                f"monitor {monitor} does not exist; this desktop has {displays} display(s) "
                "and monitor 0 is their union"
            )
        rect = monitors[monitor]
        shot = session.grab(rect)
        png = to_png(shot.rgb, shot.size)
        if not isinstance(png, bytes):
            raise ScreenUnavailable("the capture backend produced no PNG bytes")
        return Capture(
            png=png,
            width=int(shot.width),
            height=int(shot.height),
            monitor=MonitorRect(
                left=int(rect["left"]),
                top=int(rect["top"]),
                width=int(rect["width"]),
                height=int(rect["height"]),
            ),
        )


def _elapsed_ms(started: float) -> float:
    """Milliseconds since ``started``, rounded for a JSON-friendly observation."""
    return round((time.perf_counter() - started) * 1000.0, 1)
