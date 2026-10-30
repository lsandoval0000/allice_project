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

**A title is resolved against windows *and* the dialogs inside them.** A modal dialog is an owned
window, and in the UIA tree it is a *descendant* of the window that owns it. Measured live on
2026-10-28: after Notepad's ``ctrl+s`` the Save As dialog was on screen and focused, yet
``Desktop.windows()`` listed 14 top-level windows and none of them was it, while the Notepad
wrapper's own tree carried ``Window "Save As"`` as its second line. :func:`_find_window` therefore
resolves in four steps — top-level exact, descendant exact, top-level substring, descendant
substring — and the descendant walk (which only runs when nothing matched at the top level) is
bounded by :data:`_DIALOG_SEARCH_DEPTH` and :data:`_DIALOG_SCAN_LIMIT`. A dialog is then rendered
with its own, larger budget and its editable controls first, because a file dialog's
``Edit "File name"`` sits below the chrome that is drawn above it (see :func:`_dialog_lines`).

**A window is rendered as a spread, a dialog as a form.** The two shapes answer two different
questions. A dialog is asked "where do I write?", so its fields come first; measured live, its
``Edit "File name:"`` sits under an address bar, a navigation tree and 52 column cells, and head-
first document order lost it. A window is asked "what can I do here?", so its lines are spread
across control classes — one form field, one list row, one actionable control, then one piece of
static/toolbar text and one of the window's own structure — because Explorer's 198-line tree opened
with three nested ribbon panes and its address bar, file list and buttons never reached the model at
all (see :func:`_window_lines`).

**In a dialog, a listing is not a form.** Fields first is not enough on its own: measured live on
2026-10-28, the Save As dialog's own ``Edit "File name:" [1001]`` was the first hoisted line and the
model still aimed ``uia.set_text`` at ``System.ItemNameDisplay`` — a *column cell* of the file list,
which accepted the synthetic keystrokes, answered ``ok`` and kept nothing. Two guards now hold at
once (GR-021): the dialog's listing subtree is rendered **last**, behind an explicit
:data:`_LISTING_MARKER` line, so a reader cannot mistake a cell for a field; and
:func:`_set_text_job` refuses a listing cell outright when the same dialog exposes a real field,
naming the field and its automation id in the detail (see :func:`_is_listing_cell`). Reading a
listing cell stays legitimate — ``uia.get_text`` is how a model checks what a row says.

**A cell belongs to its dialog, not to the title that led to it.** The GR-021 guard was scoped to
the *resolved* window, so it only ran when the model named the dialog itself. Measured live on
2026-10-29 (GR-032): the model addressed Notepad — the dialog's owner — and the name ``"Name"``
resolved to a file-list cell *inside* the Save As dialog, so the guard never ran, the cell answered
``ok`` and the dialog's own ``Edit "File name:"`` stayed empty. The guard now asks the **element**
which dialog owns it (:func:`_owning_dialog`), so the title a step happened to use cannot decide
whether a write into a cell is refused.

**A name that matches two controls resolves to the one that holds a value.** A file dialog labels
its field ``Text "File name:"`` *and* names the field ``Edit "File name:" [1001]``; tree order puts
the label first, and returning it made a write land in a label and a verify read the label back as
the value (see :func:`_find_control`).

**A control with no area is not an offer.** Explorer's navigation tree carries a degenerate
``TreeItem "Desktop"`` that reports ``(0,0,0,0)``; it was the first thing every Explorer task
clicked, because it read like a real row and it was the first line of the tree. :func:`_tree_job`
now leaves any element with a zero-width or zero-height rectangle out of the model-facing lines
(GR-023) — the machine-readable list stays complete in ``data["hiddenZeroArea"]``, and
:func:`_click_job` still refuses one resolved by name, because a name can be asked for directly.

**A locator that matched nothing is not an unreadable window.** The two failures look alike in
``status="error"`` but mean opposite things to a planner: a wrong *name* is the model's own mistake
and is answered with a normal ``Observation(target_missing=True)`` it can re-plan around, while a
tree that exists but has nothing in it sets ``tree_unusable`` — the signal the grounding policy
reads. Conflating them meant one mistyped window name ended a task (measured, node 5.1(a)).

**A miss names the windows that were there, and identity is not the display title.** Measured on
2026-10-30 (GR-035): the packaged run guessed localized titles (``Explorador de archivos``,
``Documentos``, ``Inicio``) while the real window was called ``File Explorer``, and every miss
answered only with a *count*, so the model had nothing to correct itself with. Two things changed
together. ``uia_windows`` now emits one bounded line per window in Z-order with its class and pid
for the model, because a four-key object per window could never fit the observation budget; and a
miss carries ``data.targetMissing`` plus ``data.candidates`` — the windows the resolver already
enumerated, foreground first. The one resolver also accepts ``title:``, ``pid:``, ``class:`` and
``exe:`` prefixes (:func:`_locator`), so a window can be addressed by identity when its title is in
another language; bare text keeps exactly the title matching it always had.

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
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Final, TypedDict

from allice_core.control.redact import MAX_ARG_CHARS, redact_text
from allice_core.control.registry import Observation

