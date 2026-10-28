"""Node 3.3's offline contract: validation, the unicode path, the e-stop, and no eager import.

Nothing here moves a real mouse or presses a real key: every test that reaches pyautogui does so
through a recording fake, so the suite can prove which library call ran without taking over the
desktop. The laziness assertion uses a subprocess because an in-process ``sys.modules`` check would
be a lie once another test imports the library for real (the ``test_uia.py`` idiom).
"""

from __future__ import annotations

import ast
import inspect
import subprocess
import sys
import types
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Final

import pytest

from allice_core.config import Settings
from allice_core.control import input as control_input
from allice_core.control.gate import policy_for
from allice_core.control.registry import Observation, ToolSpec

#: Module root (``core/``) so the probe subprocess imports ``allice_core`` the way pytest does.
CORE_ROOT: Final = Path(__file__).resolve().parents[2]

#: The probe run in a fresh interpreter: importing the module must pull in no input library.
_IMPORT_PROBE: Final = (
    "import sys, allice_core.control.input;"
    "print(sorted({n.split('.')[0] for n in sys.modules}"
    " & {'pyautogui', 'pyperclip', 'mss', 'pywinauto'}))"
)

#: The async tool boundary, addressed by name so a validation table can stay data-driven.
_OPERATIONS: Final[dict[str, Callable[..., Awaitable[Observation]]]] = {
    "click_at": control_input.click_at,
    "move_to": control_input.move_to,
    "scroll": control_input.scroll,
    "hotkey": control_input.hotkey,
    "type_text": control_input.type_text,
}


class _FakeGui:
    """A recording stand-in for pyautogui: every call is kept, nothing touches the desktop."""

    def __init__(self) -> None:
        self.FAILSAFE = True
        self.PAUSE = 0.0
        self.calls: list[tuple[str, tuple[object, ...], dict[str, object]]] = []

    def click(self, **kwargs: object) -> None:
        self.calls.append(("click", (), kwargs))

    def moveTo(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("moveTo", args, kwargs))

    def scroll(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("scroll", args, kwargs))

    def hotkey(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("hotkey", args, kwargs))

    def write(self, *args: object, **kwargs: object) -> None:
        self.calls.append(("write", args, kwargs))

    def named(self, name: str) -> list[tuple[str, tuple[object, ...], dict[str, object]]]:
        """The calls that reached one pyautogui function."""
        return [call for call in self.calls if call[0] == name]


class _FakeClipboard:
    """A recording stand-in for pyperclip."""

    def __init__(self) -> None:
        self.copied: list[str] = []

    def copy(self, text: str) -> None:
        self.copied.append(text)


@pytest.fixture
def fake_input(monkeypatch: pytest.MonkeyPatch) -> tuple[_FakeGui, _FakeClipboard]:
    """Replace both lazy loaders with recording fakes for the duration of one test."""
    gui = _FakeGui()
    clipboard = _FakeClipboard()
    monkeypatch.setattr(control_input, "_pyautogui", lambda: gui)
    monkeypatch.setattr(control_input, "_pyperclip", lambda: clipboard)
    return gui, clipboard


async def _call(name: str, *args: object, **kwargs: object) -> Observation:
    """Invoke one primitive through its name, as the validation table does."""
    return await _OPERATIONS[name](*args, **kwargs)


def test_the_five_primitives_are_async_and_exported() -> None:
    """Node 3.3 a/d: five coroutines at the tool boundary and the documented constants."""
    for name in ("click_at", "move_to", "scroll", "hotkey", "type_text"):
        assert inspect.iscoroutinefunction(getattr(control_input, name)), name
    assert control_input.FAILSAFE_ABORT_DETAIL == (
        "mouse failsafe triggered (cursor in a screen corner)"
    )
    # The reported detail is the prefix plus the hint, assembled from the two constants: composing
    # it here is what proves there is no second, hand-typed copy of the sentence to drift (GR-018).
    composed = f"{control_input.FAILSAFE_ABORT_DETAIL} — {control_input.FAILSAFE_ABORT_HINT}"
    assert composed == control_input.FAILSAFE_ABORT_MESSAGE
    assert control_input.PYAUTOGUI_PAUSE == 0.02
    assert {"left", "middle", "right"} == control_input.BUTTONS


