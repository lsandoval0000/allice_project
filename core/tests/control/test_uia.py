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
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import pytest

from allice_core.control import uia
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


class _FakeNode:
    """A stand-in for a pywinauto wrapper: an element, its children and its title."""

    def __init__(self, info: _FakeInfo, children: list[_FakeNode] | None = None) -> None:
        self.element_info = info
        self._children = list(children or ())
        self._title = info.name

    def children(self) -> list[_FakeNode]:
        return self._children

    def window_text(self) -> str:
        return self._title


def _node(
    control_type: str,
    name: str = "",
    automation_id: str = "",
    *,
    rect: _FakeRect | None = None,
    children: list[_FakeNode] | None = None,
) -> _FakeNode:
    """Build one fake node with a 10x10 rectangle unless one is given."""
    info = _FakeInfo(
        control_type=control_type,
        name=name,
        automation_id=automation_id,
        rectangle=rect if rect is not None else _FakeRect(),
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
) -> Observation:
    """Run the tree job against a fake window (no worker: only the renderer is under test)."""
    monkeypatch.setattr(uia, "_find_window", lambda title: root)
    return uia._tree_job("Fake", max_lines, max_depth)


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

    assert lines[1:] == [
        '  Pane "Explorer body" [] (0,0,10,10)',
        '    Button "OK" [] (0,0,10,10)',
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
