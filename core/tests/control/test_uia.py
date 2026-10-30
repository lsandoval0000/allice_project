"""The UIA layer's offline contract: laziness, the compact tree, the timeout, failure as data.

Nothing here touches a real window — the desktop tests live in ``test_uia_notepad.py`` behind the
``notepad`` marker. What *is* provable offline is exactly what breaks silently in production: that
importing the module loads no COM library, that the tree renderer stays inside its line/depth/
character budgets, that a hung call is abandoned instead of parking a task, and that a failure comes
back as an ``Observation`` rather than an exception in the planner.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest

from allice_core.control import planner as planner_module
from allice_core.control import uia
from allice_core.control.planner import MAX_OBSERVATION_CHARS
from allice_core.control.registry import Observation

#: Module root (``core/``) so the subprocess below can import ``allice_core`` the way pytest does.
CORE_ROOT: Final = Path(__file__).resolve().parents[2]

#: The probe run in a fresh interpreter: it imports the module and prints which automation libraries
#: ended up in ``sys.modules``. A subprocess is used because another test in this session imports
#: pywinauto for real, which would make an in-process assertion a lie about import-time behaviour.
_IMPORT_PROBE: Final = (
    "import sys, allice_core.control.uia;"
    "print(sorted({n.split('.')[0] for n in sys.modules}"
    " & {'pywinauto', 'comtypes', 'pyautogui', 'pyperclip', 'mss'}))"
)


@dataclass
class _FakeRect:
    """A UIA ``RECT``: physical pixels, ``right``/``bottom`` exclusive."""

    left: int = 0
    top: int = 0
    right: int = 10
    bottom: int = 10


@dataclass
class _FakeInfo:
    """The ``element_info`` a fake node exposes."""

    control_type: str
    name: str = ""
    automation_id: str = ""
    rectangle: _FakeRect = field(default_factory=_FakeRect)
    #: What ``wrapper.process_id()``/``wrapper.class_name()`` answer — the two identifiers
    #: ``uia.list_windows`` prints beside a title and the ``pid:``/``class:`` locators match.
    process_id: int = 0
    class_name: str = ""
    #: What ``element_info.parent`` returns: wired by ``_FakeNode`` so the listing-ancestry rule
    #: (GR-021) can be exercised offline, the way pywinauto's ``UIAElementInfo.parent`` answers.
    parent: _FakeInfo | None = None


class _FakeNode:
    """A stand-in for a pywinauto wrapper: an element, its children and its title."""

    def __init__(self, info: _FakeInfo, children: list[_FakeNode] | None = None) -> None:
        self.element_info = info
        self._children = list(children or ())
        self._title = info.name
        #: The parent *node*, so ``parent()`` answers the way ``BaseWrapper.parent()`` does — the
        #: owning-dialog walk (SP-8 1.1) climbs wrappers, not ``element_info`` objects.
        self._parent: _FakeNode | None = None
        for child in self._children:
            child.element_info.parent = info
            child._parent = self
        #: Recorders: the point of a click test is that nothing reached the pointer.
        self.clicks = 0
        self.focused = 0
        #: What a write left behind, and which path it took (``set_edit_text`` vs ``type_keys``).
        self.value = ""
        self.typed = 0

    def parent(self) -> _FakeNode | None:
        """The parent wrapper (``None`` at the top of the fake tree)."""
        return self._parent

    def children(self) -> list[_FakeNode]:
        return self._children

    def descendants(self) -> list[_FakeNode]:
        """Every element below this one, breadth-first (what pywinauto's wrapper returns)."""
        found: list[_FakeNode] = []
        queue = list(self._children)
        while queue:
            node = queue.pop(0)
            found.append(node)
            queue.extend(node._children)
        return found

    def window_text(self) -> str:
        return self._title

    def process_id(self) -> int:
        """The owner process, as pywinauto's ``BaseWrapper.process_id`` reports it."""
        return self.element_info.process_id

    def class_name(self) -> str:
        """The window class, as pywinauto's ``BaseWrapper.class_name`` reports it."""
        return self.element_info.class_name

    def click_input(self) -> None:
        self.clicks += 1

    def set_focus(self) -> None:
        self.focused += 1

    def set_edit_text(self, text: str) -> None:
        """The ValuePattern write (``EditWrapper.set_text`` is an alias of this)."""
        self.value = text

    def get_value(self) -> str:
        """The ValuePattern read."""
        return self.value

    def type_keys(self, text: str, **_kwargs: object) -> None:
        """The documented fallback: types at the caret, so it appends."""
        self.value += text
        self.typed += 1


class _FakeDesktop:
    """A stand-in for ``Desktop(backend="uia")``: only ``windows()`` is ever used."""

    def __init__(self, windows: list[_FakeNode]) -> None:
        self._windows = windows

    def windows(self) -> list[_FakeNode]:
        return list(self._windows)


def _node(
    control_type: str,
    name: str = "",
    automation_id: str = "",
    *,
    rect: _FakeRect | None = None,
    children: list[_FakeNode] | None = None,
    pid: int = 0,
    class_name: str = "",
) -> _FakeNode:
    """Build one fake node with a 10x10 rectangle unless one is given."""
    info = _FakeInfo(
        control_type=control_type,
        name=name,
        automation_id=automation_id,
        rectangle=rect if rect is not None else _FakeRect(),
        process_id=pid,
        class_name=class_name,
    )
    return _FakeNode(info, children)


def _window(children: list[_FakeNode]) -> _FakeNode:
    """A fake top-level window named ``Fake Window`` with the given children."""
    return _FakeNode(_FakeInfo(control_type="Window", name="Fake Window"), children)


def _render(
    root: _FakeNode,
    monkeypatch: pytest.MonkeyPatch,
    *,
    max_lines: int = uia.MAX_TREE_LINES,
    max_depth: int = uia.MAX_TREE_DEPTH,
    nested: bool = False,
) -> Observation:
    """Run the tree job against a fake window (no worker: only the renderer is under test)."""
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(root, nested=nested))
    return uia._tree_job("Fake", max_lines, max_depth)


def _desktop_with(*windows: _FakeNode) -> _FakeDesktop:
    """A fake desktop whose ``windows()`` lists exactly ``windows``, in Z-order."""
    return _FakeDesktop(list(windows))


def _lines(outcome: Observation) -> list[str]:
    """``data["lines"]`` as a typed list (``Observation.data`` is a ``Mapping[str, object]``)."""
    value = outcome.data["lines"]
    assert isinstance(value, list), value
    return [str(line) for line in value]


def test_the_five_primitives_exist_and_are_async() -> None:
    """Node 3.2 a/e: five coroutines, and the plan's constants exported as documented."""
    primitives = (
        uia.uia_windows,
        uia.uia_tree,
        uia.uia_set_text,
        uia.uia_get_text,
        uia.uia_click,
    )
    for function in primitives:
        assert inspect.iscoroutinefunction(function), function
    assert uia.UIA_TIMEOUT_SECONDS == 8
    assert uia.MAX_TREE_LINES == 200
    assert uia.MAX_TREE_DEPTH == 6


