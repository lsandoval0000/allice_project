"""Computer control: a permissions gate, an audit trail and Windows control tools.

Two rules hold for everything in this package.

**Nothing heavy at import time.** Importing :mod:`allice_core.control` must cost nothing: no
``pywinauto``, no ``pyautogui``, no ``mss``, no COM initialisation, no device access. Every module
that needs one of those imports it *inside* the function that uses it, so the offline test suite,
the settings window's sidecar and a chat-only session never load a Windows automation library they
do not use.

**DPI awareness is set exactly once, before those libraries are imported.** ``pyautogui`` and
``mss`` each call ``SetProcessDpiAwareness`` themselves on import; ``pywinauto`` does not. Whichever
runs first wins, and a later call is silently refused, so leaving it to a library is how the tool
layer ends up with virtualised coordinates against a HIPPED window. The call below is therefore made
here, at package import, and every coordinate this package handles is a **physical** pixel.

Importing this package on a process that has already declared its own DPI awareness is a no-op: the
call is idempotent and its failure is never fatal (a session without ``shcore`` still works, it just
keeps the process's existing awareness).
"""

from __future__ import annotations

import ctypes
import logging
import sys
from typing import Final

__all__: list[str] = []

logger = logging.getLogger(__name__)

#: ``PROCESS_PER_MONITOR_DPI_AWARE``; a multi-monitor app must not be system-DPI virtualised.
_PER_MONITOR_DPI_AWARE: Final = 2


def _set_dpi_awareness() -> None:
    """Declare per-monitor DPI awareness for this process, once, and never raise.

    ``shcore`` is absent on Windows 7 and returns ``E_ACCESSDENIED`` (which ctypes does not turn
    into an exception) on a process that has already declared awareness, so both the modern and
    the legacy entry point are tried and a missing one is tolerated. Failing here is not fatal:
    the worst case is that coordinates are virtualised, which the DPI notes in this package warn
    about rather than hide.
    """
    if sys.platform != "win32":
        return
    windll = getattr(ctypes, "windll", None)
    if windll is None:  # pragma: no cover - a CPython build without windll on Windows
        return
    try:
        windll.shcore.SetProcessDpiAwareness(_PER_MONITOR_DPI_AWARE)
    except (AttributeError, OSError):
        try:
            windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            logger.debug("per-monitor DPI awareness could not be set; coordinates may be scaled")


_set_dpi_awareness()
