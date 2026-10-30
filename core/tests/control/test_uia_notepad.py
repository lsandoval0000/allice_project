"""Node 3.2 on the real app: Notepad, driven through the UIA layer, marked ``notepad``.

Every test here launches its own ``notepad.exe`` and terminates exactly that process in teardown —
nothing else on the desktop is touched, and no window is left behind. The module-level marker is
what keeps the default ``addopts`` from running desktop automation in a headless check; here it is
opted into with ``uv run pytest -q -m notepad``.

The tests are the evidence for node 3.2's acceptance list: (a) a live window is listed with its
pid, (b) the rendered tree contains the editor control in the compact format, (c) ``set_text`` and
``get_text`` round-trip through the app, (d) a real click opens the File menu and a menu item
appears.

Waiting is asynchronous on purpose: the same primitives under test are used to notice the window, so
no second event loop is needed and the wait exercises ``uia_windows`` once more.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from collections.abc import Iterator
from typing import Any, Final

import pytest

from allice_core.control import input as input_layer
from allice_core.control import uia
from allice_core.control.registry import Observation

pytestmark = pytest.mark.notepad

#: How long to wait for Notepad's window to appear before failing the test.
WINDOW_TIMEOUT_SECONDS: Final = 20.0

#: How often the wait re-reads the window list.
_POLL_SECONDS: Final = 0.25


@pytest.fixture
def notepad() -> Iterator[subprocess.Popen[bytes]]:
    """Launch one Notepad and terminate it afterwards, whatever the test does."""
    process = subprocess.Popen(["notepad.exe"])
    try:
        yield process
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover - Notepad always terminates
            process.kill()


def _windows(outcome: Observation) -> list[dict[str, Any]]:
    """``data["windows"]`` as a typed list (``Observation.data`` is ``Mapping[str, object]``)."""
    value = outcome.data["windows"]
    assert isinstance(value, list), value
    return [window for window in value if isinstance(window, dict)]


def _lines(outcome: Observation) -> list[str]:
    """``data["lines"]`` as a typed list."""
    value = outcome.data["lines"]
    assert isinstance(value, list), value
    return [str(line) for line in value]


def _reported_title(outcome: Observation) -> str:
    """``data["window"]`` as the title that was actually resolved."""
    value = outcome.data["window"]
    assert isinstance(value, str), value
    return value


def _listing_cell_name(lines: list[str]) -> str:
    """The name of the dialog's first shell property cell — ``Name`` on an English Windows.

    The measured Save As dialog names its file-list column cells ``Name``/``Date modified``/… and
    gives them automation ids in the ``System.`` namespace; GR-032's write aimed at the first of
    them. Reading the name from the rendered tree keeps the test honest on a Spanish Windows
    (``Nombre``) without weakening what it proves: a name that **only a listing cell carries**.
    """
    for line in lines:
        if "[System." not in line:
            continue
        quoted = line.split('"')
        if len(quoted) >= 3 and quoted[1].strip():
            return quoted[1]
    pytest.fail(
        "the dialog's listing has no shell property cell to aim a write at:\n" + "\n".join(lines)
    )


async def _wait_for_notepad(pid: int) -> list[dict[str, Any]]:
    """The windows of ``pid``, polled until UIA can see at least one."""
    deadline = time.monotonic() + WINDOW_TIMEOUT_SECONDS
    while True:
        outcome = await uia.uia_windows()
        assert outcome.status == "ok", outcome.detail
        windows = [window for window in _windows(outcome) if window["pid"] == pid]
        if windows:
            return windows
        if time.monotonic() >= deadline:  # pragma: no cover - a desktop session always shows it
            pytest.fail(f"notepad.exe (pid {pid}) never appeared to UIA")
        await asyncio.sleep(_POLL_SECONDS)


async def test_a_live_notepad_is_listed_with_its_identity(notepad: subprocess.Popen[bytes]) -> None:
    """Node 3.2 a: ``uia_windows`` reports a top-level window with title, pid, class and rect."""
    windows = await _wait_for_notepad(notepad.pid)

    assert len(windows) == 1, windows
    window = windows[0]
    assert set(window) == {"title", "pid", "class_name", "rect"}
    assert str(window["title"]).endswith("Notepad"), window["title"]
    assert window["class_name"] == "Notepad"
    rect = window["rect"]
    assert isinstance(rect, dict)
    assert set(rect) == {"left", "top", "right", "bottom"}
    assert rect["right"] > rect["left"] and rect["bottom"] > rect["top"]


async def test_the_tree_contains_the_editor_control(notepad: subprocess.Popen[bytes]) -> None:
    """Node 3.2 b: the rendered tree stays in the compact format and names the editor."""
    await _wait_for_notepad(notepad.pid)
    outcome = await uia.uia_tree("Notepad")

    assert outcome.status == "ok", outcome.detail
    assert outcome.tree_unusable is False
    lines = _lines(outcome)
    assert 3 <= len(lines) <= uia.MAX_TREE_LINES
    assert _reported_title(outcome).endswith("Notepad")

    editors = [line for line in lines if line.lstrip().startswith('Edit "')]
    assert editors, "no Edit control in the tree:\n" + "\n".join(lines)
    # `  Edit "Text Editor" [15] (755,553,884,618)` - the format node 3.2 b specifies.
    editor = editors[0]
    assert editor.startswith("  Edit "), editor
    assert "[15]" in editor, editor
    assert editor.rstrip().endswith(")"), editor


async def test_set_text_and_get_text_round_trip(notepad: subprocess.Popen[bytes]) -> None:
    """Node 3.2 c: the write lands in the app, reads back, and the path taken is recorded."""
    await _wait_for_notepad(notepad.pid)
    wrote = await uia.uia_set_text("Notepad", "Text Editor", "hola")

    assert wrote.status == "ok", wrote.detail
    assert wrote.data["path"] in {"set_edit_text", "type_keys"}
    assert wrote.data["chars"] == 4

    read = await uia.uia_get_text("Notepad", "Text Editor")
    assert read.status == "ok", read.detail
    text = read.data["text"]
    assert isinstance(text, str)
    # `set_edit_text` replaces; the `type_keys` fallback appends at the caret (documented).
    if wrote.data["path"] == "set_edit_text":
        assert text == "hola"
    else:  # pragma: no cover - this machine's Notepad exposes the ValuePattern
        assert text.endswith("hola")


async def test_clicking_the_file_menu_opens_it(notepad: subprocess.Popen[bytes]) -> None:
    """Node 3.2 d: a real ``click_input`` on the File menu item opens a menu with real items."""
    await _wait_for_notepad(notepad.pid)
    clicked = await uia.uia_click("Notepad", "File")

    assert clicked.status == "ok", clicked.detail
    rect = clicked.data["rect"]
    assert isinstance(rect, dict)
    assert rect["right"] > rect["left"] and rect["bottom"] > rect["top"]

    # The popup is part of the window's UIA subtree once it is open, so the same read proves it.
    outcome = await uia.uia_tree("Notepad")
    menu_items = [line for line in _lines(outcome) if "MenuItem" in line]
    assert any("Save" in line for line in menu_items), "\n".join(_lines(outcome))


async def test_an_unknown_control_is_an_error_not_an_exception(
    notepad: subprocess.Popen[bytes],
) -> None:
    """Node 3.2 f: a locator that matches nothing is an observation the planner can re-plan on."""
    await _wait_for_notepad(notepad.pid)
    outcome = await uia.uia_get_text("Notepad", "definitely-not-a-control")

    assert outcome.status == "error"
    assert "definitely-not-a-control" in outcome.summary
    assert outcome.target_missing is True, "a bad control name is not an unreadable window"
    assert outcome.tree_unusable is False


#: The titles a model would try for Notepad's save dialog: English and Spanish Windows. Both are
#: what the measured live run (node 5.1(a)) named, and neither is a top-level window.
SAVE_AS_TITLES: Final = ("Save As", "Guardar como")


async def _open_save_as() -> Observation:
    """Press ``ctrl+s`` in Notepad and return the first tree read that resolves the dialog."""
    pressed = await input_layer.hotkey("ctrl", "s")
    assert pressed.status == "ok", pressed.detail
    last: Observation | None = None
    deadline = time.monotonic() + WINDOW_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        for title in SAVE_AS_TITLES:
            outcome = await uia.uia_tree(title)
            if outcome.status == "ok":
                return outcome
            last = outcome
        await asyncio.sleep(_POLL_SECONDS)
    pytest.fail(f"ctrl+s did not open a dialog titled any of {SAVE_AS_TITLES}; last: {last}")


async def test_the_save_as_dialog_is_reachable_by_its_title(
    notepad: subprocess.Popen[bytes],
) -> None:
    """Node 5.1(a) + SP-8 1.1, live: the dialog ``ctrl+s`` opens is a descendant of Notepad, it is
    usable, and a write aimed at a *listing cell* is refused while the real field still takes text.

    Four claims, all measured rather than assumed: the dialog resolves from the title a model would
    use (it is *not* in ``Desktop.windows()``, which is why this failed on 2026-10-28); its editable
    field is in the head of the rendered tree (so the 500-character observation keeps it); a write
    addressed to the **owner window** by a name only a file-list cell carries is refused with the
    field named — the GR-032 shape, which used to land in the cell and report ``ok``; and the field
    itself still accepts a path, which is what finishes the scenario.

    The dialog is closed with Escape and Notepad is terminated by the fixture: nothing is saved.
    """
    await _wait_for_notepad(notepad.pid)
    try:
        dialog = await _open_save_as()

        assert dialog.data["dialog"] is True
        lines = _lines(dialog)
        # The field is the first *hoisted control* — not a file-list column cell, which is what the
        # real tree is full of (52 Edits named Name/Date modified/Type/Size live under the list).
        assert lines[0].startswith("Window "), lines[0]
        field = lines[1].lstrip()
        assert field.startswith('Edit "'), field
        name = field.split('"')[1]
        assert name.strip(), field
        folded = name.casefold()
        assert "file name" in folded or "nombre" in folded, (
            "the head of a save dialog must be its file-name field, not its chrome: " + field
        )
        assert not any("Date modified" in line for line in lines[1:4]), lines[:4]

        # GR-032 / SP-8 1.1, live: the stopping call of the fifth attempt was a write addressed to
        # the *owner* window (`Notepad`) with a name only a listing cell carries (`Name`), which
        # resolved the file-list cell and reported success. It must now be refused, and the refusal
        # must name the dialog's real field so the model can correct itself in one step.
        owner = (await _wait_for_notepad(notepad.pid))[0]["title"]
        cell = _listing_cell_name(lines)
        refused = await uia.uia_set_text(str(owner), cell, "sp8_1_1_refused.txt")
        assert refused.status == "error", refused.summary
        assert refused.data["listingCell"] is True
        assert refused.data["written"] is False
        assert f'Edit "{name}"' in refused.detail, refused.detail
        assert refused.data["window"] == _reported_title(dialog), refused.data["window"]

        # Reachable *and* writable: the model's next step is uia.set_text(window, control, path).
        # GR-020 rider 1, live: the name "File name:" matches both the dialog's *label* and its
        # `Edit [1001]`, and the write must reach the field — not the text that labels it.
        wrote = await uia.uia_set_text(_reported_title(dialog), name, "sp6_51_dialog_probe.txt")
        assert wrote.status == "ok", wrote.detail
        assert wrote.data["chars"] == len("sp6_51_dialog_probe.txt")
        resolved = wrote.data["resolved"]
        assert isinstance(resolved, dict), resolved
        assert resolved["controlType"] == "Edit", resolved

        read = await uia.uia_get_text(_reported_title(dialog), name)
        assert read.status == "ok", read.detail
        assert read.data["resolved"] == resolved, "the verify must read the element the write used"
        assert read.data["text"] == "sp6_51_dialog_probe.txt", read.data["text"]
    finally:
        await input_layer.hotkey("escape")