def test_importing_the_module_imports_no_automation_library() -> None:
    """Node 3.2 a: ``import allice_core.control.uia`` must not import pywinauto (or its peers)."""
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        cwd=CORE_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]", f"an import pulled in automation: {result.stdout}"


def test_the_automation_library_is_imported_inside_a_function_only() -> None:
    """The laziness above is a property of the source, not a lucky import order."""
    source = Path(uia.__file__).read_text(encoding="utf-8")
    forbidden = ("pywinauto", "comtypes", "mss", "pyautogui")
    top_level: list[str] = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            top_level.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            top_level.append(node.module or "")

    assert not [name for name in top_level if name.startswith(forbidden)]
    # The library is imported, just not at module scope: it is imported inside ``_desktop``.
    assert "from pywinauto import Desktop" in source
    assert "def _desktop()" in source


def test_a_slow_call_is_abandoned_reported_as_timeout_and_the_worker_replaced() -> None:
    """Node 3.2 e: a hung call yields ``timeout`` and the next call is not queued behind it."""
    before = uia._worker.generation

    outcome = asyncio.run(uia._run("probe", lambda: time.sleep(0.6), timeout=0.05))

    assert outcome.status == "timeout"
    assert outcome.detail == uia.UIA_TIMEOUT_DETAIL
    assert outcome.data["timeoutSeconds"] == 0.05
    assert uia._worker.generation == before + 1, "the wedged pool must be replaced, not reused"

    # The replacement pool is usable immediately, even while the abandoned job is still sleeping.
    after = asyncio.run(uia._run("fast probe", lambda: "done", timeout=2))
    assert after.status == "ok"
    assert after.data["result"] == "done"


def test_a_raising_job_becomes_a_redacted_error_observation() -> None:
    """Node 3.2 f: a COM failure is data, and a credential in it never reaches the detail."""

    def explode() -> object:
        raise RuntimeError("cannot reach the control (password=hunter2)")

    outcome = asyncio.run(uia._run("probe", explode))

    assert outcome.status == "error"
    assert "hunter2" not in outcome.detail
    assert "[redacted]" in outcome.detail


def test_a_missing_window_is_an_error_naming_the_title(monkeypatch: pytest.MonkeyPatch) -> None:
    """A locator that matches nothing is a plain error observation (the planner's re-plan cue)."""

    def missing(title: str) -> object:
        raise uia._TargetMissing(f"no top-level window matches {title!r}")

    monkeypatch.setattr(uia, "_find_window", missing)
    outcome = asyncio.run(uia._run("tree", lambda: uia._tree_job("Nope", 200, 6)))

    assert outcome.status == "error"
    assert "'Nope'" in outcome.summary
    assert "Traceback" not in outcome.detail


def test_the_tree_uses_the_compact_line_format(monkeypatch: pytest.MonkeyPatch) -> None:
    """``ControlType "name" [auto_id] (x,y,w,h)``, indented by two spaces per level."""
    editor = _node(
        "Edit",
        "Text Editor",
        "15",
        rect=_FakeRect(left=100, top=200, right=500, bottom=300),
    )
    root = _window([editor, _node("Button", "Save", "", rect=_FakeRect(0, 0, 30, 40))])

    outcome = _render(root, monkeypatch)

    assert outcome.status == "ok"
    assert outcome.data["window"] == "Fake Window"
    assert _lines(outcome) == [
        'Window "Fake Window" [] (0,0,10,10)',
        '  Edit "Text Editor" [15] (100,200,400,100)',
        '  Button "Save" [] (0,0,30,40)',
    ]
    assert outcome.tree_unusable is False


def test_an_anonymous_container_costs_no_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """A ``Pane`` with no name and no id is collapsed: its children take its depth."""
    pane = _node("Pane", children=[_node("Button", "OK")])

    lines = _lines(_render(_window([pane]), monkeypatch))

    assert lines == ['Window "Fake Window" [] (0,0,10,10)', '  Button "OK" [] (0,0,10,10)']


def test_a_named_container_keeps_its_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """Collapsing is for *anonymous* containers only; a named one is information the model needs."""
    pane = _node("Pane", "Explorer body", children=[_node("Button", "OK")])

    lines = _lines(_render(_window([pane]), monkeypatch))

    # Both lines are rendered with their real depths. The button comes first because a window's
    # lines are a spread across classes (GR-020 rider 2) and an actionable control outranks chrome —
    # the indentation still says where the button sits.
    assert sorted(lines[1:]) == [
        '    Button "OK" [] (0,0,10,10)',
        '  Pane "Explorer body" [] (0,0,10,10)',
    ]


def test_values_are_clipped_and_one_line_per_control(monkeypatch: pytest.MonkeyPatch) -> None:
    """Node 3.2 b: values are truncated to 80 chars, and a quote/newline cannot break the format."""
    long_name = "x" * 120
    root = _window([_node("Button", long_name), _node("Text", 'Save "as"\nnow')])

    lines = _lines(_render(root, monkeypatch))

    assert len(lines) == 3, "a newline inside a name must not create a second line"
    assert lines[2] == '  Text "Save \'as\' now" [] (0,0,10,10)'
    rendered_name = lines[1].split('"')[1]
    assert len(rendered_name) == 80
    assert rendered_name.endswith("...")


def test_the_line_budget_cuts_the_tree_and_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """Node 3.2 b: at most ``max_lines`` lines, and ``truncated`` tells the planner it was cut."""
    root = _window([_node("Button", f"button {index}") for index in range(50)])

    outcome = _render(root, monkeypatch, max_lines=5)

    assert outcome.data["lineCount"] == 5
    assert len(_lines(outcome)) == 5
    assert outcome.data["truncated"] is True
    assert "cut at 5 lines" in outcome.summary