def test_importing_the_module_imports_no_input_library() -> None:
    """Node 3.3 d: importing ``control.input`` must not load pyautogui, pyperclip, mss or COM."""
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        cwd=CORE_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]", f"an import pulled in input automation: {result.stdout}"


def test_the_library_is_imported_inside_a_function_only() -> None:
    """The laziness above is a property of the source, not a lucky import order."""
    source = Path(control_input.__file__).read_text(encoding="utf-8")
    forbidden = ("pyautogui", "pyperclip")
    top_level: list[str] = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            top_level.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            top_level.append(node.module or "")

    assert not [name for name in top_level if name.startswith(forbidden)]
    assert "import pyautogui" in source
    assert "def _pyautogui()" in source
    assert "import pyperclip" in source
    assert "def _pyperclip()" in source


def test_the_failsafe_is_forced_on_when_the_library_loads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Node 3.3 c: FAILSAFE is True at load even if it was off, and PAUSE is bounded."""
    module = types.ModuleType("pyautogui")
    module.__dict__["FAILSAFE"] = False
    module.__dict__["PAUSE"] = 0.1
    monkeypatch.setitem(sys.modules, "pyautogui", module)

    loaded = control_input._pyautogui()

    assert loaded.FAILSAFE is True
    assert loaded.PAUSE == control_input.PYAUTOGUI_PAUSE


async def test_negative_coordinates_are_accepted_for_a_left_hand_display(
    fake_input: tuple[_FakeGui, _FakeClipboard],
) -> None:
    """Multi-monitor coordinates can be negative; only non-integers are rejected."""
    gui, _ = fake_input

    outcome = await control_input.click_at(-1920, 40, button="right", clicks=2)

    assert outcome.status == "ok", outcome.detail
    assert outcome.data["x"] == -1920
    assert outcome.data["y"] == 40
    assert gui.named("click") == [
        ("click", (), {"x": -1920, "y": 40, "button": "right", "clicks": 2})
    ]


@pytest.mark.parametrize(
    ("operation", "args", "kwargs"),
    [
        ("click_at", ("1", 0), {}),
        ("click_at", (1.5, 0), {}),
        ("click_at", (True, 0), {}),
        ("click_at", (0, None), {}),
        ("click_at", (0, 0), {"button": "primary"}),
        ("click_at", (0, 0), {"clicks": 0}),
        ("click_at", (0, 0), {"clicks": True}),
        ("move_to", ("x", 0), {}),
        ("move_to", (0, 0), {"duration": -1}),
        ("move_to", (0, 0), {"duration": "fast"}),
        ("scroll", (1.5,), {}),
        ("scroll", (True,), {}),
        ("hotkey", (), {}),
        ("hotkey", ("",), {}),
        ("type_text", (5,), {}),
        ("type_text", (None,), {}),
    ],
)
async def test_invalid_arguments_are_rejected_before_the_library_is_called(
    fake_input: tuple[_FakeGui, _FakeClipboard],
    operation: str,
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> None:
    """Node 3.3 a: a bad argument is an ``error`` observation and never reaches pyautogui."""
    gui, clipboard = fake_input

    outcome = await _call(operation, *args, **kwargs)

    assert outcome.status == "error", outcome
    assert outcome.detail
    assert gui.calls == []
    assert clipboard.copied == []


async def test_ascii_text_is_typed_with_keystrokes(
    fake_input: tuple[_FakeGui, _FakeClipboard],
) -> None:
    """Node 3.3 b: ``"hola"`` goes through ``pyautogui.write`` and not the clipboard."""
    gui, clipboard = fake_input

    outcome = await control_input.type_text("hola")

    assert outcome.status == "ok", outcome.detail
    assert outcome.data["path"] == "write"
    assert outcome.data["chars"] == 4
    assert gui.named("write") == [("write", ("hola",), {})]
    assert clipboard.copied == []


async def test_non_ascii_text_is_pasted_from_the_clipboard(
    fake_input: tuple[_FakeGui, _FakeClipboard],
) -> None:
    """Node 3.3 b: ``"ñandú"`` is copied and pasted, because write cannot emit those code points."""
    gui, clipboard = fake_input

    outcome = await control_input.type_text("ñandú")

    assert outcome.status == "ok", outcome.detail
    assert outcome.data["path"] == "clipboard"
    assert clipboard.copied == ["ñandú"]
    assert gui.named("write") == []
    assert gui.named("hotkey") == [("hotkey", ("ctrl", "v"), {})]


async def test_a_failsafe_is_an_aborted_observation_with_the_exported_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Node 3.3 c: a simulated FailSafeException maps to ``aborted``, not ``error``."""
    gui = _FakeGui()

    def trip_failsafe(**kwargs: object) -> None:
        raise FailSafeException("cursor in a corner")

    monkeypatch.setattr(gui, "click", trip_failsafe)
    monkeypatch.setattr(control_input, "_pyautogui", lambda: gui)

    outcome = await control_input.click_at(0, 0)

    assert outcome.status == "aborted"
    assert outcome.detail == control_input.FAILSAFE_ABORT_MESSAGE
    assert outcome.data["failsafe"] is True


