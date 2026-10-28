"""The UIA layer: one serialized worker, a bounded wait, and a compact view of a window's tree.

Backend decision (node 3.1): **pywinauto 0.6.9 with ``backend="uia"``**. It was measured on this
machine rather than assumed — ``Desktop(backend="uia").windows()`` listed 6 top-level windows, a
live Notepad resolved 26 descendants, and both a ``set_edit_text``/``get_value`` round trip and a
``click_input`` on its File menu worked. The sanctioned ``uiautomation`` fallback was not needed, so
this module imports exactly one library, and only inside the call that needs it.

Three rules shape everything here.

**UIA is COM, so exactly one thread touches it.** Every call runs on one
``ThreadPoolExecutor(max_workers=1)`` job. The worker thread enters an STA apartment with
``CoInitializeEx`` on its first job and keeps it for the thread's whole life — uninitialising
between jobs tears the apartment down under pywinauto's thread-local UIA client, which was measured
to make the second tree walk return a silently truncated tree (see :func:`_in_apartment`). Fanning
UIA work across threads is how two turns deadlock inside comtypes, and ``asyncio.to_thread`` at
large would do exactly that.

**A wedged window cannot be cancelled, only abandoned.** :data:`UIA_TIMEOUT_SECONDS` bounds every
call with ``asyncio.wait_for``. When it fires the returned future is cancelled, but the worker
thread is *still inside the COM call* — Windows offers no way to interrupt it. So the pool is
abandoned (``shutdown(wait=False)``) and a fresh one is created for the next call: nothing is queued
behind the stuck job, and the next call does not inherit the stall. The abandoned thread stays
parked until the window answers or the process exits; that cost is the honest price of not being
able to kill a blocked UIA call, and it is why this module reports ``status="timeout"`` instead of
pretending it cancelled anything.

**Failure is data.** No function here raises into the planner: a missing window, an unreachable
control and a timed-out call all come back as an ``Observation`` whose detail is redacted by
:func:`allice_core.control.redact.redact_text`.

Units: every rectangle is a **physical** pixel, in screen coordinates, exactly as UIA reports it.
``control/__init__.py`` has already made the process per-monitor DPI aware before this module is
imported, which is what keeps those numbers comparable with the input and capture layers.
"""

from __future__ import annotations

import asyncio
import ctypes
import functools
import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Final, TypedDict

from allice_core.control.redact import redact_text
from allice_core.control.registry import Observation

__all__ = [
    "MAX_TREE_DEPTH",
    "MAX_TREE_LINES",
    "UIA_TIMEOUT_DETAIL",
    "UIA_TIMEOUT_SECONDS",
    "Rect",
    "WindowInfo",
    "escape_keys",
    "uia_click",
    "uia_get_text",
    "uia_set_text",
    "uia_tree",
    "uia_windows",
]

logger = logging.getLogger(__name__)

#: How long one UIA call may take before it is abandoned (node 3.2 e, and the plan's Implementation
#: Notes). Eight seconds is long enough for a busy app to answer a tree walk and short enough that a
#: wedged window does not park a task for a minute; the worker is replaced, never waited on.
UIA_TIMEOUT_SECONDS: Final = 8.0

#: What a timed-out call's detail says. Kept as a constant so the planner's re-planning advice and
#: the tests agree on the wording.
UIA_TIMEOUT_DETAIL: Final = (
    "the window did not answer UIA in time; the call was abandoned and the worker replaced "
    "(a blocked COM call cannot be cancelled)"
)

#: Default tree budget: 200 lines (node 3.2 b) of at most 80 characters per name/automation id.
MAX_TREE_LINES: Final = 200
MAX_TREE_DEPTH: Final = 6

#: Longest quoted name or automation id in one tree line.
MAX_FIELD_CHARS: Final = 80

