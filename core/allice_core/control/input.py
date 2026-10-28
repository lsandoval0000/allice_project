"""The input layer: SendInput underneath pyautogui, unicode through the clipboard.

**The failsafe is the e-stop and it stays on.** ``pyautogui`` raises
:class:`pyautogui.FailSafeException` as soon as the cursor touches a screen corner, and that is the
only thing that can stop a runaway click without a second process. It is therefore re-asserted on
every lazy load and never exposed as a switch: a triggered failsafe comes back as
``Observation(status="aborted")`` carrying :data:`FAILSAFE_ABORT_MESSAGE` — the frozen
:data:`FAILSAFE_ABORT_DETAIL` prefix plus :data:`FAILSAFE_ABORT_HINT` — which the Permissions tab
copy quotes and the planner reads as "a person grabbed the machine", not as a bug. The hint is
deliberate (GR-018): a pointer parked in a corner is the one abort the person can undo in a second,
and a detail that names only the corner leaves them guessing.

**ASCII is typed, everything else is pasted.** ``pyautogui.write`` drives the keyboard mapping and
cannot produce any character outside it, so ``"ñandú"`` would arrive as garbage or raise. Any text
that is not ASCII goes through ``pyperclip.copy`` followed by ``ctrl+v``: the clipboard carries the
exact code points and paste is one atomic gesture. Which path ran is recorded in
``Observation.data["path"]`` (node 3.3 b) so a wrong-looking result can be diagnosed from the audit
row.

**Units.** Every ``x``/``y`` is a **physical** pixel in virtual-desktop coordinates, the same frame
:mod:`allice_core.control.uia` reports rectangles in. Negative coordinates are legal and expected on
a multi-monitor desktop (a display to the left of the primary has a negative ``left``); booleans
are rejected because ``True`` is an ``int`` in Python and silently clicking at ``(1, 0)`` is worse
than a validation error.

**Nothing heavy is imported at module load.** ``pyautogui`` and ``pyperclip`` are imported inside
:func:`_pyautogui` / :func:`_pyperclip`, so a chat-only session never loads a mouse hook. The public
functions are the async tool boundary: each one validates its arguments, then runs one blocking
pyautogui call on ``asyncio.to_thread`` under :data:`_INPUT_LOCK`. The lock is not decoration —
pyautogui keeps process-wide keyboard/mouse state, and two tasks typing at once would interleave
their keystrokes into one field.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Final

from allice_core.control.capabilities import Capability
from allice_core.control.redact import redact_text
from allice_core.control.registry import Observation

__all__ = [
    "BUTTONS",
    "CAPABILITIES",
    "FAILSAFE_ABORT_DETAIL",
    "FAILSAFE_ABORT_HINT",
    "FAILSAFE_ABORT_MESSAGE",
    "PYAUTOGUI_PAUSE",
    "click_at",
    "hotkey",
    "move_to",
    "scroll",
    "type_text",
]

logger = logging.getLogger(__name__)

#: The capability every function in this module exercises; a ``ToolSpec`` wrapping one of them
#: declares this set and the gate asks ``permissions.computerControl`` about it.
CAPABILITIES: Final[frozenset[Capability]] = frozenset({"input.send"})

#: The stable first half of a triggered failsafe's detail. Frozen on purpose: the Permissions tab
#: copy quotes it (node 3.3 c) and a person learned to read it, so the hint below is *appended* to
#: it rather than replacing it — the observation, the panel and the settings page all build on
#: this one value and never hold a second, driftable copy of the sentence.
FAILSAFE_ABORT_DETAIL: Final = "mouse failsafe triggered (cursor in a screen corner)"

#: The actionable half: the single abort a person can undo in a second. Branch 4's live run lost a
#: click to a pointer parked at ``(0, 0)`` and the observation named the corner but not the escape
#: (GR-018), so the detail says what to do instead of leaving the operator to infer it.
FAILSAFE_ABORT_HINT: Final = "move the pointer away from a screen corner and retry"

#: What an aborted observation actually carries: prefix and hint assembled once, here. This is the
#: string the observation, the task panel and any settings copy read — one source of truth, so a
#: reworded hint cannot leave a stale second copy behind.
FAILSAFE_ABORT_MESSAGE: Final = f"{FAILSAFE_ABORT_DETAIL} — {FAILSAFE_ABORT_HINT}"

#: pyautogui's inter-action pause, lowered from its 0.1 s default: SendInput already serialises
#: events, and 0.1 s per action makes a ten-tab task feel broken.
PYAUTOGUI_PAUSE: Final = 0.02

#: The mouse buttons a click may name. ``primary``/``secondary`` are pyautogui aliases for left and
#: right on Windows; the explicit names are what a planner can reason about across platforms.
BUTTONS: Final[frozenset[str]] = frozenset({"left", "middle", "right"})

#: One real input action at a time: pyautogui holds process-wide keyboard/mouse state.
_INPUT_LOCK: Final = threading.Lock()


class _InvalidInput(ValueError):
    """An argument is not a physical pixel, a known button or a positive count (never escapes)."""


def _pyautogui() -> Any:
    """Import pyautogui on first use, with the failsafe enforced and the pause bounded.

    The import lives here so ``import allice_core.control.input`` loads no mouse hook. Assigning
    both globals on every load is deliberate: ``FAILSAFE`` is the physical e-stop (R-012), so a
    caller that turned it off is corrected rather than trusted, and ``PAUSE`` is part of this
    layer's documented behaviour instead of an ambient library default.
    """
    import pyautogui

    pyautogui.PAUSE = PYAUTOGUI_PAUSE
    pyautogui.FAILSAFE = True
    return pyautogui


def _pyperclip() -> Any:
    """Import pyperclip on first use: only the unicode path needs a clipboard."""
    import pyperclip

    return pyperclip


async def click_at(x: int, y: int, button: str = "left", clicks: int = 1) -> Observation:
    """Click ``clicks`` times at the physical screen pixel ``(x, y)``.

    Args:
        x: Physical pixels from the virtual desktop's left edge. Negative on a left-hand display.
        y: Physical pixels from the virtual desktop's top edge. Negative on a display above the
            primary.
        button: ``left``, ``middle`` or ``right``.
        clicks: How many times to click; at least one.

    Returns:
        ``Observation(status="ok")`` with the click that happened in ``data``; an invalid argument
        or a pyautogui failure is an ``error``/``aborted`` observation, never an exception. A
        failsafe trigger means a person took the mouse, so it is ``aborted`` rather than ``error``.
    """
    try:
        px = _coordinate("x", x)
        py = _coordinate("y", y)
        if button not in BUTTONS:
            raise _InvalidInput(f"button must be one of {sorted(BUTTONS)}, not {button!r}")
        if isinstance(clicks, bool) or not isinstance(clicks, int) or clicks < 1:
            raise _InvalidInput(f"clicks must be an integer of at least 1, not {clicks!r}")
    except _InvalidInput as exc:
        return _rejected(exc)
    return await _run(
        f"clicked {button} {clicks}x at ({px},{py})",
        lambda: _click_job(px, py, button, clicks),
    )


async def move_to(x: int, y: int, duration: float = 0.0) -> Observation:
    """Move the cursor to the physical screen pixel ``(x, y)``.

    ``duration`` is pyautogui's tween time in seconds; zero teleports. A non-zero duration is
    useful for hover menus, and the move still runs on the input worker so it cannot interleave
    with a click from another task.
    """
    try:
        px = _coordinate("x", x)
        py = _coordinate("y", y)
        if isinstance(duration, bool) or not isinstance(duration, int | float) or duration < 0:
            raise _InvalidInput(f"duration must be a non-negative number, not {duration!r}")
    except _InvalidInput as exc:
        return _rejected(exc)
    seconds = float(duration)
    return await _run(
        f"moved the cursor to ({px},{py})",
        lambda: _move_job(px, py, seconds),
    )


async def scroll(amount: int) -> Observation:
    """Scroll at the cursor: positive is up, negative is down, in wheel notches.

    Args:
        amount: Whole wheel notches. A fractional or boolean value is rejected rather than passed
            through, because pyautogui would silently send zero or a nonsense count.
    """
    try:
        notches = _coordinate("amount", amount)
    except _InvalidInput as exc:
        return _rejected(exc)
    direction = "up" if notches > 0 else "down" if notches < 0 else "nowhere"
    return await _run(
        f"scrolled {abs(notches)} notch(es) {direction}",
        lambda: _scroll_job(notches),
    )


async def hotkey(*keys: str) -> Observation:
    """Press ``keys`` together, in order, and release them in reverse (a chord, not a sequence).

    ``hotkey("ctrl", "s")`` is one keyboard event pair, not two presses: that is what makes it
    usable for accelerators. Keys are pyautogui's names (``ctrl``, ``shift``, ``alt``, ``enter``,
    ``f5``, single characters…).

    Key *names* are not secrets, so they reach the audit trail in the clear (``{"keys": ["ctrl",
    "s"]}``): a keystroke row that reads ``"[redacted]"`` cannot be audited, which is what the
    measured live run showed (node 5.1, defect 5). The text :func:`type_text` types is the opposite
    case and stays masked, because it may be a password.
    """
    try:
        chord = _chord(keys)
    except _InvalidInput as exc:
        return _rejected(exc)
    return await _run(f"pressed {'+'.join(chord)}", lambda: _hotkey_job(chord))


async def type_text(text: str) -> Observation:
    """Type ``text`` into the focused control: keystrokes for ASCII, clipboard for anything else.

    ASCII goes through ``pyautogui.write`` (newlines and tabs included — pyautogui maps them to
    Enter and Tab). Text with any non-ASCII code point goes through ``pyperclip.copy`` followed by
    ``ctrl+v``, because ``write`` can only emit its keyboard map and would corrupt or refuse
    ``"ñandú"``. The path taken is recorded as ``data["path"]`` — ``write`` or ``clipboard`` — which
    is node 3.3 b's evidence and the first thing to read when text lands wrong.
    """
    try:
        value = _text(text)
    except _InvalidInput as exc:
        return _rejected(exc)
    return await _run(
        f"typed {len(value)} character(s)",
        lambda: _type_job(value),
    )


async def _run(summary: str, job: Callable[[], Mapping[str, object]]) -> Observation:
    """Run one blocking input action off the loop and turn every outcome into an ``Observation``.

    A failsafe trigger is ``aborted`` with :data:`FAILSAFE_ABORT_MESSAGE`; any other exception is
    an ``error`` whose detail is redacted; a success carries the job's own data plus how long it
    took.
    """
    started = time.perf_counter()
    try:
        data = await asyncio.to_thread(_serialized, job)
    except _InvalidInput as exc:  # pragma: no cover - validation happens before the thread
        return _rejected(exc)
    except Exception as exc:
        if type(exc).__name__ == "FailSafeException":
            # Detected by name: pyautogui is imported lazily, so its class is not a module-level
            # symbol here, and the name has been stable across every pyautogui release.
            return Observation(
                status="aborted",
                summary="input aborted by the mouse failsafe",
                detail=FAILSAFE_ABORT_MESSAGE,
                data={"failsafe": True},
            )
        logger.debug("input action %r failed", summary, exc_info=True)
        return Observation(
            status="error",
            summary="input action failed",
            detail=redact_text(f"{type(exc).__name__}: {exc}"),
            data={"durationMs": _elapsed_ms(started)},
        )
    return Observation(
        status="ok",
        summary=summary,
        data={**data, "durationMs": _elapsed_ms(started)},
    )


def _serialized(job: Callable[[], Mapping[str, object]]) -> Mapping[str, object]:
    """Hold the process-wide input lock for exactly one action."""
    with _INPUT_LOCK:
        return job()


def _rejected(exc: _InvalidInput) -> Observation:
    """An invalid argument is an ``error`` observation, not an exception in the planner."""
    return Observation(
        status="error",
        summary="invalid input arguments",
        detail=redact_text(str(exc)),
    )


def _elapsed_ms(started: float) -> float:
    """Milliseconds since ``started``, rounded for a JSON-friendly observation."""
    return round((time.perf_counter() - started) * 1000.0, 1)


def _coordinate(name: str, value: object) -> int:
    """Narrow one coordinate/count to an ``int``, rejecting booleans and non-integers.

    A negative value is accepted on purpose: it is a legal virtual-desktop coordinate on a
    multi-monitor setup, and refusing it would make the left-hand display unreachable.

    Raises:
        _InvalidInput: the value is not an integer, or is a boolean (an ``int`` subclass).
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise _InvalidInput(f"{name} must be an integer, not {type(value).__name__}")
    return value