__all__ = [
    "DIALOG_TREE_DEPTH",
    "DIALOG_TREE_LINES",
    "MAX_TREE_DEPTH",
    "MAX_TREE_LINES",
    "MAX_WINDOW_CANDIDATES",
    "MAX_WINDOW_LINES",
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

#: A dialog's own tree budget, deliberately **larger** than a window's. Measured live 2026-10-28:
#: Notepad's Save As is a descendant of the Notepad wrapper, and its ``Edit "File name"`` sits below
#: the chrome a file dialog draws above it — a dialog read as an ordinary window loses the field
#: that finishes the task. ``uia_tree``'s ``max_lines``/``max_depth`` are *floors* for a dialog,
#: never a ceiling: a caller may ask for more, never for less.
DIALOG_TREE_LINES: Final = 400
DIALOG_TREE_DEPTH: Final = 10

#: How many window lines :func:`uia_windows` puts in ``data["lines"]``. Measured on GR-035: the
#: packaged run was shown a 14-window desktop through a 500-character budget and a list reducer that
#: kept 12, 9, 7 … 1 items, so the real ``File Explorer`` window never reached the model and it
#: invented localized titles instead. A whole normal desktop fits this cap, and ``(+N more)`` names
#: whatever a larger one hid — an inventory is never silently shortened.
MAX_WINDOW_LINES: Final = 20

#: How many windows a locator miss names in ``data["candidates"]``. Eight is enough for a normal
#: desktop and small enough that candidates can never become the observation's cost; the list is in
#: Z-order, so the foreground window comes first.
MAX_WINDOW_CANDIDATES: Final = 8

#: The locator prefixes :func:`_find_window` understands besides a bare display title. Identity, not
#: a name: what lets a model address a window whose title it cannot spell (node 8.1(c)).
_LOCATOR_PREFIXES: Final = ("title", "pid", "class", "exe")

#: Control types a *nested* dialog can present as in the UIA tree: a Win32/common dialog is a
#: ``Window``, a WinUI one can be a ``Dialog``, and an owned popup is sometimes wrapped in a
#: ``Pane``. Only these are candidates for "this title names a dialog inside a window".
_DIALOG_TYPES: Final = frozenset({"Window", "Dialog", "Pane"})

#: How far below a top-level window the owned-dialog search looks. A modal dialog is a child (or a
#: grandchild, under the titled wrapper that hosts it) of the window that owns it.
_DIALOG_SEARCH_DEPTH: Final = 4

#: How many elements one owned-dialog search may visit across *all* top-level windows. UIA
#: enumeration is a COM round trip per container, and this search only runs when a title matched
#: nothing at the top level — the bound keeps a wrong window name from spending the 8 s timeout.
_DIALOG_SCAN_LIMIT: Final = 1200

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

#: Control types that hold a value a planner may have to write. Hoisted to the head of a dialog's
#: rendering (before even the buttons) because the field that finishes a save or a rename is one of
#: these, and the model's observation is bounded.
_EDITABLE_TYPES: Final = frozenset({"ComboBox", "Document", "Edit"})

#: Of the editable types, the ones a model *types into*. Ranked above the choosers: an ``Edit`` is
#: where a path lands, while a ``ComboBox`` is a picker (and the address bar is a ``ComboBox`` whose
#: own ``Edit`` is the real field). Both stay in the head; this only decides their order, which
#: decides what survives when the observation is reduced.
_TYPED_EDITABLE_TYPES: Final = frozenset({"Document", "Edit"})

#: Containers that *browse* rather than *ask*: a file dialog's listing (and a navigation tree) is a
#: pile of rows, and every row is made of controls that look editable. Measured on the real Save As
#: dialog (2026-10-28): 52 ``Edit`` column cells named ``Name``/``Date modified``/``Type``/``Size``
#: live under ``Pane "Shell Folder View" [listview] → List "Items View"``, and hoisting them buried
#: the one field that finishes the task. Anything below one of these stays in the tree, at its own
#: depth, and is never hoisted to the head (GR-020); since GR-021 a dialog's whole listing — the
#: containers *and* their cells — is rendered last, behind :data:`_LISTING_MARKER`.
_LISTING_TYPES: Final = frozenset({"DataGrid", "List", "Table", "Tree"})

#: Elements that **are** a row of a listing whatever holds them, so no ancestry walk is needed to
#: tell them from a field. ``TreeItem`` is here for the same reason a ``List`` is a listing: a
#: navigation tree is a place to click, never a place to write a file name.
_LISTING_ITEM_TYPES: Final = frozenset({"DataItem", "ListItem", "TreeItem"})

#: The automation-id namespace the Windows shell gives its property (column) cells. Measured live on
#: the Save As dialog 2026-10-28: the column header is
#: ``SplitButton "Name" [System.ItemNameDisplay]`` and every file row's name cell is
#: ``Edit "Name" [System.ItemNameDisplay]`` — the automation id the live run aimed a write at, which
#: is exactly the cell this constant exists to recognise.
_SHELL_CELL_ID_PREFIX: Final = "System."

#: How far up a control's ancestry the listing check climbs. A cell sits two or three levels below
#: its ``List`` in every file dialog measured; the bound keeps a pathological tree from spending a
#: chain of COM round trips on one write. The walk also stops at the first window or dialog.
_LISTING_ANCESTRY_DEPTH: Final = 10

#: The line that separates a dialog's own form from the listing below it (GR-021). Short on
#: purpose — 24 characters survive the planner's tighter reduction rungs — and imperative, because a
#: model that reads it must not conclude that a cell under it is a field it can type a name into.
_LISTING_MARKER: Final = "# listing (not fields):"

#: Types that describe rather than hold a value. On an exact-name tie they lose to a writable
#: control (GR-020 rider 1): a file dialog labels its field ``Text "File name:"`` and *also* names
#: the field itself ``Edit "File name:" [1001]``, and the first one in tree order is the label. The
#: measured consequence (node 5.1(a)) was a write that reported success into a label and a verify
#: step that read the label back as if it were the value.
_STATIC_TYPES: Final = frozenset({"Static", "Text"})

#: How an exact-name tie is decided; lower wins. The key is ``(kind, is a listing cell)``.
#:
#: A **listing cell** ranks below every non-listing control of the same kind (SP-8 node 1.1): a file
#: dialog's file list is 52 ``Edit "Name"`` column cells, and when the same window also exposes a
#: real ``Edit "Name"`` field the field is what the model meant. A cell still outranks static text,
#: so a name that only a cell carries resolves to the *cell* — which :func:`_set_text_job` then
#: refuses with the real field named — instead of being typed into a label.
_TIE_RANK: Final = {
    ("typed", False): 0,
    ("picker", False): 1,
    ("typed", True): 2,
    ("picker", True): 3,
    ("other", False): 4,
    ("other", True): 5,
    ("static", False): 6,
    ("static", True): 7,
}

#: The classes a **window's** lines are spread across (GR-020 rider 2), and the order one of each is
#: shown before any class repeats. Document order is what buried Explorer: its 198-line tree begins
#: with three nested ``Pane "Ribbon"`` rows and a ``ToolBar``, so the head the observation budget
#: kept was chrome, and the address bar, the file list and every button sat behind
#: ``… (+192 more)``. Spreading gives the model one row of each kind per pass: the address bar or
#: another form field, a list row, an actionable control, static/toolbar text, then the window's own
#: structure. The classes a scenario can *act* on come first because only ~5 rows survive the
#: 500-character observation; chrome is what the tail is for. Dialogs do **not** use this — a dialog
#: is a form and keeps :func:`_dialog_lines`' fields-first rendering.
_SPREAD_ORDER: Final = ("field", "item", "action", "text", "structure")

#: Which class one control type belongs to. Anything unlisted (an anonymous-turned-named ``Pane``, a
#: ``Group``, an unknown type) is ``structure``: it is context, and one line of it per pass is
#: enough. ``TreeItem`` is structure too — a navigation tree is chrome next to the file list a
#: scenario needs, and the rows that matter are the ``ListItem``/``DataItem`` ones.
_SPREAD_CLASS: Final = {
    **dict.fromkeys(_EDITABLE_TYPES, "field"),
    **dict.fromkeys(("DataItem", "ListItem"), "item"),
    **dict.fromkeys(
        ("Header", "HeaderItem", "MenuBar", "Static", "Text", "TitleBar", "ToolBar"), "text"
    ),
    **dict.fromkeys(
        (
            "Button",
            "CheckBox",
            "Hyperlink",
            "Menu",
            "MenuItem",
            "RadioButton",
            "SplitButton",
            "TabItem",
        ),
        "action",
    ),
}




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


#: One candidate a locator miss names: enough identity to address the window next time (8.1(b)).
#: ``class`` is the wire key the acceptance names, so it stays even though it shadows a keyword.
WindowCandidate = TypedDict("WindowCandidate", {"title": str, "pid": int, "class": str})


class _TargetMissing(RuntimeError):
    """No window or control matched what the caller asked for (never reaches the planner).

    This is a *recoverable* failure: the model named something that is not on the desktop. It is
    reported as ``target_missing``, which the observation policy deliberately does **not** read as
    an unreadable window (see the module docstring).

    ``detail`` and ``candidates`` exist for the window resolver (node 8.1(b)): a wrong title used to
    answer with a bare count, so the model could only guess again. The candidates are the windows
    that were actually enumerated, in Z-order; ``detail`` quotes as many of them as fit the
    observation's own bound while still naming where the full list is.
    """

    def __init__(
        self,
        message: str,
        *,
        detail: str = "",
        candidates: Sequence[WindowCandidate] = (),
    ) -> None:
        super().__init__(message)
        self.detail = detail or message
        self.candidates: tuple[WindowCandidate, ...] = tuple(candidates)


@dataclass(frozen=True, slots=True)
class _Hit:
    """What a title resolved to, and where it was found.

    ``nested`` is the part that matters to the tree renderer: an element found *inside* another
    window is a dialog (that is the only reason this module looks below the top level), and a
    dialog is rendered with its own budget and its editable controls first.
    """

    wrapper: Any
    nested: bool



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

        ``data["lines"]`` is the same inventory as one bounded ``"title (class, pid N)"`` line per
        window — the model-facing form, because the four-key objects above are what overflowed the
        observation budget (GR-035). ``data["windowCount"]`` is the number enumerated, and a desktop
        larger than :data:`MAX_WINDOW_LINES` ends its line list with ``… (+N more)``.
    """
    return await _run("list top-level windows", _windows_job)


async def uia_tree(
    window: str,
    max_lines: int = MAX_TREE_LINES,
    max_depth: int = MAX_TREE_DEPTH,
) -> Observation:
    """Render one window's (or dialog's) UIA tree as ``ControlType "name" [auto_id] (x,y,w,h)``.

    Args:
        window: The window's title — case-insensitive, exactly or as a substring. A title that
            names a dialog owned by a window resolves to that dialog (see the module docstring):
            ``"Save As"`` and ``"Guardar como"`` both reach the dialog that ``ctrl+s`` opened.
        max_lines: Line budget (node 3.2 b's 200). **A floor for a dialog**, which gets
            :data:`DIALOG_TREE_LINES` when that is larger: a dialog read as a window loses the field
            that finishes the task. A tree that would be longer is cut and flagged.
        max_depth: Levels below the window that are expanded (3.2 b's 6). Also a floor for a dialog
            (:data:`DIALOG_TREE_DEPTH`).

    Returns:
        ``Observation(status="ok")`` with ``data["lines"]``, ``data["lineCount"]``,
        ``data["truncated"]`` and ``data["window"]`` (the title actually resolved), plus
        ``data["dialog"] is True`` when the title named a dialog. A dialog's ``lines`` put its
        editable controls first, then the other actionable controls, then the remaining structure; a
        window's ``lines`` are spread across control classes, one of each before any class repeats
        (:func:`_window_lines`), so an actionable control and the address bar cannot be crowded out
        by chrome.

        ``tree_unusable`` is set when the tree has fewer than three lines or not one named control,
        which is the signal the grounding policy reads (node 4.2). A title that matches nothing is
        ``status="error"`` with ``target_missing`` set — an ordinary error the model can re-plan
        around, never an exception and never an unusable-tree verdict.

        Elements with no area are not rendered (GR-023): ``data["lines"]`` holds only controls a
        click can land on, ``data["hiddenZeroArea"]`` lists the ones that were left out (in the same
        line format, so the record stays complete), and ``summary`` says how many there were. The
        ``lines`` count and ``tree_unusable`` are computed after that filter, because a tree whose
        only named element is degenerate has nothing to act on.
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

    A target that is a **listing cell** of the dialog — a row, a column cell, or a shell property
    cell like ``System.ItemNameDisplay`` — is refused with ``status="error"`` when the dialog
    exposes a real field, and the detail names the field to write into instead (GR-021, see
    :func:`_is_listing_cell`). The refusal exists because such a write *reports* success and keeps
    nothing: the leaf accepts synthetic keys without holding a value.

    The refusal is decided by the element's **owning dialog**, so it holds whether ``window`` names
    the dialog or the window that owns it (SP-8 1.1). GR-032 measured the difference: a write
    addressed to Notepad by ``"Name"`` resolved a file-list cell of the Save As dialog it owns,
    reported ``ok`` and left the real field empty; it is now refused, naming ``File name:``.

    Args:
        window: The window's title (exactly or as a substring, case-insensitive).
        control: The control's automation id, exact name, or a substring of its name. On an exact
            name shared by several controls, the one that holds a value wins (see
            :func:`_find_control`), so a label and its field are never confused.
        text: The text to write. Not clipped: a document is allowed to be long.

    Returns:
        ``Observation(status="ok")`` with ``data["path"]`` and ``data["resolved"]`` — or the listing
        refusal described above, which wrote nothing and says so.
    """
    return await _run(
        f"write into {control!r} in {window!r}",
        lambda: _set_text_job(window, control, text),
    )


async def uia_get_text(window: str, control: str) -> Observation:
    """Read one control's text: ``data["text"]``.

    The ValuePattern is tried first (what an ``Edit``/``Document`` exposes), then the accessible
    name, which is what a button or a menu item has. An unreadable control is ``status="error"``.
    ``data["resolved"]`` reports the element that was read, resolved by the same function
    :func:`uia_set_text` uses — which is what keeps a write and its verification on one element.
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

    A control whose rectangle has **no area** is refused before anything is touched: clicking it
    would put the pointer on the box's origin — measured live on 2026-10-28, a
    ``TreeItem "Desktop" [] (0,0,0,0)`` moved the cursor to ``(0,0)``, which armed pyautogui's
    failsafe and aborted the *next* input call. The refusal is an ``error`` naming the control and
    its rectangle, with no pointer movement and no click. :func:`uia_tree` no longer offers such an
    element (GR-023), so this guard is for a name the model supplies on its own — a guess, or a
    stale tree — and it stays exactly as strict as it was.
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
        # A locator that matched nothing is the model's mistake, not a window it cannot read:
        # `target_missing` is what keeps the observation policy from grounding (or ending) a task
        # over a mistyped title. Its `detail` — not the summary — is what the model reads next, and
        # a window miss carries the candidates it enumerated (node 8.1(b)): a wrong name used to be
        # answered with a count alone, which is how a task guessed the same title twice.
        data: dict[str, object] = {"targetMissing": True}
        if exc.candidates:
            data["candidates"] = list(exc.candidates)
            data["candidateCount"] = len(exc.candidates)
        return Observation(
            status="error",
            summary=reason,
            detail=redact_text(exc.detail),
            data=data,
            target_missing=True,
        )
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
    """Enumerate every top-level window, skipping any that closes mid-walk.

    Both forms are returned because they answer different questions. ``data["windows"]`` is the
    machine record (``app.launch`` reads it to name the window of a process that is already
    running); ``data["lines"]`` is the model-facing inventory, one bounded line per window in
    Z-order. A four-key object per window cannot survive the observation budget — measured on
    GR-035, a 14-window desktop arrived as a handful of clipped objects with the real
    ``File Explorer`` missing — while twenty ``title (class, pid)`` lines do.
    """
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
        data={
            "windows": windows,
            "lines": _window_list_lines(windows),
            "windowCount": len(windows),
        },
    )


def _window_list_lines(windows: Sequence[WindowInfo]) -> list[str]:
    """One bounded, unambiguous line per window, foreground first, with the cap named when it bites.

    ``"File Explorer (CabinetWClass, pid 9256)"`` is the whole identity a locator needs: a title
    to read, a class and a pid to address it by when the title is in another language. Titles are
    folded to one line and clipped (:func:`_one_line`, :func:`_clip`) so one pathological title
    cannot spend the list's budget, and the last line of a cut list is an explicit ``… (+N more)``
    naming the count rather than a silent stop.
    """
    lines = [
        f"{_clip(_one_line(window['title']))} ({window['class_name']}, pid {window['pid']})"
        for window in windows
    ]
    if len(lines) <= MAX_WINDOW_LINES:
        return lines
    return [*lines[:MAX_WINDOW_LINES], f"… (+{len(lines) - MAX_WINDOW_LINES} more)"]


def _tree_job(window: str, max_lines: int, max_depth: int) -> Observation:
    """Render the tree of ``window`` within the line and depth budgets.

    A title that resolved to a dialog is rendered by :func:`_dialog_lines`: with its own, larger
    budget and its form fields first (the reasons are in that function's docstring).

    Elements with **no area** are left out of the rendered lines (GR-023): a zero-width or
    zero-height rectangle is not a click target, and offering one is what made the degenerate
    ``TreeItem "Desktop"`` the first thing every Explorer task tried (measured, node 5.1(b)). They
    are not lost — ``data["hiddenZeroArea"]`` lists them exactly as the tree would have rendered
    them, so the machine-readable tree stays complete — and the summary says how many were hidden.
    The root line is always kept: it is the window itself, and a window that reports no area is a
    fact about the window, not a target.
    """
    hit = _find_window(window)
    wrapper = hit.wrapper
    title = _text_of(wrapper, "window_text") or window
    dialog = _is_dialog(hit)
    line_budget = max(max_lines, DIALOG_TREE_LINES) if dialog else max_lines
    depth_budget = max(max_depth, DIALOG_TREE_DEPTH) if dialog else max_depth
    walked = _entries(wrapper, line_budget=line_budget, depth_budget=depth_budget)

    root, *rest = walked.entries
    hidden = [entry for entry in rest if not _has_area(entry[0])]
    visible = [root, *(entry for entry in rest if _has_area(entry[0]))]
    lines = _dialog_lines(visible) if dialog else _window_lines(visible)
    # Named *visible* controls: a tree whose only named element was a degenerate one has nothing the
    # model can act on, so it is exactly as unusable as an empty one (node 4.2 reads the flag). The
    # root is excluded, exactly as the walk used to exclude it: a window is always named after
    # itself, and counting it would make "one child, no name" look usable.
    named = sum(
        1
        for info, _depth, _listed in visible[1:]
        if str(getattr(info, "name", "") or "").strip()
    )
    unusable = len(lines) < 3 or named == 0
    summary = f'{len(lines)} UIA lines from "{title}"'
    if dialog:
        summary += " (dialog: form fields first)"
    if walked.truncated:
        summary += f" (cut at {line_budget} lines)"
    if hidden:
        # One short suffix (~24 characters) rather than a rendered line: it rides inside the summary
        # the payload already carries, so saying how many were hidden can never displace a control
        # from ``lines`` — which is what "if it fits the payload" has to mean here.
        summary += f" ({len(hidden)} zero-area item{'s' if len(hidden) != 1 else ''} hidden)"
    data: dict[str, object] = {
        "window": title,
        "lines": lines,
        "lineCount": len(lines),
        "truncated": walked.truncated,
    }
    if hidden:
        # The complete tree, in the same compact format: nothing is dropped from the record, only
        # from the lines the model is invited to click on.
        data["hiddenZeroArea"] = [_line(info, depth) for info, depth, _listed in hidden]
        data["hiddenZeroAreaCount"] = len(hidden)
    if dialog:
        data["dialog"] = True
    return Observation(
        status="ok",
        summary=summary,
        data=data,
        tree_unusable=unusable,
    )


@dataclass(frozen=True, slots=True)
class _Walk:
    """What one bounded depth-first walk of a window's tree collected."""

    #: ``(element_info, depth, listed)`` in document order, the root first.
    entries: list[tuple[Any, int, bool]]
    #: Whether the walk stopped at the line budget rather than at the end of the tree.
    truncated: bool


def _entries(root: Any, *, line_budget: int, depth_budget: int) -> _Walk:
    """Walk ``root``'s descendants in document order inside the line and depth budgets.

    Each entry is ``(element_info, depth, listed)``: the element, its depth below ``root`` (which is
    0), and whether it lives inside a listing subtree (:data:`_LISTING_TYPES`). ``root`` is the
    wrapper to walk (its ``children()`` is what pywinauto enumerates); its own ``element_info`` is
    the first entry. The *element* is kept rather than a rendered line, because a dialog is
    reordered before anything is formatted — a reordered string would have to re-parse its own
    indentation.

    Anonymous containers are collapsed (they spend no line and their children take their depth), and
    only descendants are content: a window that shows its own title and nothing inside is exactly
    the custom-drawn case the grounding policy exists for (node 4.2).

    The walk deliberately does not decide what is *renderable*: zero-area elements are collected
    like any other and filtered by :func:`_tree_job`, which is also where ``tree_unusable`` is
    computed — a count of named entries taken here would include the degenerate ones the model never
    sees.
    """
    entries: list[tuple[Any, int, bool]] = [(root.element_info, 0, False)]
    truncated = False

    def walk(node: Any, depth: int, listed: bool) -> None:
        """Depth-first, document order; a hit budget stops the whole walk."""
        nonlocal truncated
        if depth > depth_budget or truncated:
            return
        try:
            children = node.children()
        except Exception:  # a container that dies or refuses enumeration is not fatal
            logger.debug("could not enumerate a container's children", exc_info=True)
            return
        for child in children:
            if len(entries) >= line_budget:
                truncated = True
                return
            info = child.element_info
            name = str(getattr(info, "name", "") or "").strip()
            automation_id = str(getattr(info, "automation_id", "") or "").strip()
            control_type = _control_type(info)
            if not name and not automation_id and control_type in _CONTAINER_TYPES:
                # Collapse: an anonymous pane spends no line, its children take its depth.
                walk(child, depth, listed)
                continue
            entries.append((info, depth, listed))
            walk(child, depth + 1, listed or control_type in _LISTING_TYPES)

    walk(root, 1, False)
    return _Walk(entries=entries, truncated=truncated)


def _window_lines(entries: list[tuple[Any, int, bool]]) -> list[str]:
    """A window's lines as a **spread**: one of each class before any class repeats.

    Document order is the wrong reduction for a window, and Explorer is the measured proof (node
    5.1(b)): its 198-line tree opens with three nested ``Pane "Ribbon"`` rows and a ``ToolBar``, so
    the head the 500-character observation kept was ribbon chrome and the address bar, the file list
    and every ``Button``/``MenuItem`` were behind ``… (+192 more)``. The model then clicked blind
    and spent its budget doing it.

    The spread keeps the window's own line first, then takes one line from each class in
    :data:`_SPREAD_ORDER` per pass: a form field, a list row, an actionable control, static/toolbar
    text, and the window's structure. What survives the planner's budget is therefore a *sample of
    the window's capabilities* rather than one corner of its chrome.

    Real depths are kept — the indentation is the only hierarchy the model gets, and a spread line
    may therefore be printed before its parent, which is the price of not spending the first slot on
    chrome. The line count is exactly what the walk collected, so the line budget and the
    ``truncated`` flag are unchanged; the planner's reduction still appends ``… (+N more)`` when it
    cuts the tail.
    """
    root, *rest = entries
    buckets: dict[str, list[tuple[Any, int, bool]]] = {name: [] for name in _SPREAD_ORDER}
    for entry in rest:
        buckets[_spread_class(_control_type(entry[0]))].append(entry)
    lines = [_line(root[0], root[1])]
    taken = {name: 0 for name in _SPREAD_ORDER}
    remaining = len(rest)
    while remaining:
        for name in _SPREAD_ORDER:
            bucket = buckets[name]
            index = taken[name]
            if index >= len(bucket):
                continue
            info, depth, _listed = bucket[index]
            taken[name] = index + 1
            lines.append(_line(info, depth))
            remaining -= 1
    return lines


def _spread_class(control_type: str) -> str:
    """Which spread class a control type belongs to (``structure`` when nothing says otherwise)."""
    return _SPREAD_CLASS.get(control_type, "structure")


def _dialog_lines(entries: list[tuple[Any, int, bool]]) -> list[str]:
    """A dialog's lines: the dialog, its form fields, its controls, then its listing, last.

    The order is the point, and it is the fix for two measured failures (node 5.1(a), GR-020 and
    GR-021). A file dialog draws an address bar, a navigation tree, a column header and a file list
    *above* the ``Edit "File name:"`` that finishes the task, so document order put the one control
    the model needed far past the observation budget. The rendering therefore goes:

    1. the typed fields (``Edit``/``Document``) — where a path or a name is written;
    2. the pickers (``ComboBox``) — "Save as type", the encoding;
    3. the other controls (buttons, menu items);
    4. the remaining structure, at its real depth;
    5. the listing — its containers *and* every row and cell below them — behind
       :data:`_LISTING_MARKER`.

    Step 5 is the second fix. Hoisting the listing's cells above the field buried it (their ``Edit``
    cells are indistinguishable from a field by type), and leaving them mixed into step 4 let a
    model aim a write at ``System.ItemNameDisplay`` — a column cell of the file list — which
    accepted the keystrokes and answered ``ok`` while keeping nothing (measured live, 2026-10-28).
    Listing content is now one block at the tail, labelled, so the head of the observation is a form
    and the tail says what it is; :func:`_set_text_job` refuses one of those cells as a write target
    regardless.

    Two facts from the real dialog shape the rules. Its 52 file-list column cells are ``Edit``
    controls named ``Name``/``Date modified``/…, so anything inside a listing container is never
    hoisted (``_LISTING_TYPES``); and the field itself is ``Edit "File name:" [1001]``, nested below
    the file list, which is why the walk's depth floor for a dialog is :data:`DIALOG_TREE_DEPTH`
    rather than the window's six.

    Hoisted entries are rendered flat (one level of indent): they are a list of controls, not a
    hierarchy, and every leading space is a character the model does not spend on a name. The marker
    and the listing keep their real depths, because there the indentation says what contains what.
    """
    root, *rest = entries
    typed: list[str] = []
    pickers: list[str] = []
    controls: list[str] = []
    structure: list[str] = []
    listing: list[str] = []
    for info, depth, listed in rest:
        control_type = _control_type(info)
        if listed or control_type in _LISTING_TYPES:
            listing.append(_line(info, depth))
        elif control_type not in _EDITABLE_TYPES | _INTERACTIVE_TYPES:
            structure.append(_line(info, depth))
        elif control_type in _TYPED_EDITABLE_TYPES:
            typed.append(_line(info, 1))
        elif control_type in _EDITABLE_TYPES:
            pickers.append(_line(info, 1))
        else:
            controls.append(_line(info, 1))
    root_info, root_depth, _root_listed = root
    return [
        _line(root_info, root_depth),
        *typed,
        *pickers,
        *controls,
        *structure,
        *([_LISTING_MARKER] if listing else []),
        *listing,
    ]



def _set_text_job(window: str, control: str, text: str) -> Observation:
    """Write into a control through ``set_edit_text``, falling back to ``type_keys``.

    ``data["resolved"]`` names the element the write actually reached (its control type, name and
    automation id). It is the same element :func:`_find_control` hands :func:`_get_text_job`, so a
    verify step reads what the write wrote — and when a name is ambiguous (a dialog labels its field
    with the field's own name) the audit row and the model can both see *which* one was chosen.

    A **listing cell** is refused before anything is focused or typed (GR-021): see
    :func:`_listing_refusal`. The refusal is a *dialog* rule — a window's list row may legitimately
    be the thing a task clicks, and nothing here changes that — and it is decided by the **owning
    dialog** of the element (SP-8 1.1), not by whether the title the step used named a dialog: a
    write addressed to the owner window that resolves a cell *inside* its dialog is refused exactly
    the same way (measured live, GR-032).
    """
    hit = _find_window(window)
    wrapper = hit.wrapper
    node = _find_control(wrapper, control)
    title = _text_of(wrapper, "window_text") or window
    owner = _owning_dialog(node)
    if owner is None and _is_dialog(hit):
        # The ancestry walk is bounded, so the older, stricter rule stays as the floor: a title that
        # named a dialog itself keeps refusing its cells even if the walk was cut short.
        owner = wrapper
    if owner is not None and _is_listing_cell(node):
        return _listing_refusal(
            title=_text_of(owner, "window_text") or title,
            control=control,
            node=node,
            fields=_dialog_fields(owner),
        )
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
            "window": title,
            "control": control,
            "path": path,
            "chars": len(text),
            "resolved": _identity(node),
        },
    )