def test_the_depth_budget_stops_the_walk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Node 3.2 b: ``max_depth`` bounds the walk instead of trusting a tree to be shallow."""
    deepest = _node("Button", "bottom")
    for level in range(10):
        deepest = _node("Pane", f"level {level}", children=[deepest])

    lines = _lines(_render(_window([deepest]), monkeypatch, max_depth=3))

    assert len(lines) == 4, lines
    assert '"bottom"' not in "\n".join(lines)


def test_a_tree_with_nothing_named_is_flagged_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    """``tree_unusable`` is the signal the grounding policy reads (node 4.2), so it is set here."""
    outcome = _render(_window([_node("Text"), _node("Text")]), monkeypatch)

    assert outcome.tree_unusable is True


def test_two_lines_or_fewer_is_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    """A window that exposes one child is not a usable observation, however it is named."""
    outcome = _render(_window([_node("Button", "OK")]), monkeypatch)

    assert outcome.data["lineCount"] == 2
    assert outcome.tree_unusable is True


# ------------------------------------------------------------------ dialogs and locator failures
#
# The two live failures of 2026-10-28 (node 5.1) are reproduced here with fake element trees, which
# is what makes them regression tests: (a) the Save As dialog is a *descendant* of the window that
# owns it, so a top-level-only title search cannot see it; (b) a tree that is empty is a different
# fact from a title that matched nothing, and only the first one means "UIA cannot see this window".


def _save_as_dialog(name: str = "Save As") -> _FakeNode:
    """A file dialog shaped like the measured one: chrome above the field that finishes the task.

    The shape is copied from the real tree measured on 2026-10-28 (170 lines, re-measured for
    GR-021): a ``Pane`` named ``Shell Folder View`` holding a ``List`` whose column header is a
    ``SplitButton "Name" [System.ItemNameDisplay]`` followed by ``Edit`` column cells
    (``Name``/``Date modified``/``Type``/``Size``), then one ``ListItem`` per file carrying the same
    cells — and, below all of that, the ``Edit "File name:" [1001]`` that the task needs. That is
    exactly why the field is hoisted, why a listing is rendered last behind a marker, and why a cell
    is refused as a write target.

    Every row gets its *own* cell nodes, the way the real tree does: sharing one list of cells
    between parents would make ``descendants()`` return an element twice and give it one parent.
    """

    def _cells() -> list[_FakeNode]:
        return [
            _node("Edit", "Name", "System.ItemNameDisplay"),
            _node("Edit", "Date modified", "System.DateModified"),
            _node("Edit", "Type", "System.ItemTypeText"),
            _node("Edit", "Size", "System.Size"),
        ]

    listing = _node(
        "Pane",
        "Shell Folder View",
        "listview",
        children=[
            _node(
                "List",
                "Items View",
                children=[
                    _node(
                        "Header",
                        "Header",
                        children=[
                            # The real header cell is not an Edit: it is the sortable column button,
                            # and it carries the same automation id as every row's name cell.
                            _node("SplitButton", "Name", "System.ItemNameDisplay"),
                            *(_cells()[1:]),
                        ],
                    ),
                    *(
                        _node(
                            "ListItem",
                            f"document {index}",
                            str(index),
                            children=[
                                *_cells(),
                                # An ordinary id: only its container says it is a listing cell.
                                _node("Edit", "Status", "StatusColumn"),
                            ],
                        )
                        for index in range(6)
                    ),
                ],
            )
        ],
    )
    field: _FakeNode = _node(
        "Edit",
        "File name:",
        "1001",
        rect=_FakeRect(left=891, top=939, right=1682, bottom=956),
    )
    for level in range(8):
        field = _node("Pane", f"host {level}", children=[field])
    return _node(
        "Window",
        name,
        "",
        rect=_FakeRect(left=755, top=510, right=1715, bottom=1050),
        children=[
            # The measured shadow: the label that names the field is a *Text* with the same name,
            # and it comes first in tree order — which is why "the first exact match" was a label.
            _node("Text", "File name:", "SaveDialogLabel"),
            _node("Pane", "Command Module", "FolderBandModuleInner", children=[
                _node("Button", "&Help", "HelpButton"),
                _node("Button", "New folder", "NewFolder"),
            ]),
            listing,
            field,
            _node("ComboBox", "File name:", "FileNameControlHost"),
            _node("ComboBox", "Save as type:", "FileTypeControlHost"),
            _node("Button", "&Save", "1"),
            _node("Button", "Cancel", "2"),
        ],
    )


@pytest.mark.parametrize(
    ("dialog_title", "requested"),
    [
        ("Save As", "Save As"),  # English Windows
        ("Guardar como", "guardar como"),  # Spanish Windows, and case-insensitively
        ("Save As", "SAVE AS"),
    ],
)
def test_an_owned_dialog_resolves_by_the_title_a_model_would_use(
    dialog_title: str,
    requested: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.1(a) — before: `no top-level window matches 'Save As'` (the dialog is a *descendant*);
    after: the title resolves to the dialog itself, in English and in Spanish.
    """
    dialog = _save_as_dialog(dialog_title)
    notepad = _node("Window", "Untitled - Notepad", "Notepad", children=[dialog])
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(notepad))

    hit = uia._find_window(requested)

    assert hit.wrapper is dialog, "the title must resolve to the dialog, not to its owner"
    assert hit.nested is True
    assert uia._is_dialog(hit) is True


def test_an_exact_dialog_title_beats_a_partial_window_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dialog whose name *is* the request outranks a window that merely contains it."""
    dialog = _save_as_dialog()
    notepad = _node("Window", "Untitled - Notepad", children=[dialog])
    other = _node("Window", "Report - Save As notes.txt")
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(other, notepad))

    hit = uia._find_window("Save As")

    assert hit.wrapper is dialog


def test_the_owned_dialog_search_stops_at_its_documented_depth_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scan is bounded on purpose: a "dialog" deeper than the bound is a clean miss.

    A miss is the honest answer — the model gets `target_missing` and its re-plan cue — and it costs
    the search no more than the bound, so a wrong title can never spend the 8 s timeout.
    """
    deep: _FakeNode = _node("Window", "Save As")
    for _level in range(uia._DIALOG_SEARCH_DEPTH + 1):
        deep = _node("Pane", children=[deep])
    notepad = _node("Window", "Untitled - Notepad", children=[deep])
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(notepad))

    with pytest.raises(uia._TargetMissing):
        uia._find_window("Save As")


def test_a_missing_title_names_what_was_searched_and_is_not_an_unusable_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.1(a) — before: a locator miss came back as "UIA is unusable" and ended the task;
    after: an ordinary ``error`` with ``target_missing`` that names what was searched.

    Both halves are asserted here: a wrong *name* is ``target_missing`` (recoverable, and never a
    ``tree_unusable`` verdict), and its detail says what was searched so the model can re-plan.
    """
    notepad = _node("Window", "Untitled - Notepad")
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(notepad))

    outcome = asyncio.run(uia.uia_tree("Guardar como"))

    assert outcome.status == "error"
    assert outcome.target_missing is True
    assert outcome.tree_unusable is False, "a bad name is not evidence that the tree is unreadable"
    assert "'Guardar como'" in outcome.summary
    assert "1 top-level window(s)" in outcome.detail
    assert "the dialogs inside them" in outcome.detail
    assert "uia.list_windows" in outcome.detail


def test_a_dialog_renders_the_field_that_finishes_the_task_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.1(a) — before: the 200-line/6-deep budget never showed `Edit "File name:"`; after: it
    is the first hoisted control, ahead of the file list's 52 column cells.
    """
    outcome = _render(_save_as_dialog(), monkeypatch, nested=True)

    assert outcome.status == "ok"
    assert outcome.data["dialog"] is True
    lines = _lines(outcome)
    assert lines[0].startswith('Window "Save As"'), lines[0]
    # The field is the first hoisted control, ahead of the pickers, the buttons and the file list.
    assert lines[1].startswith('  Edit "File name:" [1001]'), lines[:4]
    # The listing's column cells are Edits too, and they are not hoisted: the head is a form.
    assert not any("Date modified" in line for line in lines[1:6]), lines[:6]
    # The raised depth floor is what makes the eight-pane walk reach the field at all: read as an
    # ordinary window (depth 6) the same tree stops above it.
    window_view = _lines(_render(_save_as_dialog(), monkeypatch, nested=False))
    assert not any('Edit "File name:"' in line for line in window_view), window_view