async def test_a_failsafe_abort_names_the_corner_and_the_escape_and_keeps_the_estop_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Node 3.3 c reopened by GR-018: the abort says what blocks the click and how to clear it.

    The failed live run left a row that read only "input aborted by the mouse failsafe", so the
    detail now carries the hint; and because a person can be in that state with the pointer in a
    corner for minutes, the assertion also proves the error path leaves the e-stop armed rather
    than passing through it disarmed.
    """
    module = types.ModuleType("pyautogui")

    def trip_failsafe(**kwargs: object) -> None:
        raise FailSafeException("cursor in a corner")

    module.__dict__["FAILSAFE"] = False  # a caller turned the e-stop off before the action
    module.__dict__["PAUSE"] = 0.1
    module.__dict__["click"] = trip_failsafe
    monkeypatch.setitem(sys.modules, "pyautogui", module)

    outcome = await control_input.click_at(0, 0)

    assert outcome.status == "aborted"
    assert outcome.detail == control_input.FAILSAFE_ABORT_MESSAGE
    # The stable prefix is intact, so the Permissions-tab copy that quotes it still matches …
    assert outcome.detail.startswith(control_input.FAILSAFE_ABORT_DETAIL)
    # … and the appended half is the actionable part: name the pointer, ask for a retry.
    assert control_input.FAILSAFE_ABORT_HINT in outcome.detail
    assert {"pointer", "retry"} <= set(control_input.FAILSAFE_ABORT_HINT.split())
    assert outcome.data["failsafe"] is True
    # The lazy load inside the failing job re-asserted both globals: the e-stop survives the abort.
    assert module.__dict__["FAILSAFE"] is True
    assert module.__dict__["PAUSE"] == control_input.PYAUTOGUI_PAUSE


async def test_an_unexpected_library_failure_is_a_redacted_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pyautogui failure is data; a credential in it never reaches the detail."""
    gui = _FakeGui()

    def explode(**kwargs: object) -> None:
        raise RuntimeError("input hook failed (password=hunter2)")

    monkeypatch.setattr(gui, "click", explode)
    monkeypatch.setattr(control_input, "_pyautogui", lambda: gui)

    outcome = await control_input.click_at(0, 0)

    assert outcome.status == "error"
    assert "hunter2" not in outcome.detail
    assert "[redacted]" in outcome.detail


async def test_hotkey_and_scroll_reach_the_documented_library_calls(
    fake_input: tuple[_FakeGui, _FakeClipboard],
) -> None:
    """The remaining primitives map to one call each, with their arguments intact."""
    gui, _ = fake_input

    chord = await control_input.hotkey("ctrl", "s")
    wheel = await control_input.scroll(-3)
    moved = await control_input.move_to(10, 20, duration=0.0)

    assert chord.status == "ok"
    assert wheel.status == "ok"
    assert moved.status == "ok"
    assert gui.named("hotkey") == [("hotkey", ("ctrl", "s"), {})]
    assert gui.named("scroll") == [("scroll", (-3,), {})]
    assert gui.named("moveTo") == [("moveTo", (10, 20), {"duration": 0.0})]


def test_the_input_capability_is_denied_when_computer_control_is_off() -> None:
    """The gate, not the primitive, is the switch: ``input.send`` follows ``computerControl``."""
    spec = ToolSpec(
        name="type_text",
        description="type text",
        capabilities=control_input.CAPABILITIES,
        callable=control_input.type_text,
    )

    off = Settings(permissions={"computerControl": False})
    on = Settings(permissions={"computerControl": True})

    assert policy_for(spec, off) == "deny"
    assert policy_for(spec, on) == "allow"


class FailSafeException(Exception):
    """The name is the contract: ``input._run`` recognises pyautogui's class by its name."""