def _get_text_job(window: str, control: str) -> Observation:
    """Read a control's value, falling back to its accessible name.

    Resolved by the same :func:`_find_control` the write uses, and reported with the same
    ``data["resolved"]`` shape, so "the value did not change" can never be an artefact of the two
    steps having picked different elements.
    """
    wrapper = _find_window(window).wrapper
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
            "resolved": _identity(node),
        },
    )


def _click_job(window: str, control: str) -> Observation:
    """Focus the window, then click the control with a real mouse event.

    A control with an empty rectangle is refused **before** the window is focused or the pointer
    moves: ``click_input`` on a zero-area element aims at the box's origin, which on a UIA element
    that reports ``(0,0,0,0)`` is the top-left screen corner — where pyautogui's failsafe then
    aborts the next input call (measured live, node 5.1(b)).
    """
    wrapper = _find_window(window).wrapper
    node = _find_control(wrapper, control)
    rect = _rect_of(node.element_info)
    title = _text_of(wrapper, "window_text") or window
    width = rect["right"] - rect["left"]
    height = rect["bottom"] - rect["top"]
    if width <= 0 or height <= 0:
        return Observation(
            status="error",
            summary=f'"{control}" has no clickable area in "{title}"',
            detail=redact_text(
                f'"{control}" reports an empty rectangle at ({rect["left"]},{rect["top"]}) with '
                f"size {width}x{height}: nothing was clicked, because aiming at a zero-area "
                "control moves the pointer to the corner of the screen and can trip the "
                "mouse failsafe"
            ),
            data={
                "window": title,
                "control": control,
                "rect": rect,
                "width": width,
                "height": height,
                "clicked": False,
                "emptyRect": True,
            },
        )
    _focus(wrapper)
    node.click_input()
    return Observation(
        status="ok",
        summary=f'clicked "{control}" in "{title}"',
        data={
            "window": title,
            "control": control,
            "rect": rect,
            "clicked": True,
        },
    )