def test_the_model_actually_receives_the_file_name_field_of_a_dialog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end of the chain: the observation the planner hands the model names the field.

    Without the controls-first rendering the 500-character budget keeps the dialog's *chrome* (its
    file-list column cells and header) and drops the field, which is the third measured cause of the
    failed live save (node 5.1(a)).
    """
    outcome = _render(_save_as_dialog(), monkeypatch, nested=True)
    payload: dict[str, object] = {
        "status": outcome.status,
        "summary": outcome.summary,
        "data": dict(outcome.data),
    }

    rendered = planner_module._render(payload)

    assert len(rendered) <= MAX_OBSERVATION_CHARS
    parsed = json.loads(rendered)
    assert any("File name" in line for line in parsed["data"]["lines"]), rendered
    assert not any("Date modified" in line for line in parsed["data"]["lines"]), rendered


# ------------------------------------------------------- GR-021: a listing is not a form
#
# The measured failure (node 5.1(a), third pass): the Save As dialog's own
# `Edit "File name:" [1001]` was the first hoisted line and the model still aimed a write at
# `System.ItemNameDisplay` — the *column cell* of the file list (and, on the real tree, its
# sortable header). The leaf accepted the synthetic keys, answered `ok`, and kept nothing:
# "wrote 8 character(s) … via type_keys", read back 4. The render now puts the whole listing last
# behind a marker, and a listing cell is refused as a write target with the dialog's own field named
# in the refusal.


def test_a_dialogs_listing_is_rendered_last_behind_a_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before: cells sat between the field and the buttons; after: one labelled block at the tail.

    Three positions are asserted, not just their presence: the field comes first, the marker comes
    after every form control, and nothing that is a field or a button follows the marker — which is
    what makes a cell impossible to mistake for a place to type a name.
    """
    lines = _lines(_render(_save_as_dialog(), monkeypatch, nested=True))

    field = next(
        index for index, line in enumerate(lines) if 'Edit "File name:" [1001]' in line
    )
    marker = lines.index(uia._LISTING_MARKER)
    first_cell = next(
        index for index, line in enumerate(lines) if "System.ItemNameDisplay" in line
    )
    assert field < marker < first_cell, lines[:8]
    # Everything after the marker is listing content at its real depth: no *hoisted* form line — the
    # renderer prints form controls at exactly one indent level — can follow it.
    hoisted = [
        line for line in lines[marker:] if line.startswith("  ") and not line.startswith("   ")
    ]
    assert not hoisted, hoisted
    assert not any('ComboBox "' in line for line in lines[marker:]), lines[marker:]
    assert not any('Edit "File name:"' in line for line in lines[marker:]), lines[marker:]
    # The listing keeps its real depths, and its container is part of the labelled block.
    assert any('List "Items View"' in line for line in lines[marker:]), lines[marker:]


def test_the_dialog_payload_reaches_the_model_with_the_field_ahead_of_every_cell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end of the chain: whatever the 500-character budget keeps, the field precedes a cell."""
    outcome = _render(_save_as_dialog(), monkeypatch, nested=True)
    rendered = planner_module._render(
        {"status": outcome.status, "summary": outcome.summary, "data": dict(outcome.data)}
    )

    assert len(rendered) <= MAX_OBSERVATION_CHARS
    lines = json.loads(rendered)["data"]["lines"]
    field = next(index for index, line in enumerate(lines) if "File name" in line)
    for index, line in enumerate(lines):
        if "System.ItemNameDisplay" in line or line == uia._LISTING_MARKER:
            assert index > field, lines


def test_a_write_to_a_listing_cell_is_refused_and_names_the_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before: ``status="ok"``, ``wrote 8 character(s) … via type_keys``, nothing kept. Now: error.

    The target is the automation id the live run used. On the real dialog it resolves to the
    listing's sortable header (``SplitButton "Name"``); in this fixture the same id resolves the
    same way, which is what makes "the write reports success and keeps nothing" reproducible
    offline.
    """
    dialog = _save_as_dialog()
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(dialog, nested=True))

    outcome = uia._set_text_job("Save As", "System.ItemNameDisplay", "direct_set.txt")

    assert outcome.status == "error"
    assert outcome.data["written"] is False
    assert outcome.data["listingCell"] is True
    resolved = outcome.data["resolved"]
    assert isinstance(resolved, dict), resolved
    assert resolved["automationId"] == "System.ItemNameDisplay"
    assert 'Edit "File name:" [1001]' in outcome.detail, outcome.detail
    assert "listing cell" in outcome.detail
    assert outcome.summary == '"System.ItemNameDisplay" is a listing cell, not a form field'
    # Nothing was focused and nothing was typed, anywhere in the dialog.
    assert all(node.typed == 0 and node.value == "" for node in dialog.descendants()), (
        "a write landed"
    )
    assert all(node.focused == 0 for node in dialog.descendants()), "a refusal must not focus"


def test_a_listing_cell_with_an_ordinary_id_is_refused_through_its_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shell id is one signal, not the rule: a cell is recognised by its ``List`` too."""
    dialog = _save_as_dialog()
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(dialog, nested=True))

    outcome = uia._set_text_job("Save As", "StatusColumn", "en curso")

    assert outcome.status == "error"
    assert "listing cell" in outcome.detail
    assert 'Edit "File name:" [1001]' in outcome.detail


def test_reading_a_listing_cell_is_still_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only *writing* is refused: a row's value is a legitimate read, verified like any other."""
    dialog = _save_as_dialog()
    cell = next(
        node
        for node in dialog.descendants()
        if node.element_info.automation_id == "StatusColumn"
    )
    cell.value = "en curso"
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(dialog, nested=True))

    outcome = uia._get_text_job("Save As", "StatusColumn")

    assert outcome.status == "ok"
    assert outcome.data["text"] == "en curso"


def test_a_window_row_is_still_a_write_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard is a *dialog* rule: nothing changes for a window's list a task may act on."""
    row = _node("ListItem", "hola.txt", "System.ItemNameDisplay")
    root = _window([row])
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(root, nested=False))

    outcome = uia._set_text_job("Fake Window", "System.ItemNameDisplay", "hola.txt")

    assert outcome.status == "ok"
    assert row.value == "hola.txt"


