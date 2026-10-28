"""Node 3.4's contract: real PNG bytes, correct monitor mapping, no file, a measured time.

The capture tests drive the real display (this suite already requires a desktop session for the
``notepad`` marker, and the timing in 3.4 d is only meaningful against real hardware). The PNG is
decoded at the ``struct`` level — signature, IHDR length and the big-endian width/height — so the
proof does not depend on Pillow being installed.
"""

from __future__ import annotations

import ast
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Final

import pytest

from allice_core.config import Settings
from allice_core.control import screen
from allice_core.control.gate import policy_for
from allice_core.control.registry import ToolSpec
from allice_core.paths import data_dir

CORE_ROOT: Final = Path(__file__).resolve().parents[2]

#: A fresh interpreter must import the module without loading mss (the laziness contract).
_IMPORT_PROBE: Final = (
    "import sys, allice_core.control.screen;"
    "print(sorted({n.split('.')[0] for n in sys.modules}"
    " & {'pyautogui', 'pyperclip', 'mss', 'pywinauto'}))"
)

#: The eight magic bytes every PNG starts with.
PNG_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"


def _ihdr_size(png: bytes) -> tuple[int, int]:
    """Read the IHDR width/height with ``struct`` only (no Pillow, no image decoder)."""
    assert png[:8] == PNG_SIGNATURE, png[:8]
    length = struct.unpack(">I", png[8:12])[0]
    chunk = png[12:16]
    assert chunk == b"IHDR", chunk
    assert length == 13, length
    width, height = struct.unpack(">II", png[16:24])
    return int(width), int(height)


def _files(root: Path) -> set[Path]:
    """Every regular file below ``root``, or nothing when the home does not exist yet."""
    if not root.exists():
        return set()
    return {path for path in root.rglob("*") if path.is_file()}


def test_capture_returns_png_bytes_whose_ihdr_matches_the_geometry() -> None:
    """Node 3.4 a: ``{png, width, height, monitor}``, with the PNG header naming the same size."""
    shot = screen.capture(0)

    assert isinstance(shot["png"], bytes)
    assert shot["png"].startswith(PNG_SIGNATURE)
    assert _ihdr_size(shot["png"]) == (shot["width"], shot["height"])
    assert shot["width"] > 0 and shot["height"] > 0
    assert set(shot["monitor"]) == {"left", "top", "width", "height"}
    assert shot["monitor"]["width"] == shot["width"]
    assert shot["monitor"]["height"] == shot["height"]


def test_a_display_index_maps_to_the_same_mss_monitor() -> None:
    """Node 3.4 b: ``monitor=n`` is ``mss.monitors[n]``, union at 0 and displays from 1."""
    from mss import MSS

    with MSS() as session:
        monitors = list(session.monitors)

    assert monitors, "the desktop reported no monitors"
    for index in range(len(monitors)):
        shot = screen.capture(index)
        expected = {key: int(monitors[index][key]) for key in ("left", "top", "width", "height")}
        assert shot["monitor"] == expected, index


def test_a_missing_monitor_is_a_typed_error() -> None:
    """Node 3.4 b: the primitive raises ``ScreenUnavailable``, which the tool turns into data."""
    with pytest.raises(screen.ScreenUnavailable):
        screen.capture(99)


async def test_the_async_tool_reports_available_false_for_a_missing_monitor() -> None:
    """The async boundary turns ``ScreenUnavailable`` into data with an honest detail."""
    outcome = await screen.capture_screen(99)

    assert outcome.status == "unavailable"
    assert outcome.data["available"] is False
    assert outcome.data["monitor"] == 99
    assert "99" in outcome.detail


async def test_the_async_tool_reports_byte_size_and_duration() -> None:
    """Node 3.4 a/d: the payload's size is in the observation, not guessed by the caller."""
    outcome = await screen.capture_screen(0)

    assert outcome.status == "ok", outcome.detail
    assert outcome.data["available"] is True
    png = outcome.data["png"]
    size = outcome.data["byteSize"]
    assert isinstance(png, bytes)
    assert isinstance(size, int) and size == len(png)
    assert isinstance(outcome.data["durationMs"], float)
    assert f"{size} PNG bytes" in outcome.summary