def _find_window(title: str) -> _Hit:
    """Resolve a window *or an owned dialog* by display title, or by ``title:``/``pid:``/``class:``/
    ``exe:`` identity (node 8.1(c)).

    A bare locator resolves in four steps, exactly as it always has: a top-level exact title, then
    an exact title on a dialog inside a window, then a top-level substring, then a dialog substring.
    Exactness is ranked above containment, and a nested exact match beats a top-level substring
    because a dialog's title is the whole name the model asked for while a partial window title is
    only a coincidence (``"Save As"`` vs ``"Notepad - Save As.txt"``).

    A prefixed locator names **identity**, not a display title: ``pid:9256`` is the window whose
    process owns that pid, ``class:CabinetWClass`` its window class, ``exe:explorer.exe`` the first
    window of an executable, and ``title:`` is the bare-title path spelled out. That is what lets a
    model act on a window whose title is in a language it cannot guess (GR-035: the packaged run
    guessed ``Explorador de archivos`` for ``File Explorer`` until its error budget ran out). These
    match **top-level** windows only and resolve to the first match in Z-order, so two windows on
    one pid resolve to the frontmost.

    The top-level exact hit returns before anything walks a subtree, so the common, correct call
    costs what it always did. The descendant walk only happens when nothing matched exactly at the
    top level, and it is bounded twice (:data:`_DIALOG_SEARCH_DEPTH`, :data:`_DIALOG_SCAN_LIMIT`):
    a title nobody can resolve must not spend the 8 s timeout enumerating a desktop.

    Raises:
        _TargetMissing: nothing matched. The message names *what was searched* and, for a window
            locator, carries the enumerated windows as ``candidates`` so the model can correct
            itself in one step (node 5.1(a) measured how unhelpful a bare "no window matches" is).
    """
    requested = title.strip()
    if not requested:
        raise _TargetMissing("no window title was given")
    kind, needle = _locator(requested)
    windows = _desktop().windows()
    if kind != "title":
        return _find_by_identity(requested, kind, needle, windows)
    return _find_by_title(requested, needle, windows)