# ------------------------------------------- SP-8 1.1: the owning dialog decides, not the title
#
# The measured defect (GR-032, 2026-10-29 14:20): the task called
# `uia.set_text(..., "Name", <35 chars>)` against Notepad — the *owner* of the Save As dialog — and
# the name resolved a file-list cell inside that dialog. `_is_dialog(hit)` was False because the
# title named a window, so the GR-021 refusal never ran, the cell answered `ok` and kept nothing,
# and the task ended with no terminal event. The guard is now a property of the element
# (`_owning_dialog`), so the title a step happens to use cannot switch it off.


def test_a_write_addressed_to_the_owner_window_refuses_its_dialogs_listing_cell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before: ``status="ok"``, 32 characters into ``Edit "Name" [System.ItemNameDisplay]``, the
    dialog's field untouched. After: an ``error`` with ``listingCell``, naming ``File name:``.

    The call shape is GR-032's exactly: the owner window's title, a name only a listing cell
    carries, a 35-character file name. Nothing is focused and nothing is typed, anywhere in the
    tree.
    """
    dialog = _save_as_dialog()
    notepad = _node("Window", "Untitled - Notepad", "Notepad", children=[dialog])
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(notepad))
    field = next(
        node for node in dialog.descendants() if node.element_info.automation_id == "1001"
    )

    outcome = asyncio.run(uia.uia_set_text("Untitled - Notepad", "Name", "x" * 35))

    assert outcome.status == "error", outcome.summary
    assert outcome.data["listingCell"] is True
    assert outcome.data["written"] is False
    resolved = outcome.data["resolved"]
    assert isinstance(resolved, dict), resolved
    assert resolved["controlType"] == "Edit"
    assert resolved["name"] == "Name"
    assert resolved["automationId"] == "System.ItemNameDisplay"
    # The refusal names the dialog's real field, and the dialog it belongs to — not the window the
    # step happened to address, which would send the model looking in the wrong place.
    assert 'Edit "File name:" [1001]' in outcome.detail, outcome.detail
    assert outcome.data["window"] == "Save As", outcome.data["window"]
    assert field.value == ""
    assert all(node.typed == 0 and node.value == "" for node in notepad.descendants()), (
        "a write landed"
    )
    assert all(node.focused == 0 for node in notepad.descendants()), "a refusal must not focus"


def test_the_owner_windows_real_field_is_still_writable(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard is about *cells*: the same owner-window title reaches the dialog's real field."""
    dialog = _save_as_dialog()
    notepad = _node("Window", "Untitled - Notepad", "Notepad", children=[dialog])
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(notepad))

    outcome = asyncio.run(uia.uia_set_text("Untitled - Notepad", "File name:", "informe.txt"))

    assert outcome.status == "ok", outcome.detail
    resolved = outcome.data["resolved"]
    assert isinstance(resolved, dict), resolved
    assert resolved["automationId"] == "1001"


def test_an_exact_name_tie_prefers_a_real_field_over_a_listing_cell() -> None:
    """A cell cannot outrank a non-listing control of the same kind (``_preference``, SP-8 1.1).

    A dialog that carries a real ``Edit "Name"`` *and* a file list whose rows are also
    ``Edit "Name"`` must resolve to the field: the cell would accept the write and keep nothing.
    """
    field = _node("Edit", "Name", "2002")
    cell = _node("Edit", "Name", "System.ItemNameDisplay")
    dialog = _node(
        "Window",
        "Rename",
        "",
        children=[_node("List", "Items", "ListView", children=[cell]), field],
    )

    assert uia._find_control(dialog, "Name") is field


def test_the_owning_dialog_is_the_nested_dialog_and_never_the_window_itself() -> None:
    """``_owning_dialog`` climbs to the owned dialog; a top-level window is not one."""
    dialog = _save_as_dialog()
    editor = _node("Edit", "Text Editor", "15")
    _node("Window", "Untitled - Notepad", "Notepad", children=[editor, dialog])
    cell = next(
        node
        for node in dialog.descendants()
        if node.element_info.automation_id == "System.ItemNameDisplay"
    )

    assert uia._owning_dialog(cell) is dialog
    assert uia._owning_dialog(editor) is None, "a control in a window is not in a dialog"
    assert uia._owning_dialog(dialog) is None, "a top-level window is the window, not a dialog"


def test_the_owning_dialog_walk_is_bounded_like_the_listing_walk() -> None:
    """A cell too far below the dialog is not attributed to it: the walk shares the listing bound.

    The bound is the same constant ``_is_listing_cell`` uses, so the two cannot disagree about what
    a dialog is — and a pathological tree cannot spend a chain of COM round trips on one write.
    """
    cell = _node("Edit", "Name", "System.ItemNameDisplay")
    deep: _FakeNode = cell
    for _level in range(uia._LISTING_ANCESTRY_DEPTH + 1):
        deep = _node("Pane", children=[deep])
    _node("Window", "Save As", "", children=[deep])

    assert uia._owning_dialog(cell) is None


def test_a_zero_area_control_is_refused_before_the_pointer_moves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """5.1(b) — before: clicking `TreeItem "Desktop" [] (0,0,0,0)` put the cursor at (0,0) and armed
    the failsafe; after: an ``error`` naming the control and the rect, with no focus and no click.

    The refusal is the fix for the *armed failsafe*: nothing focuses, nothing clicks, and the
    pointer never learns about the empty rectangle.
    """
    empty = _node(
        "TreeItem", "Desktop", rect=_FakeRect(left=0, top=0, right=0, bottom=0)
    )
    root = _window([empty, _node("Button", "OK")])
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(root, nested=False))

    outcome = uia._click_job("Fake Window", "Desktop")

    assert outcome.status == "error"
    assert outcome.data["clicked"] is False
    assert outcome.data["emptyRect"] is True
    assert outcome.data["rect"] == {"left": 0, "top": 0, "right": 0, "bottom": 0}
    assert '"Desktop"' in outcome.detail
    assert "0x0" in outcome.detail
    assert (empty.clicks, empty.focused, root.focused) == (0, 0, 0)