#: Container control types. An unnamed container with no automation id is *collapsed*: it spends no
#: line of the budget and its children are rendered at its own depth, so a corridor of anonymous
#: panes cannot crowd the controls a planner needs to see.
_CONTAINER_TYPES: Final = frozenset({"Window", "Pane", "Group", "Custom"})

#: Control types a locator prefers on a substring match: the ones a person would mean by name.
_INTERACTIVE_TYPES: Final = frozenset(
    {
        "Button",
        "CheckBox",
        "ComboBox",
        "Document",
        "Edit",
        "Hyperlink",
        "ListItem",
        "MenuItem",
        "RadioButton",
        "SplitButton",
        "TabItem",
        "TreeItem",
    }
)

#: ``COINIT_APARTMENTTHREADED``: the apartment comtypes/pywinauto expect on a worker thread.
_COINIT_APARTMENTTHREADED: Final = 0x2

#: Per-thread marker for "this worker thread already entered its apartment" (see ``_in_apartment``).
_apartment: Final = threading.local()


class Rect(TypedDict):
    """A rectangle in physical screen pixels, screen origin at the top-left."""

    left: int
    top: int
    right: int
    bottom: int


class WindowInfo(TypedDict):
    """One top-level window, as ``uia_windows`` reports it."""

    title: str
    pid: int
    class_name: str
    rect: Rect


class _TargetMissing(RuntimeError):
    """No window or control matched what the caller asked for (never reaches the planner)."""


#: Characters ``type_keys`` reads as a modifier or the start of a key name, and that therefore have
#: to be sent inside braces to arrive as themselves.
_TYPED_SPECIALS: Final = frozenset("+^%~(){}[]")


def escape_keys(text: str) -> str:
    """Escape ``type_keys``' metacharacters so literal text is typed literally.

    ``type_keys`` parses its argument: ``^`` holds Ctrl, ``+`` Shift, ``%`` Alt, ``~`` Enter, and
    ``{…}`` names a key. Typing a user's text without this would silently drop those characters or
    press keys nobody asked for — in a text field that is corruption, not a cosmetic bug. Newlines
    and tabs are left alone because pywinauto already maps them to Enter and Tab.
    """
    return "".join(f"{{{char}}}" if char in _TYPED_SPECIALS else char for char in text)