def _locator(text: str) -> tuple[str, str]:
    """Split a locator into ``(kind, value)``; anything without a prefix is a bare title.

    The comparison is case-insensitive and only at the very start, so a display title that happens
    to contain ``pid:`` later is unaffected. ``title:`` is the explicit spelling of the bare path.
    """
    for prefix in _LOCATOR_PREFIXES:
        marker = f"{prefix}:"
        if text[: len(marker)].casefold() == marker:
            return prefix, text[len(marker) :].strip()
    return "title", text


def _find_by_identity(
    requested: str, kind: str, needle: str, windows: Sequence[Any]
) -> _Hit:
    """Resolve ``pid:``/``class:``/``exe:`` over the same desktop walk, first match in Z-order.

    Only top-level windows are matched: a pid, a window class and an executable are facts about a
    *top-level* window, and a dialog inherits none of them. A value that names nothing is a normal
    miss — the candidates are what the model needs, not a different exception.
    """
    if not needle:
        raise _miss(requested, windows)
    if kind == "pid":
        try:
            wanted = int(needle)
        except ValueError:
            raise _miss(requested, windows) from None
        for wrapper in windows:
            if _int_of(wrapper, "process_id") == wanted:
                return _Hit(wrapper=wrapper, nested=False)
        raise _miss(requested, windows)
    if kind == "class":
        folded = needle.casefold()
        for wrapper in windows:
            if (_text_of(wrapper, "class_name") or "").strip().casefold() == folded:
                return _Hit(wrapper=wrapper, nested=False)
        raise _miss(requested, windows)
    exes = _exe_names()
    for wrapper in windows:
        if _matches_exe(needle, exes.get(_int_of(wrapper, "process_id"), "")):
            return _Hit(wrapper=wrapper, nested=False)
    raise _miss(requested, windows)