def test_a_control_with_area_still_clicks(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard must not refuse a real control: a 10x10 button is clicked once, after focusing."""
    button = _node("Button", "OK")
    root = _window([button])
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(root, nested=False))

    outcome = uia._click_job("Fake Window", "OK")

    assert outcome.status == "ok"
    assert outcome.data["clicked"] is True
    assert (button.clicks, root.focused) == (1, 1)


# ------------------------------------------------------- GR-020 rider 1: exact-name tie-breaks
#
# The measured failure (node 5.1(a)): the Save As dialog carries ``Text "File name:"``
# (``SaveDialogLabel``) *and* ``Edit "File name:" [1001]``, and the label comes first in tree order.
# ``_find_control`` returned the first exact match, so ``uia.set_text`` typed into a label and
# reported success, and the model's ``uia.get_text`` verify read the label back as the value.


def test_an_exact_name_tie_prefers_the_control_that_holds_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before: `_find_control(dialog, "File name:")` → the ``Text`` label; after: the ``Edit``.

    The fixture is :func:`_save_as_dialog`, which is the measured shape: the label is a direct child
    of the dialog (so it is first in breadth-first order) and the field is the real
    ``Edit "File name:" [1001]``, eight panes down.
    """
    dialog = _save_as_dialog()

    resolved = uia._find_control(dialog, "File name:")

    assert resolved.element_info.control_type == "Edit", resolved.element_info
    assert resolved.element_info.automation_id == "1001"


def test_a_label_is_still_resolved_when_it_is_the_only_match() -> None:
    """The preference is a tie-break, not a ban: a lone ``Text`` stays readable (and clickable)."""
    label = _node("Text", "Status:", "StatusLabel")
    root = _window([label])

    assert uia._find_control(root, "Status:") is label


def test_a_write_and_its_verify_read_the_same_element(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: the write hit the label (``type_keys``) and the verify read the label back — a write
    and a check that agreed on the wrong element. After: one resolution, one element, one value.

    Both halves are asserted, because "the right element was chosen" and "the value landed there"
    are different facts: ``data["resolved"]`` is identical for the two calls, the ``Edit`` holds the
    text, and the label was never touched.
    """
    dialog = _save_as_dialog()
    label = next(
        node
        for node in dialog.descendants()
        if node.element_info.automation_id == "SaveDialogLabel"
    )
    field = next(
        node for node in dialog.descendants() if node.element_info.automation_id == "1001"
    )
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(dialog, nested=True))

    wrote = asyncio.run(uia.uia_set_text("Save As", "File name:", "direct_set.txt"))
    read = asyncio.run(uia.uia_get_text("Save As", "File name:"))

    assert wrote.status == "ok", wrote.detail
    assert wrote.data["path"] == "set_edit_text"
    assert wrote.data["resolved"] == {
        "controlType": "Edit",
        "name": "File name:",
        "automationId": "1001",
    }
    assert read.status == "ok", read.detail
    assert read.data["resolved"] == wrote.data["resolved"], "the verify read the written element"
    assert read.data["text"] == "direct_set.txt"
    assert field.value == "direct_set.txt"
    assert (label.value, label.typed, label.focused) == ("", 0, 0), "the label was never touched"


# ------------------------------------------------------------ GR-020 rider 2: the window spread
#
# The measured failure (node 5.1(b)): Explorer's 198-line tree reduced to 458 characters of
# ``Window "File Explorer"``, three nested ``Pane "Ribbon"`` rows, ``ToolBar "Quick Access
# Toolbar"`` and ``… (+192 more)`` — the address bar, the file list and "New folder" all past the
# reduction. A window's lines are now spread across control classes, so the head is a sample of what
# the window can do rather than one corner of its chrome.


def _explorer_window() -> _FakeNode:
    """An Explorer-shaped window: ribbon chrome first, then the parts a scenario needs.

    The order copies the measured tree: the ribbon panes are the first thing in document order (that
    is the defect), and the address band, the navigation tree, the items view and the command bar
    come after them.

    The navigation tree also carries the **degenerate** item the live run measured: a
    ``TreeItem "Desktop"`` that reports ``(0,0,0,0)``. It is in this fixture on purpose — it was the
    first thing every Explorer task clicked and it cost a charged action each time (node 5.1(b)) —
    so the renderer's zero-area filter is asserted against the shape that produced the failure.
    """

    def _rows(count: int) -> list[_FakeNode]:
        return [
            _node("ListItem", f"sp6_51_folder_{index}", str(100 + index))
            for index in range(count)
        ]

    ribbon: _FakeNode = _node(
        "ToolBar",
        "Quick Access Toolbar",
        "1001",
        children=[_node("Button", "New", "AppCommand"), _node("Button", "Undo", "AppCommand2")],
    )
    for level in range(3):
        ribbon = _node("Pane", "Ribbon", f"RibbonDock{level}", children=[ribbon])
    return _node(
        "Window",
        "File Explorer",
        "",
        rect=_FakeRect(left=-8, top=-8, right=1928, bottom=1058),
        children=[
            _node("Pane", "UIRibbonDockTop", "UIRibbonDockTop", children=[ribbon]),
            _node(
                "ToolBar",
                "Address band root",
                "AddressBandRoot",
                children=[
                    _node("Edit", "Address: Este equipo", "AddressEdit"),
                    _node("Button", "Refresh", "RefreshButton"),
                ],
            ),
            _node(
                "Pane",
                "Navigation",
                "NavigationPane",
                children=[
                    _node(
                        "Tree",
                        "Navigation",
                        "Treeview",
                        children=[
                            _node(
                                "TreeItem",
                                "Desktop",
                                "",
                                # The measured degenerate rectangle: (0,0) with no area at all.
                                rect=_FakeRect(left=0, top=0, right=0, bottom=0),
                            ),
                            _node("TreeItem", "Este equipo", "0"),
                            _node("TreeItem", "Escritorio", "1"),
                        ],
                    )
                ],
            ),
            _node(
                "Pane",
                "Items View host",
                "ItemsViewHost",
                children=[
                    _node("List", "Items View", "listview", children=_rows(40)),
                ],
            ),
            _node(
                "ToolBar",
                "Command bar",
                "CommandBar",
                children=[
                    _node("Button", "New folder", "NewFolderButton"),
                    _node("MenuItem", "New", "NewMenuItem"),
                    _node("Button", "Rename", "RenameButton"),
                ],
            ),
        ],
    )


def test_a_window_tree_is_spread_across_control_classes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three ribbon panes can no longer crowd out the field, the rows and the buttons."""
    outcome = _render(_explorer_window(), monkeypatch)

    lines = _lines(outcome)
    assert lines[0].startswith('Window "File Explorer"')
    head = lines[1:7]
    assert sum(1 for line in head if "Pane \"Ribbon\"" in line) <= 1, head
    assert any('Edit "Address' in line for line in head), head
    assert any("ListItem" in line for line in head), head
    assert any('Button "' in line for line in head), head
    # The spread is deterministic and repeats only once every class present has had a turn.
    assert lines == _lines(_render(_explorer_window(), monkeypatch))


def test_every_spread_class_is_one_of_the_rendered_ones() -> None:
    """The mapping and the order cannot drift apart: an unmapped class would be silently dropped."""
    assert set(uia._SPREAD_CLASS.values()) <= set(uia._SPREAD_ORDER)
    assert uia._spread_class("SomethingNew") == "structure"


def test_the_explorer_payload_carries_its_address_bar_and_its_file_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end of the chain, inside the model's 500-character budget.

    Before (measured, 2026-10-28): 458 characters of ribbon panes, a toolbar and ``… (+192 more)``.
    After: the address bar, a folder row and a command-bar button survive the reduction, with the
    ``… (+N more)`` tail still telling the model the tree continues.
    """
    outcome = _render(_explorer_window(), monkeypatch)
    payload: dict[str, object] = {
        "status": outcome.status,
        "summary": outcome.summary,
        "data": dict(outcome.data),
    }

    rendered = planner_module._render(payload)

    assert len(rendered) <= MAX_OBSERVATION_CHARS
    lines = json.loads(rendered)["data"]["lines"]
    assert any("Address: Este equipo" in line for line in lines), rendered
    assert any("sp6_51_folder_" in line for line in lines), rendered
    assert any('Button "' in line for line in lines), rendered
    assert sum(1 for line in lines if "Pane \"Ribbon\"" in line) <= 1, rendered
    assert lines[-1].startswith("… (+"), rendered


# --------------------------------------------- GR-023: a zero-area item is not an offer
# The measured failure (node 5.1(b)): Explorer's navigation tree carries a degenerate
# `TreeItem "Desktop"` that reports `(0,0,0,0)`. `uia.click` refused it correctly (3.2's guard from
# the previous pass), but the model only learned that by trying, and the attempt cost a charged
# action in every Explorer run. The renderer now leaves such an element out of the model-facing
# lines, while the machine-readable record keeps it — and the click guard stays exactly as strict.


def test_a_zero_area_tree_item_is_hidden_from_the_lines_but_kept_in_the_data(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GR-023 (c): the degenerate item is not rendered, is still in ``data``, and the count is said.

    Three assertions, one per clause of the fix: no line offers it (`lines` is what the model reads
    as the tree), `data["hiddenZeroArea"]` still carries it in the same compact format (the
    machine-readable tree stays complete), and the summary — model-facing, always present — says how
    many were hidden. The real controls around it are untouched.
    """
    outcome = _render(_explorer_window(), monkeypatch)

    lines = _lines(outcome)
    assert not any('"Desktop"' in line for line in lines), lines
    hidden = outcome.data["hiddenZeroArea"]
    assert isinstance(hidden, list), hidden
    assert len(hidden) == 1, hidden
    assert str(hidden[0]).strip() == 'TreeItem "Desktop" [] (0,0,0,0)', hidden
    assert outcome.data["hiddenZeroAreaCount"] == 1
    assert "zero-area item hidden" in outcome.summary, outcome.summary
    # The evidence item is the *only* thing removed: the navigation rows beside it still render.
    assert any('TreeItem "Escritorio"' in line for line in lines), lines

    # And the end of the chain: the model's 500-character payload still fits and still says nothing
    # about a clickable "Desktop" row inside `lines`.
    rendered = planner_module._render(
        {"status": outcome.status, "summary": outcome.summary, "data": dict(outcome.data)}
    )
    assert len(rendered) <= MAX_OBSERVATION_CHARS
    body = json.loads(rendered)["data"]
    assert not any('"Desktop"' in line for line in body["lines"]), rendered
    assert "zero-area item" in json.loads(rendered)["summary"], rendered


def test_a_zero_area_item_hidden_from_the_tree_is_still_refused_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The filter is a rendering rule, never a relaxation: 3.2's click guard still says no.

    A model can still name the element itself (a guess, or a stale tree), and the answer must stay
    the one that protects the pointer: an ``error`` naming the control and its rectangle, no focus
    and no click.
    """
    root = _explorer_window()
    monkeypatch.setattr(uia, "_find_window", lambda title: uia._Hit(root, nested=False))

    outcome = uia._click_job("File Explorer", "Desktop")

    assert outcome.status == "error"
    assert outcome.data["clicked"] is False
    assert outcome.data["emptyRect"] is True
    assert outcome.data["rect"] == {"left": 0, "top": 0, "right": 0, "bottom": 0}
    assert all(node.clicks == 0 and node.focused == 0 for node in root.descendants())


@pytest.mark.parametrize(
    ("text", "typed"),
    [
        ("hola", "hola"),
        ("a+b", "a{+}b"),
        ("50%", "50{%}"),
        ("^x", "{^}x"),
        ("(x)", "{(}x{)}"),
        ("[y]", "{[}y{]}"),
        ("{}", "{{}{}}"),
        ("line 1\nline 2", "line 1\nline 2"),  # newlines are Enter already, not metacharacters
    ],
)
def test_typed_text_escapes_the_key_parser(text: str, typed: str) -> None:
    """The ``type_keys`` fallback must not swallow the characters its parser treats as modifiers."""
    assert uia.escape_keys(text) == typed


# ---------------------------- GR-035 / node 8.1: the inventory and the locators
# The measured failure: the packaged run reached 2 of 3 apps twice and died on
# `failed 6 times without acting ... (the last was uia.read_tree)`. The model *had* asked for the
# window list (5 read-only calls) and still could not see `File Explorer`: 500 characters plus a
# list reducer that kept 12, 9, 7 … 1 four-key objects cut it out, so it guessed localized titles.
# These tests build the 12-window desktop of attempt 2 and pin the whole chain: the inventory, the
# miss's candidates, and the identity locators that make a title optional.


def _twelve_windows() -> list[_FakeNode]:
    """GR-035's desktop: one real ``File Explorer`` among eleven Notepad-shaped windows, Z-order.

    The Explorer window is first because that is the Z-order the desktop walk reports (the
    foreground window first), and it carries three children so a tree read of it is usable.
    """
    explorer = _node(
        "Window",
        "File Explorer",
        pid=9256,
        class_name="CabinetWClass",
        children=[
            _node("TreeItem", "Home", "HomeTreeItem", pid=9256, class_name="SysTreeView32"),
            _node("ListItem", "Documents", "DocumentsItem", pid=9256, class_name="UIItemsView"),
            _node("Edit", "Search", "SearchBox", pid=9256, class_name="Edit"),
        ],
    )
    notepads = [
        _node(
            "Window",
            f"Document {index} - Notepad",
            pid=1000 + index,
            class_name="Notepad",
            children=[_node("Edit", "Text Editor", "15", pid=1000 + index, class_name="Edit")],
        )
        for index in range(1, 12)
    ]
    return [explorer, *notepads]


def test_a_twelve_window_desktop_reaches_the_model_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """8.1 (a) — before: the 500-character budget and the list reducer kept 9 of 12 objects with
    clipped titles, so ``File Explorer`` never arrived; after: the rendered observation carries all
    twelve lines, each with its pid and class, inside the tool's own budget.
    """
    windows = _twelve_windows()
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))

    outcome = asyncio.run(planner_module.list_windows())

    assert outcome.status == "ok"
    assert outcome.data["windowCount"] == 12
    raw_lines = outcome.data["lines"]
    assert isinstance(raw_lines, list), raw_lines
    lines = [str(line) for line in raw_lines]
    assert lines[0] == "File Explorer (CabinetWClass, pid 9256)", lines[0]
    assert len(lines) == 12, lines
    for index in range(1, 12):
        assert lines[index] == f"Document {index} - Notepad (Notepad, pid {1000 + index})", lines

    payload = {"status": outcome.status, "summary": outcome.summary, "data": dict(outcome.data)}
    rendered = planner_module._render(payload, limit=planner_module.WINDOW_LIST_CHARS)
    assert len(rendered) <= planner_module.WINDOW_LIST_CHARS, len(rendered)
    for line in lines:
        assert line in rendered, rendered
    assert json.loads(rendered)["data"]["windowCount"] == 12

    # The budget is what buys it: the same payload at the default 500 still loses windows — the
    # "before" half of this test, kept so a future edit cannot quietly drop the per-tool budget.
    default = json.loads(planner_module._render(payload, limit=MAX_OBSERVATION_CHARS))
    kept = default["data"]["lines"]
    assert isinstance(kept, list)
    assert len([line for line in kept if not str(line).startswith("…")]) < 12, kept


def test_the_window_list_keeps_its_machine_record_and_adds_the_model_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The primitive's payload stays complete: ``app.launch`` reads ``data["windows"]`` itself."""
    windows = _twelve_windows()
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))

    listed = asyncio.run(uia.uia_windows())

    records = listed.data["windows"]
    assert isinstance(records, list), records
    assert len(records) == 12
    first = records[0]
    assert isinstance(first, dict), first
    assert set(first) == {"title", "pid", "class_name", "rect"}
    assert first["title"] == "File Explorer"
    assert first["pid"] == 9256
    lines = listed.data["lines"]
    assert isinstance(lines, list), lines
    assert lines[0] == "File Explorer (CabinetWClass, pid 9256)"