def _text(value: object) -> str:
    """Narrow the typed string at runtime too, so a non-string from the model is an error.

    Raises:
        _InvalidInput: the value is not a string.
    """
    if not isinstance(value, str):
        raise _InvalidInput(f"text must be a string, not {type(value).__name__}")
    return value


def _chord(keys: tuple[str, ...]) -> tuple[str, ...]:
    """Validate a hotkey chord: at least one key, each a non-empty string."""
    if not keys:
        raise _InvalidInput("a hotkey needs at least one key")
    for key in keys:
        if not isinstance(key, str) or not key.strip():
            raise _InvalidInput(f"every hotkey key must be a non-empty string, not {key!r}")
    return tuple(key.strip() for key in keys)


# ---------------------------------------------------------------------------- blocking jobs
# Everything below runs on the ``asyncio.to_thread`` worker, inside ``_INPUT_LOCK``. None of it is
# public and none of it may raise a validation error: arguments were narrowed before the thread.


def _click_job(x: int, y: int, button: str, clicks: int) -> Mapping[str, object]:
    """One click at an absolute physical pixel, with an explicit button."""
    _pyautogui().click(x=x, y=y, button=button, clicks=clicks)
    return {"x": x, "y": y, "button": button, "clicks": clicks}


def _move_job(x: int, y: int, duration: float) -> Mapping[str, object]:
    """Move the cursor, optionally tweening, and report where it went."""
    _pyautogui().moveTo(x, y, duration=duration)
    return {"x": x, "y": y, "duration": duration}


def _scroll_job(amount: int) -> Mapping[str, object]:
    """Send ``amount`` wheel notches at the cursor's current position."""
    _pyautogui().scroll(amount)
    return {"amount": amount}


def _hotkey_job(keys: tuple[str, ...]) -> Mapping[str, object]:
    """Press one chord and release it."""
    _pyautogui().hotkey(*keys)
    return {"keys": list(keys)}


def _type_job(text: str) -> Mapping[str, object]:
    """Type ASCII with keystrokes; paste everything else through the clipboard."""
    gui = _pyautogui()
    if text.isascii():
        gui.write(text)
        path = "write"
    else:
        _pyperclip().copy(text)
        gui.hotkey("ctrl", "v")
        path = "clipboard"
    return {"chars": len(text), "path": path}