def _find_by_title(requested: str, needle: str, windows: Sequence[Any]) -> _Hit:
    """The original order: top-level exact, dialog exact, top-level partial, dialog partial."""
    folded_needle = needle.casefold()
    top_partial: _Hit | None = None
    for wrapper in windows:
        text = _text_of(wrapper, "window_text")
        if text is None:
            continue
        folded = text.strip().casefold()
        if folded == folded_needle:
            return _Hit(wrapper=wrapper, nested=False)
        if top_partial is None and folded_needle in folded:
            top_partial = _Hit(wrapper=wrapper, nested=False)
    nested_exact, nested_partial = _find_nested_dialog(list(windows), folded_needle)
    if nested_exact is not None:
        return nested_exact
    if top_partial is not None:
        return top_partial
    if nested_partial is not None:
        return nested_partial
    raise _miss(requested, windows)


def _miss(requested: str, windows: Sequence[Any]) -> _TargetMissing:
    """The one miss: what was named (summary) plus the windows that were open (detail, candidates).

    The summary is deliberately short. The candidate list is what the model needs next, and the
    renderer's budget is shared: a summary that repeated the detail's sentence left no room for
    ``data`` at ``read_tree``'s 500 characters, and the last resort then dropped the candidates
    entirely — the same "a count, not the windows" answer this node exists to remove. The detail
    still names what was searched, quotes as many candidates as fit
    :data:`~allice_core.control.redact.MAX_ARG_CHARS`, and says where the full list is; the full
    bounded list travels in ``data["candidates"]``.
    """
    candidates = _window_candidates(windows)
    head = f"searched {len(windows)} top-level window(s) and the dialogs inside them"
    return _TargetMissing(
        f"no window or dialog matches {requested!r}",
        detail=_miss_detail(head, candidates),
        candidates=candidates,
    )


def _window_candidates(windows: Sequence[Any]) -> list[WindowCandidate]:
    """The first :data:`MAX_WINDOW_CANDIDATES` windows of the walk, foreground first."""
    found: list[WindowCandidate] = []
    for wrapper in windows:
        text = _text_of(wrapper, "window_text")
        if text is None:  # the window vanished mid-walk
            continue
        found.append(
            {
                "title": _clip(_one_line(text)),
                "pid": _int_of(wrapper, "process_id"),
                "class": _text_of(wrapper, "class_name") or "",
            }
        )
        if len(found) >= MAX_WINDOW_CANDIDATES:
            break
    return found


def _miss_detail(head: str, candidates: Sequence[WindowCandidate]) -> str:
    """``head`` plus as many quoted candidates as leave the advice inside the detail's clip."""
    tail = "; call uia.list_windows for the full list"
    quoted: list[str] = []
    for candidate in candidates:
        entry = f"{candidate['title']!r} ({candidate['class']}, pid {candidate['pid']})"
        trial = f"{head}; open: {', '.join([*quoted, entry])}{tail}"
        if len(trial) > MAX_ARG_CHARS:
            break
        quoted.append(entry)
    if not quoted:
        return f"{head}{tail}"
    return f"{head}; open: {', '.join(quoted)}{tail}"


def _exe_names() -> dict[int, str]:
    """``{pid: executable basename}`` for the ``exe:`` locator, from the same process snapshot.

    The import lives inside the function because ``apps`` imports :class:`WindowInfo` from this
    module at import time — the reverse import can only happen once both modules exist. A snapshot
    that cannot be read answers an empty map, so ``exe:`` then simply misses: an unreadable process
    list is not a reason to raise into the planner.
    """
    from allice_core.control.apps import _processes

    try:
        return {process["pid"]: process["exe"] for process in _processes()}
    except Exception:  # pragma: no cover - ``apps`` already degrades a failed snapshot to ()
        logger.debug("the process snapshot could not be read for an exe: locator", exc_info=True)
        return {}


def _matches_exe(needle: str, executable: str) -> bool:
    """Whether ``exe:needle`` names ``executable``: case-insensitive, with or without ``.exe``."""
    folded = executable.strip().casefold()
    wanted = needle.strip().casefold()
    if not folded:
        return False
    return folded == wanted or folded.rsplit(".", 1)[0] == wanted