class _Worker:
    """The single thread every UIA call runs on, replaceable after a timeout.

    The pool is created on first use, so importing this module costs no thread and no COM. A
    timed-out call replaces the pool rather than reusing it: ``shutdown(wait=False)`` lets the
    wedged job keep running on its own thread (nothing else is submitted to it) and the next call
    gets a clean one. See the module docstring for why cancellation is impossible.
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
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia-worker")
            return self._pool

    async def run(self, job: Callable[[], object], *, timeout: float) -> object:
        """Run ``job`` on the worker and return its result, or raise ``TimeoutError``.

        Raises:
            TimeoutError: the job did not finish within ``timeout``. The pool is replaced before the
                exception leaves this method, so the caller's next call is not queued behind it.
        """
        pool = self._current()
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(pool, _in_apartment(job))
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
        logger.warning("a UIA call timed out; the worker thread was abandoned and replaced")
        # ``cancel_futures`` drops anything queued behind the stuck job: it would time out anyway.
        pool.shutdown(wait=False, cancel_futures=True)


_worker: Final = _Worker()


def _in_apartment(job: Callable[[], object]) -> Callable[[], object]:
    """Wrap ``job`` so it runs inside an STA apartment on the worker thread.

    ``CoInitializeEx`` is per thread, so the *thread* enters its apartment once — on the first job
    it runs — and leaves it when the thread dies (a pool is discarded after a timeout, which is
    also when its thread may go away).

    **Why not uninitialise after every job.** Measured, not assumed: with
    ``CoInitializeEx … CoUninitialize`` around each call, the *second* tree walk on the same worker
    silently returned a partial tree — Notepad's ``TitleBar``/``MenuBar`` and the edit control's
    scroll bars vanished while the call still reported success. pywinauto keeps its
    ``CUIAutomation`` client in a thread-local cache that survives ``CoUninitialize``, so the next
    job used a COM object from a torn-down apartment and got truncated results with no error. An
    apartment that lives as long as its dedicated thread is both the documented COM pattern and the
    only one that keeps that cache valid.

    A thread that is already in an apartment returns ``S_FALSE``; one in a different apartment mode
    returns ``RPC_E_CHANGED_MODE``. Both are "already initialised" for our purposes, so the flag is
    set either way and no attribute error can escape.
    """

    @functools.wraps(job)
    def entered() -> object:
        if not getattr(_apartment, "initialized", False):
            ole32 = _ole32()
            if ole32 is not None:
                try:
                    ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
                except (AttributeError, OSError):  # pragma: no cover - no OLE on this build
                    logger.debug("CoInitializeEx failed; continuing without an STA apartment")
            _apartment.initialized = True
        return job()

    return entered


def _ole32() -> Any:
    """``ctypes.windll.ole32``, or ``None`` where the platform has no ``windll``."""
    windll = getattr(ctypes, "windll", None)
    return None if windll is None else getattr(windll, "ole32", None)


def _desktop() -> Any:
    """A fresh UIA desktop handle.

    The import lives here on purpose: importing :mod:`allice_core.control.uia` must not load
    pywinauto (whose import initialises comtypes), so a chat-only session never pays for it. The
    handle is cheap and is never cached across calls — ``Desktop`` is a thin facade over the UIA
    root element, and caching a wrapper is what makes a stale element survive a window closing.
    """
    from pywinauto import Desktop

    return Desktop(backend="uia")


async def uia_windows() -> Observation:
    """List every top-level window (node 3.2 a).

    Returns:
        ``Observation(status="ok")`` with ``data["windows"]`` a list of
        ``{title, pid, class_name, rect}``, in the desktop's Z-order: the foreground application
        first. ``rect`` is physical pixels with ``left``/``top``/``right``/``bottom``.
    """
    return await _run("list top-level windows", _windows_job)


async def uia_tree(
    window: str,
    max_lines: int = MAX_TREE_LINES,
    max_depth: int = MAX_TREE_DEPTH,
) -> Observation:
    """Render one window's UIA tree as ``ControlType "name" [auto_id] (x,y,w,h)`` lines.

    Args:
        window: The window's title — case-insensitive, exactly or as a substring.
        max_lines: Line budget (node 3.2 b's 200). A tree that would be longer is cut and flagged.
        max_depth: Levels below the window that are expanded (3.2 b's 6).

    Returns:
        ``Observation(status="ok")`` with ``data["lines"]``, ``data["lineCount"]``,
        ``data["truncated"]`` and ``data["window"]`` (the title actually resolved).
        ``tree_unusable`` is set when the tree has fewer than three lines or not one named control,
        which is the signal the grounding policy reads (node 4.2). A window that does not exist is
        ``status="error"`` with the reason — never an exception.
    """
    lines = max(1, int(max_lines))
    depth = max(0, int(max_depth))
    return await _run(
        f"read the UIA tree of {window!r}",
        lambda: _tree_job(window, lines, depth),
    )


async def uia_set_text(window: str, control: str, text: str) -> Observation:
    """Write ``text`` into one control, preferring the ValuePattern over synthetic keys.

    The ValuePattern path (``set_edit_text``) is atomic and needs no focus; ``type_keys`` is the
    documented fallback for a control that does not expose it (a ``Document``-typed editor, a
    custom-drawn field), and it types at the caret, so it appends rather than replaces. Which path
    ran is reported in ``data["path"]`` — node 3.2 c requires that record rather than a claim.

    Args:
        window: The window's title (exactly or as a substring, case-insensitive).
        control: The control's automation id, exact name, or a substring of its name.
        text: The text to write. Not clipped: a document is allowed to be long.
    """
    return await _run(
        f"write into {control!r} in {window!r}",
        lambda: _set_text_job(window, control, text),
    )


async def uia_get_text(window: str, control: str) -> Observation:
    """Read one control's text: ``data["text"]``.

    The ValuePattern is tried first (what an ``Edit``/``Document`` exposes), then the accessible
    name, which is what a button or a menu item has. An unreadable control is ``status="error"``.
    """
    return await _run(
        f"read {control!r} in {window!r}",
        lambda: _get_text_job(window, control),
    )


async def uia_click(window: str, control: str) -> Observation:
    """Click one control with a real mouse event (``click_input``), after focusing its window.

    ``control`` names the target the way a planner would: an automation id, an exact name, or a
    substring — the pair ``(window, control)`` is the locator the planner's tool schema carries
    (node 3.6's ``{window, control}`` example). ``data["rect"]`` is where the click landed, in
    physical pixels, so a mis-click is diagnosable from the audit row.
    """
    return await _run(
        f"click {control!r} in {window!r}",
        lambda: _click_job(window, control),
    )


async def _run(
    summary: str,
    job: Callable[[], object],
    *,
    timeout: float = UIA_TIMEOUT_SECONDS,
) -> Observation:
    """Run one blocking job on the UIA worker and turn every outcome into an ``Observation``.

    A job returns its own ``Observation`` (it is the only place that knows what it did); anything a
    job raises becomes ``timeout`` (with :data:`UIA_TIMEOUT_DETAIL`), ``error`` with a redacted
    detail, or — for a locator that matched nothing — ``error`` carrying the reason as its summary.
    """
    started = time.perf_counter()
    try:
        result = await _worker.run(job, timeout=timeout)
    except TimeoutError:
        return Observation(
            status="timeout",
            summary=f"{summary} timed out after {timeout:g} s",
            detail=UIA_TIMEOUT_DETAIL,
            data={"timeoutSeconds": timeout},
        )
    except _TargetMissing as exc:
        reason = str(exc)
        return Observation(status="error", summary=reason, detail=redact_text(reason))
    except Exception as exc:  # a COM failure is data, never a crash in the planner
        logger.debug("UIA call %r failed", summary, exc_info=True)
        return Observation(
            status="error",
            summary=f"{summary} failed",
            detail=redact_text(f"{type(exc).__name__}: {exc}"),
            data={"durationMs": round((time.perf_counter() - started) * 1000.0, 1)},
        )
    if isinstance(result, Observation):
        return result
    return Observation(status="ok", summary=summary, data={"result": result})


# ---------------------------------------------------------------------------- blocking jobs
# Everything below runs on the worker thread and may touch COM. None of it is public.


def _windows_job() -> Observation:
    """Enumerate every top-level window, skipping any that closes mid-walk."""
    windows: list[WindowInfo] = []
    for wrapper in _desktop().windows():
        title = _text_of(wrapper, "window_text")
        if title is None:  # the window vanished between enumeration and reading it
            continue
        windows.append(
            WindowInfo(
                title=title,
                pid=_int_of(wrapper, "process_id"),
                class_name=_text_of(wrapper, "class_name") or "",
                rect=_rect_of(wrapper.element_info),
            )
        )
    return Observation(
        status="ok",
        summary=f"{len(windows)} top-level window{'s' if len(windows) != 1 else ''}",
        data={"windows": windows},
    )


def _tree_job(window: str, max_lines: int, max_depth: int) -> Observation:
    """Render the tree of ``window`` within the line and depth budgets."""
    wrapper = _find_window(window)
    title = _text_of(wrapper, "window_text") or window
    root = wrapper.element_info
    lines: list[str] = [_line(root, 0)]
    # Only *descendants* count as content: a window that shows its own title and nothing inside is
    # exactly the custom-drawn case the grounding policy exists for (node 4.2).
    named = 0
    truncated = False

    def walk(node: Any, depth: int) -> None:
        """Depth-first, document order; a hit budget stops the whole walk."""
        nonlocal named, truncated
        if depth > max_depth or truncated:
            return
        try:
            children = node.children()
        except Exception:  # a container that dies or refuses enumeration is not fatal
            logger.debug("could not enumerate a container's children", exc_info=True)
            return
        for child in children:
            if len(lines) >= max_lines:
                truncated = True
                return
            info = child.element_info
            name = str(getattr(info, "name", "") or "").strip()
            automation_id = str(getattr(info, "automation_id", "") or "").strip()
            control_type = str(getattr(info, "control_type", "") or "")
            if not name and not automation_id and control_type in _CONTAINER_TYPES:
                # Collapse: an anonymous pane spends no line, its children take its depth.
                walk(child, depth)
                continue
            lines.append(_line(info, depth))
            named += 1 if name else 0
            walk(child, depth + 1)

    walk(wrapper, 1)

    unusable = len(lines) < 3 or named == 0
    summary = f'{len(lines)} UIA lines from "{title}"'
    if truncated:
        summary += f" (cut at {max_lines} lines)"
    return Observation(
        status="ok",
        summary=summary,
        data={
            "window": title,
            "lines": lines,
            "lineCount": len(lines),
            "truncated": truncated,
        },
        tree_unusable=unusable,
    )


def _set_text_job(window: str, control: str, text: str) -> Observation:
    """Write into a control through ``set_edit_text``, falling back to ``type_keys``."""
    wrapper = _find_window(window)
    node = _find_control(wrapper, control)
    _focus(node)
    path = "set_edit_text"
    try:
        node.set_edit_text(text)
    except Exception:
        # No ValuePattern (a Document-typed editor, a custom-drawn field): type it instead. This is
        # the documented fallback, not a workaround - it appends at the caret.
        logger.debug("set_edit_text was refused; falling back to type_keys", exc_info=True)
        path = "type_keys"
        node.type_keys(escape_keys(text), with_spaces=True, set_foreground=True)
    return Observation(
        status="ok",
        summary=f'wrote {len(text)} character(s) into "{control}" via {path}',
        data={
            "window": _text_of(wrapper, "window_text") or window,
            "control": control,
            "path": path,
            "chars": len(text),
        },
    )


def _get_text_job(window: str, control: str) -> Observation:
    """Read a control's value, falling back to its accessible name."""
    wrapper = _find_window(window)
    node = _find_control(wrapper, control)
    try:
        text = str(node.get_value())
    except Exception:
        logger.debug("get_value was refused; reading the accessible name instead", exc_info=True)
        name = _text_of(node, "window_text")
        if name is None:
            raise _TargetMissing(f'"{control}" has no readable value') from None
        text = name
    return Observation(
        status="ok",
        summary=f'read {len(text)} character(s) from "{control}"',
        data={
            "window": _text_of(wrapper, "window_text") or window,
            "control": control,
            "text": text,
        },
    )


def _click_job(window: str, control: str) -> Observation:
    """Focus the window, then click the control with a real mouse event."""
    wrapper = _find_window(window)
    node = _find_control(wrapper, control)
    rect = _rect_of(node.element_info)
    _focus(wrapper)
    node.click_input()
    return Observation(
        status="ok",
        summary=f'clicked "{control}" in "{_text_of(wrapper, "window_text") or window}"',
        data={
            "window": _text_of(wrapper, "window_text") or window,
            "control": control,
            "rect": rect,
            "clicked": True,
        },
    )


def _find_window(title: str) -> Any:
    """Resolve a window by title: exact match first, then the first substring match.

    Raises:
        _TargetMissing: nothing matched, which is the planner's cue to look again.
    """
    needle = title.strip().casefold()
    if not needle:
        raise _TargetMissing("no window title was given")
    windows = _desktop().windows()
    exact: list[Any] = []
    partial: list[Any] = []
    for wrapper in windows:
        text = _text_of(wrapper, "window_text")
        if text is None:
            continue
        folded = text.strip().casefold()
        if folded == needle:
            exact.append(wrapper)
        elif needle in folded:
            partial.append(wrapper)
    if exact:
        return exact[0]
    if partial:
        return partial[0]
    raise _TargetMissing(f"no top-level window matches {title!r}")


def _find_control(window: Any, control: str) -> Any:
    """Resolve a control inside ``window`` by automation id, exact name, then name substring.

    The precedence matters: an automation id is stable across languages and renames, an exact name
    is what the tree shows, and a substring is the planner's convenience. On a substring tie the
    first *interactive* control wins (a button before the static label that repeats its text) and
    tree order decides after that.

    Raises:
        _TargetMissing: the window has no such control.
    """
    needle = control.strip().casefold()
    if not needle:
        raise _TargetMissing("no control was given")
    nodes = window.descendants()
    for attribute in ("automation_id", "name"):
        for node in nodes:
            if str(getattr(node.element_info, attribute, "") or "").casefold() == needle:
                return node
    interactive: list[Any] = []
    named: list[Any] = []
    for node in nodes:
        info = node.element_info
        haystack = str(getattr(info, "name", "") or "").casefold()
        if needle not in haystack:
            continue
        named.append(node)
        if str(getattr(info, "control_type", "") or "") in _INTERACTIVE_TYPES:
            interactive.append(node)
    if interactive:
        return interactive[0]
    if named:
        return named[0]
    raise _TargetMissing(f'no control matching "{control}" is inside this window')


def _focus(node: Any) -> None:
    """Best-effort focus: a window that refuses it is still clickable, so this never raises."""
    try:
        node.set_focus()
    except Exception:
        logger.debug("set_focus was refused; continuing without it", exc_info=True)


def _line(info: Any, depth: int) -> str:
    """One compact tree line: ``ControlType "name" [auto_id] (x,y,w,h)``, clipped and quoted."""
    left, top, right, bottom = _bounds(info)
    control_type = str(getattr(info, "control_type", "") or "Unknown")
    name = _clip(_one_line(str(getattr(info, "name", "") or "")))
    automation_id = _clip(_one_line(str(getattr(info, "automation_id", "") or "")))
    return (
        f"{'  ' * depth}{control_type} "
        f'"{name}" [{automation_id}] '
        f"({left},{top},{right - left},{bottom - top})"
    )


def _clip(text: str) -> str:
    """Bound one tree field to :data:`MAX_FIELD_CHARS`, marking a cut with an ellipsis."""
    if len(text) <= MAX_FIELD_CHARS:
        return text
    return text[: MAX_FIELD_CHARS - 3] + "..."


def _one_line(text: str) -> str:
    """Fold newlines/tabs to spaces and turn a double quote into a single one.

    A name with a line break would break the one-line-per-control contract, and a name containing
    ``"`` would make the quoted field ambiguous to read back.
    """
    return " ".join(text.replace('"', "'").split())


def _rect_of(info: Any) -> Rect:
    """A UIA ``RECT`` as the mapping every observation carries (physical pixels)."""
    left, top, right, bottom = _bounds(info)
    return Rect(left=left, top=top, right=right, bottom=bottom)


def _bounds(info: Any) -> tuple[int, int, int, int]:
    """``(left, top, right, bottom)`` of an element, tolerant of a missing rectangle."""
    rect = getattr(info, "rectangle", None)
    if rect is None:  # pragma: no cover - every UIA element reports a rectangle
        return (0, 0, 0, 0)
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def _text_of(wrapper: Any, attribute: str) -> str | None:
    """Call a no-argument string accessor, or ``None`` when the element refuses or has vanished."""
    try:
        return str(getattr(wrapper, attribute)())
    except Exception:
        return None


def _int_of(wrapper: Any, attribute: str) -> int:
    """Call a no-argument integer accessor, or ``0`` when the element vanishes mid-walk."""
    try:
        return int(getattr(wrapper, attribute)())
    except Exception:
        return 0