def test_a_larger_desktop_names_how_many_lines_the_cap_hid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cap is never silent: the last line says how many windows are not shown."""
    windows = [
        _node("Window", f"Window {index} - Notepad", pid=2000 + index, class_name="Notepad")
        for index in range(60)
    ]
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))

    listed = asyncio.run(uia.uia_windows())

    lines = listed.data["lines"]
    assert isinstance(lines, list)
    assert len(lines) == uia.MAX_WINDOW_LINES + 1
    assert lines[-1] == f"… (+{60 - uia.MAX_WINDOW_LINES} more)", lines[-1]
    assert listed.data["windowCount"] == 60

def test_a_locator_miss_names_the_candidates_foreground_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """8.1 (b) — before: a miss answered only ``searched 12 top-level window(s)``; after: the
    windows it enumerated travel in ``data.candidates`` and the detail quotes them.
    """
    windows = _twelve_windows()
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))

    outcome = asyncio.run(uia.uia_tree("Explorador de archivos"))

    assert outcome.status == "error"
    assert outcome.target_missing is True
    assert outcome.tree_unusable is False
    assert outcome.data["targetMissing"] is True
    candidates = outcome.data["candidates"]
    assert isinstance(candidates, list), candidates
    assert len(candidates) == uia.MAX_WINDOW_CANDIDATES
    rows = [candidate for candidate in candidates if isinstance(candidate, dict)]
    assert len(rows) == uia.MAX_WINDOW_CANDIDATES
    assert all(set(row) == {"title", "pid", "class"} for row in rows)
    assert rows[0] == {"title": "File Explorer", "pid": 9256, "class": "CabinetWClass"}
    # Foreground first: the whole list is the desktop's Z-order, not an arbitrary sample.
    assert [row["title"] for row in rows][:3] == [
        "File Explorer",
        "Document 1 - Notepad",
        "Document 2 - Notepad",
    ]
    assert "File Explorer" in outcome.detail
    assert "uia.list_windows" in outcome.detail
    assert "12 top-level window(s)" in outcome.detail
    assert outcome.summary == "no window or dialog matches 'Explorador de archivos'"


@pytest.mark.parametrize(
    ("locator", "title"),
    [
        ("File Explorer", "File Explorer"),  # bare text: today's title matching
        ("title:File Explorer", "File Explorer"),
        ("title:file explorer", "File Explorer"),
        ("pid:9256", "File Explorer"),
        ("class:CabinetWClass", "File Explorer"),
        ("class:cabinetwclass", "File Explorer"),
        ("pid:1003", "Document 3 - Notepad"),
    ],
)
def test_the_resolver_accepts_title_pid_and_class_locators(
    locator: str, title: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8.1 (c): identity, not a display title — each prefix proven on the same fake desktop."""
    windows = _twelve_windows()
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))

    hit = uia._find_window(locator)

    assert hit.wrapper.window_text() == title, locator
    assert hit.nested is False