def _find_nested_dialog(
    windows: list[Any], needle: str
) -> tuple[_Hit | None, _Hit | None]:
    """Find a dialog titled ``needle`` inside any top-level window: exact first, then substring.

    A modal dialog is an owned window and the UIA tree presents it as a descendant of its owner, so
    this is the only way a title like ``"Save As"`` can be resolved at all (measured 2026-10-28:
    ``Desktop.windows()`` listed 14 windows with no Save As while Notepad's own tree carried
    ``Window "Save As"``).

    Returns:
        ``(exact, partial)``; either may be ``None``. The walk stops at the first exact match.
    """
    partial: _Hit | None = None
    budget = [_DIALOG_SCAN_LIMIT]
    for wrapper in windows:
        for node in _containers(wrapper, budget):
            info = node.element_info
            if _control_type(info) not in _DIALOG_TYPES:
                continue
            name = str(getattr(info, "name", "") or "").strip()
            if not name:
                continue
            folded = name.casefold()
            if folded == needle:
                return _Hit(wrapper=node, nested=True), None
            if partial is None and needle in folded:
                partial = _Hit(wrapper=node, nested=True)
    return None, partial


def _containers(node: Any, budget: list[int], depth: int = 0) -> Iterator[Any]:
    """Yield the elements below ``node``, descending only into containers, within ``budget``.

    Descending only into containers is what makes the search affordable: a button, an edit or a
    text label cannot own a dialog, so their subtrees are never enumerated. ``budget`` is one shared
    counter (a one-item list) so a single desktop-wide search cannot exceed the bound.
    """
    if depth > _DIALOG_SEARCH_DEPTH or budget[0] <= 0:
        return
    try:
        children = node.children()
    except Exception:  # a window that closes mid-search is not a failure of the search
        logger.debug("could not enumerate a window's children", exc_info=True)
        return
    for child in children:
        if budget[0] <= 0:
            return
        budget[0] -= 1
        yield child
        info = child.element_info
        if _control_type(info) in _CONTAINER_TYPES:
            yield from _containers(child, budget, depth + 1)


def _is_dialog(hit: _Hit) -> bool:
    """Whether a resolved element is a dialog: anything found inside a window, or a ``Dialog``."""
    if hit.nested:
        return True
    return _control_type(hit.wrapper.element_info) == "Dialog"


# ------------------------------------------------------------------- listing cells vs form fields
# GR-021. The live Save As failure was not a label winning a name tie (that was GR-020 rider 1): the
# model was handed a *cell of the file list* that looks like a place to type a name, wrote into it,
# and was told "ok" — the leaf accepts synthetic keys without holding a value. These three helpers
# are the one place that decides what a listing is, so the renderer and the write guard cannot
# disagree about it.


def _parent_info(info: Any) -> Any | None:
    """An element's parent ``element_info``, or ``None`` when it has none or refuses to say."""
    try:
        return getattr(info, "parent", None)
    except Exception:  # an element that closed mid-walk is not a failed write
        logger.debug("an element refused its parent", exc_info=True)
        return None


def _parent_of(wrapper: Any) -> Any | None:
    """A wrapper's parent **wrapper**, or ``None`` when it has none or refuses to say.

    The wrapper-level twin of :func:`_parent_info`: ``BaseWrapper.parent()`` builds the generic
    wrapper for the parent element, which is what an ancestry walk needs in order to *use* the
    ancestor it found (render it, search it). A bare ``element_info`` has no wrapper ``children()``,
    so a walk that has to hand its result to :func:`_dialog_fields` climbs wrappers.
    """
    try:
        return wrapper.parent()
    except Exception:  # an element that closed mid-walk is not a failed write
        logger.debug("an element refused its parent wrapper", exc_info=True)
        return None


def _is_listing_cell(node: Any) -> bool:
    """Whether ``node`` is a row or a cell of a listing rather than a form field.

    Three signals, cheapest first:

    * its control type *is* a row — :data:`_LISTING_ITEM_TYPES` (``ListItem``, ``DataItem``,
      ``TreeItem``) — a row is a place to click, never a place to write a file name;
    * its automation id is in the shell's property namespace — ``System.ItemNameDisplay`` and its
      siblings are the column cells of a file list (measured live 2026-10-28);
    * it sits below a :data:`_LISTING_TYPES` container — the general form of the same fact, which is
      what catches a cell whose id says nothing (a ``List`` in an ordinary app).

    The ancestry walk is bounded by :data:`_LISTING_ANCESTRY_DEPTH` and stops at the first window or
    dialog, so it can never climb out of the dialog it was asked about.
    """
    info = node.element_info
    if _control_type(info) in _LISTING_ITEM_TYPES:
        return True
    if str(getattr(info, "automation_id", "") or "").startswith(_SHELL_CELL_ID_PREFIX):
        return True
    current = _parent_info(info)
    for _ in range(_LISTING_ANCESTRY_DEPTH):
        if current is None:
            return False
        control_type = _control_type(current)
        if control_type in _LISTING_TYPES:
            return True
        if control_type in {"Dialog", "Window"}:
            return False
        current = _parent_info(current)
    return False


def _owning_dialog(node: Any) -> Any | None:
    """The dialog that **owns** ``node``, or ``None`` when the element is not inside one (SP-8 1.1).

    Why the guard asks the element instead of the title: GR-032 measured the hole. The model
    addressed Notepad — the *owner* of the Save As dialog — and the control name ``"Name"`` resolved
    to a file-list cell inside that dialog. ``_is_dialog(hit)`` was ``False`` (the title named a
    window), so the GR-021 refusal never ran, the cell accepted the keys, answered ``ok`` and the
    dialog's ``Edit "File name:"`` stayed empty. Whether an element is a cell of a dialog is a
    property of the element, so this walk asks the element and the title cannot decide it.

    The stop rules are :func:`_is_listing_cell`'s, so the two cannot disagree about what a dialog
    is: at most :data:`_LISTING_ANCESTRY_DEPTH` levels up, and the first ``Window`` or ``Dialog``
    ends the walk. A ``Dialog`` is a dialog wherever it sits; a ``Window`` is one only when it is
    *owned*, which is what "another window or dialog encloses it" means — a top-level ``Window`` is
    the window itself, and treating it as a dialog would refuse every write into a window's own
    list.

    Returns:
        The nearest enclosing dialog **wrapper** (a wrapper, not an ``element_info``, because the
        caller renders it with :func:`_dialog_fields`), or ``None``.
    """
    candidate: Any | None = None
    current = _parent_of(node)
    for _ in range(_LISTING_ANCESTRY_DEPTH):
        if current is None:
            return None
        control_type = _control_type(current.element_info)
        if control_type in {"Dialog", "Window"}:
            if candidate is not None:
                # Two boundaries in one chain: the inner one is owned by the outer one, so it is
                # a dialog — and it is the nearer of the two, which is the one that owns the node.
                return candidate
            if control_type == "Dialog":
                return current
            candidate = current  # a Window, waiting to learn whether something encloses it
        current = _parent_of(current)
    return None


def _dialog_fields(wrapper: Any) -> list[tuple[str, str, str]]:
    """The dialog's **own** value-bearing controls as ``(control_type, name, automation_id)``.

    "Own" is the word that matters: anything inside a listing subtree is excluded exactly as the
    renderer excludes it, and a shell property cell is excluded even when the walk did not reach its
    container, so a file row's name cell can never be reported as *the* field a write should use.
    Typed editable controls come first (an ``Edit`` is where a name is written), then ``ComboBox``
    pickers — the order :func:`_dialog_lines` hoists them in, so the name in the refusal is the
    first line the model already saw.
    """
    walked = _entries(wrapper, line_budget=DIALOG_TREE_LINES, depth_budget=DIALOG_TREE_DEPTH)
    typed: list[tuple[str, str, str]] = []
    pickers: list[tuple[str, str, str]] = []
    for info, _depth, listed in walked.entries[1:]:
        control_type = _control_type(info)
        if listed or control_type not in _EDITABLE_TYPES:
            continue
        automation_id = str(getattr(info, "automation_id", "") or "").strip()
        if automation_id.startswith(_SHELL_CELL_ID_PREFIX):
            continue
        field = (
            control_type,
            _clip(_one_line(str(getattr(info, "name", "") or ""))),
            _clip(_one_line(automation_id)),
        )
        (typed if control_type in _TYPED_EDITABLE_TYPES else pickers).append(field)
    return [*typed, *pickers]