def test_capture_writes_no_file_anywhere_in_the_data_home() -> None:
    """Node 3.4 c: bytes only — a screenshot must never be spooled into the data home."""
    root = data_dir()
    before = _files(root)
    shot = screen.capture(0)
    after = _files(root)

    assert after == before
    assert isinstance(shot["png"], bytes)


def test_the_source_never_hands_to_png_an_output_path() -> None:
    """The no-file rule is a property of the code, not of one lucky call."""
    source = Path(screen.__file__).read_text(encoding="utf-8")
    assert "to_png(shot.rgb, shot.size)" in source
    for forbidden in ("tempfile", "write_bytes", "NamedTemporaryFile", "output="):
        assert forbidden not in source, forbidden


def test_the_capture_is_denied_without_the_screen_capture_switch() -> None:
    """Node 3.4 c: ``screen.capture`` is the capability the gate's own switch governs."""
    spec = ToolSpec(
        name="capture_screen",
        description="capture one monitor",
        capabilities=screen.CAPABILITIES,
        callable=screen.capture_screen,
    )

    off = Settings(permissions={"computerControl": True, "screenCapture": False})
    on = Settings(permissions={"computerControl": True, "screenCapture": True})
    master_off = Settings(permissions={"computerControl": False, "screenCapture": True})

    assert policy_for(spec, off) == "deny"
    assert policy_for(spec, master_off) == "deny"
    assert policy_for(spec, on) == "allow"


def test_a_1920x1080_capture_returns_in_under_500_ms() -> None:
    """Node 3.4 d: a real 1920x1080 grab+encode on this machine, timed and bounded."""
    from mss import MSS

    with MSS() as session:
        monitors = list(session.monitors)

    candidates = [
        index
        for index, rect in enumerate(monitors)
        if int(rect["width"]) == 1920 and int(rect["height"]) == 1080
    ]
    if not candidates:  # pragma: no cover - this machine has two such displays
        pytest.skip("this desktop has no 1920x1080 display to time")

    started = time.perf_counter()
    shot = screen.capture(candidates[0])
    elapsed_ms = (time.perf_counter() - started) * 1000.0

    assert (shot["width"], shot["height"]) == (1920, 1080)
    assert _ihdr_size(shot["png"]) == (1920, 1080)
    assert elapsed_ms < 500.0, f"a 1920x1080 capture took {elapsed_ms:.1f} ms"


async def test_a_stuck_capture_is_abandoned_and_the_worker_replaced() -> None:
    """Node 3.4: a wedged capture reports a timeout and does not park the next one."""
    before = screen._worker.generation

    with pytest.raises(TimeoutError):
        await screen._worker.run(lambda: time.sleep(0.5), timeout=0.05)

    assert screen._worker.generation == before + 1
    assert await screen._worker.run(lambda: "ok", timeout=2) == "ok"


def test_importing_the_module_imports_no_capture_library() -> None:
    """Node 3.4's lazy-import rule: no mss, no PIL and no COM at import time."""
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_PROBE],
        cwd=CORE_ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]", f"an import pulled in capture: {result.stdout}"


def test_the_capture_library_is_imported_inside_a_function_only() -> None:
    """The laziness is in the source: ``mss`` is imported inside ``_capture_job``."""
    source = Path(screen.__file__).read_text(encoding="utf-8")
    top_level: list[str] = []
    for node in ast.parse(source).body:
        if isinstance(node, ast.Import):
            top_level.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            top_level.append(node.module or "")

    assert not [name for name in top_level if name.startswith(("mss", "PIL"))]
    assert "from mss import MSS" in source
    assert "from mss.tools import to_png" in source
    assert "def _capture_job(" in source