def test_the_exe_locator_matches_the_process_that_owns_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``exe:`` names the executable; the frontmost window of that process is the answer."""
    windows = _twelve_windows()
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))
    executable = {9256: "explorer.exe", **{1000 + index: "notepad.exe" for index in range(1, 12)}}
    monkeypatch.setattr(uia, "_exe_names", lambda: executable)

    assert uia._find_window("exe:explorer.exe").wrapper.window_text() == "File Explorer"
    # Without the extension too, and mixed case: a model should not have to know the spelling.
    assert uia._find_window("exe:EXPLORER").wrapper.window_text() == "File Explorer"
    assert uia._find_window("exe:notepad.exe").wrapper.window_text() == "Document 1 - Notepad"


def test_two_windows_on_one_pid_resolve_to_the_frontmost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Z-order decides a tie, so the window a person is looking at is the one addressed."""
    front = _node("Window", "Front - Notepad", pid=4242, class_name="Notepad")
    back = _node("Window", "Back - Notepad", pid=4242, class_name="Notepad")
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(front, back))

    assert uia._find_window("pid:4242").wrapper is front
    assert uia._find_window("class:Notepad").wrapper is front


def test_a_bare_title_still_ranks_exact_before_substring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The documented order is preserved: a partial title that comes first does not win."""
    partial = _node("Window", "Notepad - notas.txt", pid=1, class_name="Notepad")
    exact = _node("Window", "Notepad", pid=2, class_name="Notepad")
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(partial, exact))

    assert uia._find_window("Notepad").wrapper is exact
    assert uia._find_window("title:Notepad").wrapper is exact


def test_the_actions_inherit_the_identity_locators(monkeypatch: pytest.MonkeyPatch) -> None:
    """8.1 (c): the four actions inherit it — they all resolve through ``_find_window``."""
    windows = _twelve_windows()
    monkeypatch.setattr(uia, "_desktop", lambda: _desktop_with(*windows))

    read = asyncio.run(uia.uia_tree("pid:9256"))
    assert read.status == "ok", read.detail
    assert read.data["window"] == "File Explorer"

    clicked = asyncio.run(uia.uia_click("class:CabinetWClass", "Documents"))
    assert clicked.status == "ok", clicked.detail

    wrote = asyncio.run(uia.uia_set_text("title:File Explorer", "Search", "hola"))
    assert wrote.status == "ok", wrote.detail

    read_back = asyncio.run(uia.uia_get_text("pid:9256", "Search"))
    assert read_back.status == "ok", read_back.detail
    assert read_back.data["window"] == "File Explorer"