def _field_label(field: tuple[str, str, str]) -> str:
    """One field named the way a tree line names it: ``Edit "File name:" [1001]``."""
    control_type, name, automation_id = field
    return f'{control_type} "{name}" [{automation_id}]'


def _listing_refusal(
    *,
    title: str,
    control: str,
    node: Any,
    fields: list[tuple[str, str, str]],
) -> Observation:
    """The honest answer to a write aimed at a listing cell (GR-021).

    Before this, the leaf answered ``ok``: it accepted ``type_keys`` and held nothing, so the write
    and the verify that followed disagreed with a straight face (measured live 2026-10-28 — 8
    characters written, 4 read back). Nothing is focused and nothing is typed here, and the detail
    names the element that was *actually* resolved plus the field to use instead, so the model can
    re-plan from the refusal without another read.
    """
    resolved = _identity(node)
    inside = _field_label(
        (
            str(resolved["controlType"]),
            str(resolved["name"]),
            str(resolved["automationId"]),
        )
    )
    if fields:
        # The *first* field is named in the detail, in the order the renderer hoists them: a
        # `redact_text` detail is clipped at 200 characters, so the instruction comes before the
        # explanation and the whole list stays in `data["fields"]` for the model and the audit row.
        advice = f"write into {_field_label(fields[0])} instead"
    else:
        advice = "read the cell with uia.get_text, or type with input.type_text"
    detail = redact_text(
        f"listing cell, not a form field: {advice}. "
        f'"{control}" is {inside}; nothing was written in "{title}".'
    )
    return Observation(
        status="error",
        summary=f'"{control}" is a listing cell, not a form field',
        detail=detail,
        data={
            "window": title,
            "control": control,
            "resolved": resolved,
            "listingCell": True,
            "fields": [_field_label(field) for field in fields],
            "written": False,
        },
    )



def _find_control(window: Any, control: str) -> Any:
    """Resolve a control inside ``window`` by automation id, exact name, then name substring.

    The precedence matters: an automation id is stable across languages and renames, an exact name
    is what the tree shows, and a substring is the planner's convenience. On a substring tie the
    first *interactive* control wins (a button before the static label that repeats its text) and
    tree order decides after that.

    **An exact-name tie is decided by what the control is for**, not by tree order (GR-020 rider 1).
    A file dialog labels its field ``Text "File name:"`` and names the field itself
    ``Edit "File name:" [1001]``; the label happens to come first, so returning "the first exact
    match" is what made ``uia.set_text`` type into a label (reporting success) and ``uia.get_text``
    read the label back as if it were the value — a write/verify pair that agreed on the wrong
    element (measured, node 5.1(a)). The ranking is
    :func:`_preference`: typed editable (``Edit``/``Document``), then a ``ComboBox``, then anything
    else, then static text — and a **listing cell** loses to a non-listing control of the same kind
    (SP-8 1.1), so a file list's ``Edit "Name"`` cell cannot outrank a real ``Edit "Name"`` field.
    Both tools resolve through this one function, so a write and its verify cannot disagree about
    which element they mean.

    Raises:
        _TargetMissing: the window has no such control.
    """
    needle = control.strip().casefold()
    if not needle:
        raise _TargetMissing("no control was given")
    nodes = window.descendants()
    for node in nodes:
        if str(getattr(node.element_info, "automation_id", "") or "").casefold() == needle:
            return node
    exact = [
        node
        for node in nodes
        if str(getattr(node.element_info, "name", "") or "").casefold() == needle
    ]
    if exact:
        # ``min`` is stable, so the earliest node wins among equally preferred types.
        return min(exact, key=_preference)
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


def _preference(node: Any) -> int:
    """How well a control type can *hold* a value; lower wins on an exact-name tie.

    ``Document``/``Edit`` first (a path or a name is written there), then ``ComboBox`` (the pickers,
    and the host a file dialog's edit sometimes hides inside), then every other control, and static
    text last — a label is a description of a field, never the field.

    A **listing cell** loses the tie to a non-listing control of the same kind (SP-8 node 1.1),
    which is the difference between "the field the model meant" and "a row of the file list": the
    measured Save As dialog names every file row's name cell ``Edit "Name"``, and a window that also
    has a real ``Edit "Name"`` form field must resolve to the field. The rank table is
    :data:`_TIE_RANK`, so the two facts — what a control is for, and whether it is a listing cell —
    are read in one place.
    """
    control_type = _control_type(node.element_info)
    if control_type in _TYPED_EDITABLE_TYPES:
        kind = "typed"
    elif control_type in _EDITABLE_TYPES:
        kind = "picker"
    elif control_type in _STATIC_TYPES:
        kind = "static"
    else:
        kind = "other"
    return _TIE_RANK[(kind, _is_listing_cell(node))]


def _focus(node: Any) -> None:
    """Best-effort focus: a window that refuses it is still clickable, so this never raises."""
    try:
        node.set_focus()
    except Exception:
        logger.debug("set_focus was refused; continuing without it", exc_info=True)


def _line(info: Any, depth: int) -> str:
    """One compact tree line: ``ControlType "name" [auto_id] (x,y,w,h)``, clipped and quoted."""
    left, top, right, bottom = _bounds(info)
    control_type = _control_type(info) or "Unknown"
    name = _clip(_one_line(str(getattr(info, "name", "") or "")))
    automation_id = _clip(_one_line(str(getattr(info, "automation_id", "") or "")))
    return (
        f"{'  ' * depth}{control_type} "
        f'"{name}" [{automation_id}] '
        f"({left},{top},{right - left},{bottom - top})"
    )


def _identity(node: Any) -> dict[str, object]:
    """Which element a call actually resolved: enough to tell two same-named controls apart.

    The shape mirrors :func:`_line` (control type, name, automation id) minus the rectangle, because
    it answers "which one did you touch?" and not "where is it?".
    """
    info = node.element_info
    return {
        "controlType": _control_type(info),
        "name": _clip(_one_line(str(getattr(info, "name", "") or ""))),
        "automationId": _clip(_one_line(str(getattr(info, "automation_id", "") or ""))),
    }


def _control_type(info: Any) -> str:
    """An element's UIA control type, or ``""`` when the element refuses to report one."""
    return str(getattr(info, "control_type", "") or "")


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


def _has_area(info: Any) -> bool:
    """Whether an element's rectangle has both a width and a height (GR-023).

    The filter behind :func:`_tree_job`: a zero-width or zero-height element cannot be clicked —
    :func:`_click_job` refuses it for exactly that reason — so rendering it only invites the model
    to spend a step discovering that. A missing rectangle reads as ``(0,0,0,0)`` (:func:`_bounds`),
    so an element that refuses to say where it is counts as no area: unverifiable is not clickable.
    """
    left, top, right, bottom = _bounds(info)
    return right > left and bottom > top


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
