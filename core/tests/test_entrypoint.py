"""Process-level contract test — the only test that uses a real socket.

Proves the three things the Rust supervisor depends on, with no model calls involved:

1. ``uv run python -m allice_core.main`` prints exactly one ``ALICE_PORT=<n>`` line;
2. ``GET /health`` answers the superset contract on that port;
3. ``GET /events`` delivers a ``backend.status`` event over HTTP, and the process shuts down
   gracefully (lifespan ran) when asked to stop.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

CORE_ROOT = Path(__file__).resolve().parents[1]
HANDSHAKE_TIMEOUT = 60.0
EVENT_TIMEOUT = 20.0
EXIT_TIMEOUT = 20.0

#: Windows: run the child in its own process group so ``CTRL_BREAK_EVENT`` reaches it.
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


class Sidecar:
    """A spawned sidecar process plus the collectors for its two output streams."""

    def __init__(self, *, parent_pipe: bool = False) -> None:
        env = dict(os.environ)
        if parent_pipe:
            env["ALLICE_PARENT_PIPE"] = "1"
        # The supervisor may run without a key configured; the sidecar must still start.
        env.pop("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY", None)
        # Hermetic settings: point %APPDATA% at a scratch directory so the child reads no
        # settings document at all. Without this, a developer who enabled voice in their real
        # settings would have this test open their microphone (and load 5 MB of ONNX models).
        scratch = tempfile.mkdtemp(prefix="allice-entrypoint-")
        env["APPDATA"] = scratch
        env["XDG_CONFIG_HOME"] = scratch
        env["ALLICE_CONFIG_DIR"] = scratch  # macOS ignores both of the above
        self._scratch = scratch
        self.process = subprocess.Popen(
            [sys.executable, "-m", "allice_core.main"],
            cwd=str(CORE_ROOT),
            stdin=subprocess.PIPE if parent_pipe else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            creationflags=_CREATE_NEW_PROCESS_GROUP,
        )
        self.stdout_lines: queue.Queue[str] = queue.Queue()
        self.stderr_chunks: list[str] = []
        self._threads = [
            threading.Thread(target=self._pump_stdout, daemon=True),
            threading.Thread(target=self._pump_stderr, daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _pump_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.stdout_lines.put(line)

    def _pump_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self.stderr_chunks.append(line)

    @property
    def stderr(self) -> str:
        return "".join(self.stderr_chunks)

    def await_port(self, timeout: float = HANDSHAKE_TIMEOUT) -> int:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                pytest.fail(f"no ALICE_PORT line within {timeout}s\nstderr:\n{self.stderr}")
            try:
                line = self.stdout_lines.get(timeout=remaining)
            except queue.Empty:  # pragma: no cover - awaited above
                continue
            if line.startswith("ALICE_PORT="):
                return int(line.strip().split("=", 1)[1])

    def drain_stdout(self) -> list[str]:
        lines: list[str] = []
        while True:
            try:
                lines.append(self.stdout_lines.get_nowait())
            except queue.Empty:
                return lines

    def stop(self, timeout: float = EXIT_TIMEOUT) -> int | None:
        if self.process.poll() is not None:
            return self.process.returncode
        if sys.platform == "win32":
            self.process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            self.process.send_signal(signal.SIGTERM)
        try:
            return self.process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:  # pragma: no cover - signals a hang in shutdown
            self.process.kill()
            raise


@pytest.fixture
def sidecar(request: pytest.FixtureRequest) -> Iterator[Sidecar]:
    process = Sidecar(parent_pipe=getattr(request, "param", False))
    try:
        yield process
    finally:
        if process.process.poll() is None:  # pragma: no cover - only on a failing test
            process.process.kill()
            process.process.wait(timeout=EXIT_TIMEOUT)
        for thread in process._threads:
            thread.join(timeout=5)


def test_port_handshake_health_events_and_graceful_shutdown(sidecar: Sidecar) -> None:
    port = sidecar.await_port()
    base_url = f"http://127.0.0.1:{port}"

    assert 0 < port < 65_536

    health = httpx.get(f"{base_url}/health", timeout=10.0)
    assert health.status_code == 200
    body = health.json()
    assert body["ok"] is True
    assert set(body) == {"ok", "version", "models"}
    assert set(body["models"]) == {"chat", "vision", "utility"}

    with httpx.stream("GET", f"{base_url}/events", timeout=EVENT_TIMEOUT) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        event = _first_event(response.iter_lines())

    assert event["event"] == "backend.status"
    assert event["state"] in {"ready", "error"}
    assert isinstance(event["detail"], str)

    returncode = sidecar.stop()

    handshake_lines = [
        line for line in [*sidecar.drain_stdout(), ""] if line.startswith("ALICE_PORT=")
    ]
    assert handshake_lines == []  # the single line was consumed by await_port and not repeated
    assert returncode is not None
    assert "allice-core stopped" in sidecar.stderr


def _first_event(lines: Iterator[str]) -> dict[str, object]:
    for line in lines:
        if line.startswith("data: "):
            payload = json.loads(line[len("data: ") :])
            assert isinstance(payload, dict)
            return payload
        if line.startswith("ALICE_PORT="):  # pragma: no cover - would mean a polluted stdout
            pytest.fail("the handshake line leaked onto the SSE stream")
    pytest.fail("the SSE stream ended before any event arrived")  # pragma: no cover


@pytest.mark.parametrize("sidecar", [True], indirect=True)
def test_the_core_exits_cleanly_when_the_parent_pipe_closes(sidecar: Sidecar) -> None:
    """A shell that dies without stopping the core (Ctrl+C on ``tauri dev``) closes the pipe."""
    port = sidecar.await_port()
    assert httpx.get(f"http://127.0.0.1:{port}/health", timeout=5).status_code == 200

    assert sidecar.process.stdin is not None
    sidecar.process.stdin.close()

    returncode = sidecar.process.wait(timeout=EXIT_TIMEOUT)
    assert returncode == 0
    for thread in sidecar._threads:
        thread.join(timeout=5)
    assert "the parent process is gone" in sidecar.stderr
    assert "allice-core stopped" in sidecar.stderr  # the lifespan shutdown ran
