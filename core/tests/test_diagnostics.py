"""``GET /diagnostics`` and ``POST /diagnostics/endpoint``: the ring, the probes, the payload.

Everything here runs offline and process-free: the GPU probe is given a fake ``nvidia-smi`` and the
endpoint probe a counting opener, so the real routes, the real Pydantic models and the real
redaction are exercised without a subprocess, a socket or a driver. The one live measurement lives
in the worklog, not in the gate.
"""

from __future__ import annotations

import json
import logging
import subprocess
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from allice_core import __version__
from allice_core.app import create_app
from allice_core.config import Settings
from allice_core.diagnostics import (
    ENDPOINT_TIMEOUT_SECONDS,
    MAX_ERROR_RECORDS,
    MODELS_ENDPOINT,
    RING_LOGGERS,
    Diagnostics,
    EndpointInfo,
    ErrorRing,
    GpuInfo,
    install_error_ring,
    probe_endpoint,
    probe_gpu,
    shared_ring,
)

# --------------------------------------------------------------------------- harnesses


def _client(diagnostics: Diagnostics | None = None, *, enable_voice: bool = False) -> AsyncClient:
    """An app over the real factory with the diagnostics seam injected."""
    app = create_app(
        settings_provider=Settings,
        diagnostics=diagnostics,
        enable_voice=enable_voice,
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test")


class _FakeResponse:
    """The ``urlopen`` answer shape the probe reads: a status and a body."""

    def __init__(self, body: object, status: int = 200) -> None:
        self._raw = json.dumps(body).encode("utf-8")
        self.status = status

    def read(self, amt: int | None = None) -> bytes:
        return self._raw if amt is None else self._raw[:amt]


class _CountingOpener:
    """An opener that records every request and answers the next canned response."""

    def __init__(self, *answers: object) -> None:
        self.requests: list[urllib.request.Request] = []
        self.timeouts: list[float] = []
        self._answers = list(answers)

    def __call__(self, request: urllib.request.Request, timeout: float) -> Any:
        self.requests.append(request)
        self.timeouts.append(timeout)
        answer = self._answers[min(len(self.requests) - 1, len(self._answers) - 1)]
        if isinstance(answer, Exception):
            raise answer
        return answer


def _diagnostics(
    *,
    gpu: GpuInfo | None = None,
    opener: _CountingOpener | None = None,
    ring: ErrorRing | None = None,
) -> tuple[Diagnostics, _CountingOpener]:
    """A Diagnostics whose two probes are deterministic, plus the opener that counts requests."""
    counting = opener if opener is not None else _CountingOpener(_FakeResponse({"data": [{}] * 3}))
    return (
        Diagnostics(
            port=51234,
            ring=ring or ErrorRing(),
            pid=4242,
            gpu_probe=lambda: gpu or GpuInfo(available=False, detail="no GPU in this test"),
            endpoint_probe=lambda: probe_endpoint(opener=counting),
        ),
        counting,
    )


@pytest.fixture
def clean_root_logger() -> Iterator[None]:
    """Restore the root logger's handler list, so an install test cannot leak into the suite."""
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        yield
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)


# --------------------------------------------------------------------------- the payload


async def test_the_payload_has_the_agreed_shape() -> None:
    diagnostics, _ = _diagnostics(
        gpu=GpuInfo(
            available=True,
            name="NVIDIA GeForce RTX 3060",
            total_mb=12288,
            used_mb=654,
            detail="nvidia-smi answered in 31 ms",
        )
    )

    async with _client(diagnostics) as client:
        response = await client.get("/diagnostics")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "sidecar",
        "voice",
        "memory",
        "control",
        "vision",
        "models",
        "gpu",
        "endpoint",
        "errors",
    }
    assert body["sidecar"] == {"version": __version__, "pid": 4242, "port": 51234}
    assert body["models"] == {
        "chat": "mimo-v2.6-flash",
        "vision": "mimo-v2.6-flash",
        "utility": "mimo-v2.6-flash",
    }
    assert body["gpu"] == {
        "available": True,
        "name": "NVIDIA GeForce RTX 3060",
        "totalMb": 12288,
        "usedMb": 654,
        "detail": "nvidia-smi answered in 31 ms",
    }
    for name in ("voice", "memory", "control", "vision"):
        block = body[name]
        assert set(block) == {"state", "detail", "facts"}
        assert isinstance(block["facts"], dict)


async def test_each_subsystem_degrades_honestly_without_its_runtime() -> None:
    """No voice runtime, memory off, the camera switch off: three different reasons, no errors."""
    diagnostics, _ = _diagnostics()
    settings = Settings.model_validate({"memory": {"enabled": False}})
    app = create_app(
        settings_provider=lambda: settings, diagnostics=diagnostics, enable_voice=False
    )

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://sidecar.test") as c:
        body = (await c.get("/diagnostics")).json()

    assert body["voice"]["state"] == "off"
    assert body["voice"]["detail"] == "voice is disabled in this process"
    assert body["memory"]["state"] == "off"
    assert "memory.enabled" in (body["memory"]["detail"] or "")
    assert body["vision"]["state"] == "off"
    assert body["vision"]["facts"]["enabled"] == "false"
    # Control is built even with its switch off (the gate's own contract): off, with the reason.
    assert body["control"]["state"] == "off"
    assert body["control"]["facts"]["enabled"] == "false"


async def test_the_gpu_probe_is_a_live_measurement_on_every_read() -> None:
    calls: list[int] = []
    diagnostics = Diagnostics(
        ring=ErrorRing(),
        gpu_probe=lambda: _counted(calls),
        endpoint_probe=lambda: pytest.fail("the GET must not probe the endpoint"),
    )

    async with _client(diagnostics) as client:
        first = (await client.get("/diagnostics")).json()
        second = (await client.get("/diagnostics")).json()

    assert calls == [1, 2], "each read runs the probe again; it is not cached"
    assert first["gpu"]["usedMb"] == 1
    assert second["gpu"]["usedMb"] == 2


def _counted(calls: list[int]) -> GpuInfo:
    calls.append(len(calls) + 1)
    return GpuInfo(
        available=True,
        name="NVIDIA GeForce RTX 3060",
        total_mb=12288,
        used_mb=len(calls),
        detail="measured",
    )


async def test_the_endpoint_block_is_unknown_until_it_is_asked() -> None:
    diagnostics, opener = _diagnostics()

    async with _client(diagnostics) as client:
        body = (await client.get("/diagnostics")).json()

    endpoint = body["endpoint"]
    assert endpoint["state"] == "unknown"
    assert endpoint["status"] is None
    assert endpoint["checkedAt"] is None
    assert endpoint["url"] == MODELS_ENDPOINT
    assert "Check endpoint" in (endpoint["detail"] or "")
    assert opener.requests == [], "opening the page must not call opencode-go"


# --------------------------------------------------------------------------- the endpoint probe


async def test_the_endpoint_probe_makes_exactly_one_request_and_reports_the_status() -> None:
    opener = _CountingOpener(_FakeResponse({"object": "list", "data": [{"id": "a"}, {"id": "b"}]}))
    diagnostics, _ = _diagnostics(opener=opener)

    async with _client(diagnostics) as client:
        checked = await client.post("/diagnostics/endpoint")
        after = (await client.get("/diagnostics")).json()

    assert checked.status_code == 200
    body = checked.json()
    assert len(opener.requests) == 1, "one POST is one GET, never a retry"
    assert opener.timeouts == [ENDPOINT_TIMEOUT_SECONDS]
    request = opener.requests[0]
    assert request.get_method() == "GET"
    assert request.full_url == MODELS_ENDPOINT
    assert body["state"] == "ok"
    assert body["status"] == 200
    assert body["models"] == 2
    assert body["checkedAt"] is not None
    assert "HTTP 200" in (body["detail"] or "")
    # The GET reports the answer the POST remembered.
    assert after["endpoint"] == body


async def test_the_endpoint_probe_sends_no_credential_and_the_gr_002_headers() -> None:
    opener = _CountingOpener(_FakeResponse({"data": []}))
    monkeypatch_key = "sentinel-subscription-value"

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ALLICE_OPEN_CODE_SUBSCRIPTION_KEY", monkeypatch_key)
        probe_endpoint(opener=opener)

    headers = {key.lower(): value for key, value in opener.requests[0].header_items()}
    assert headers["user-agent"] == "allice/1.0"
    assert headers["x-opencode-session"], "the stable session id is part of the contract"
    assert "authorization" not in headers, "the catalog answered 200 without a key (GR-002)"
    assert monkeypatch_key not in json.dumps(headers)


@pytest.mark.parametrize(
    ("status", "state"),
    [(401, "unauthorized"), (403, "unauthorized"), (404, "http-error"), (500, "http-error")],
)
def test_a_status_that_came_back_is_an_answer_not_a_failure(status: int, state: str) -> None:
    """A 401 is a fact about the gateway: it is reported with its code, never as 'unreachable'."""
    failure = urllib.error.HTTPError(MODELS_ENDPOINT, status, "nope", _empty_headers(), None)
    opener = _CountingOpener(failure)

    info = probe_endpoint(opener=opener)

    assert len(opener.requests) == 1
    assert info.state == state
    assert info.status == status
    assert f"HTTP {status}" in (info.detail or "")
    assert info.models is None
    assert info.checked_at is not None


def _empty_headers() -> Any:
    """An empty ``email.message.Message``: what ``urlopen`` hands an ``HTTPError``."""
    from email.message import Message

    return Message()


def test_no_answer_is_unreachable_with_no_status() -> None:
    opener = _CountingOpener(urllib.error.URLError("getaddrinfo failed"))

    info = probe_endpoint(opener=opener)

    assert len(opener.requests) == 1
    assert info.state == "unreachable"
    assert info.status is None
    assert "getaddrinfo failed" in (info.detail or "")


def test_a_body_that_is_not_a_model_list_still_reports_its_status() -> None:
    info = probe_endpoint(opener=_CountingOpener(_FakeResponse({"captive": "portal"})))

    assert info.state == "ok"
    assert info.status == 200
    assert info.models is None


# --------------------------------------------------------------------------- the GPU probe


def test_the_gpu_probe_parses_the_first_row() -> None:
    rows = "NVIDIA GeForce RTX 3060, 12288, 654\n"

    info = probe_gpu(runner=lambda exe, timeout: (0, rows, ""), which=lambda name: "/x/nvidia-smi")

    assert info.available is True
    assert (info.name, info.total_mb, info.used_mb) == ("NVIDIA GeForce RTX 3060", 12288, 654)
    assert info.detail is not None and "nvidia-smi answered in" in info.detail


def test_two_gpus_are_reported_one_by_one() -> None:
    rows = "NVIDIA GeForce RTX 3060, 12288, 654\nNVIDIA GeForce RTX 4090, 24564, 12\n"

    info = probe_gpu(runner=lambda exe, timeout: (0, rows, ""), which=lambda name: "/x/nvidia-smi")

    assert info.available is True
    assert info.total_mb == 12288
    assert info.detail is not None and "2 GPUs present" in info.detail


def test_the_gpu_command_runs_with_the_two_second_bound_and_no_console(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default runner: one fixed query, a 2 s bound, `CREATE_NO_WINDOW`, no shell."""
    captured: dict[str, object] = {}

    def fake_run(args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        captured.update(kwargs)
        return subprocess.CompletedProcess(
            args=args,  # type: ignore[arg-type]
            returncode=0,
            stdout="NVIDIA GeForce RTX 3060, 12288, 654\n",
            stderr="",
        )

    monkeypatch.setattr("allice_core.diagnostics.subprocess.run", fake_run)
    monkeypatch.setattr(
        "allice_core.diagnostics.shutil.which", lambda name: "C:/Windows/System32/nvidia-smi.exe"
    )

    info = probe_gpu()

    assert info.available is True
    assert info.name == "NVIDIA GeForce RTX 3060"
    assert captured["args"] == [
        "C:/Windows/System32/nvidia-smi.exe",
        "--query-gpu=name,memory.total,memory.used",
        "--format=csv,noheader,nounits",
    ]
    assert captured["timeout"] == 2.0
    assert captured["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert captured["capture_output"] is True
    assert captured["text"] is True
    assert captured["check"] is False
    assert "shell" not in captured, "no shell: the argv must never be parsed by cmd.exe"


def test_an_absent_tool_is_data_with_the_reason() -> None:
    def never(exe: str, timeout: float) -> tuple[int, str, str]:
        pytest.fail("the probe must not run a command it could not find")
        raise AssertionError  # unreachable; keeps the signature honest for mypy

    info = probe_gpu(runner=never, which=lambda name: None)

    assert info.available is False
    assert info.name is None and info.total_mb is None and info.used_mb is None
    assert info.detail is not None and "not found on PATH" in info.detail


def test_a_timeout_names_the_bound_and_never_raises() -> None:
    def slow(exe: str, timeout: float) -> tuple[int, str, str]:
        raise subprocess.TimeoutExpired(cmd=exe, timeout=timeout)

    info = probe_gpu(runner=slow, which=lambda name: "/x/nvidia-smi")

    assert info.available is False
    assert info.detail is not None and "2 s" in info.detail


def test_a_non_zero_exit_and_an_unparsable_row_are_both_reasons() -> None:
    exited = probe_gpu(
        runner=lambda exe, timeout: (9, "", "NVML: driver/library version mismatch\n"),
        which=lambda name: "/x/nvidia-smi",
    )
    unparsable = probe_gpu(
        runner=lambda exe, timeout: (0, "not a gpu row\n", ""),
        which=lambda name: "/x/nvidia-smi",
    )

    assert exited.available is False
    assert exited.detail is not None and "code 9" in exited.detail
    assert "driver/library version mismatch" in (exited.detail or "")
    assert unparsable.available is False
    assert unparsable.detail is not None and "unexpected format" in unparsable.detail


def test_a_command_that_cannot_start_is_a_reason_not_a_crash() -> None:
    def missing(exe: str, timeout: float) -> tuple[int, str, str]:
        raise FileNotFoundError(2, "The system cannot find the file specified")

    info = probe_gpu(runner=missing, which=lambda name: "C:/Windows/System32/nvidia-smi.exe")

    assert info.available is False
    assert info.detail is not None and "could not be started" in info.detail


# --------------------------------------------------------------------------- the ring


def test_the_ring_keeps_the_newest_two_hundred_and_never_grows() -> None:
    ring = ErrorRing()

    for index in range(MAX_ERROR_RECORDS + 50):
        ring.handle(_record(logging.WARNING, "allice_core.tests.ring", f"record {index}"))

    kept = ring.records()
    assert len(kept) == MAX_ERROR_RECORDS
    assert kept[0].message == "record 50", "the newest 200 win; the first 50 are evicted"
    assert kept[-1].message == f"record {MAX_ERROR_RECORDS + 49}"
    assert ring.capacity == MAX_ERROR_RECORDS


def _record(level: int, name: str, message: str) -> logging.LogRecord:
    return logging.LogRecord(
        name=name,
        level=level,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )


def test_information_is_not_kept_and_errors_are() -> None:
    ring = ErrorRing()

    ring.handle(_record(logging.INFO, "allice_core.x", "a chat turn finished"))
    ring.handle(_record(logging.WARNING, "allice_core.x", "voice models are missing"))
    ring.handle(_record(logging.ERROR, "allice_core.x", "the sidecar could not open memory"))

    kept = ring.records()
    assert [record.level for record in kept] == ["WARNING", "ERROR"]
    assert kept[0].at.endswith("Z")


def test_a_record_message_is_redacted_like_every_other_detail() -> None:
    ring = ErrorRing()

    ring.handle(_record(logging.ERROR, "allice_core.llm", "request failed token=abc123 for user"))
    ring.handle(_record(logging.ERROR, "allice_core.llm", "x" * 5_000))

    first, second = ring.records()
    assert "abc123" not in first.message
    assert "[redacted]" in first.message
    assert len(second.message) <= 200, "a message is bounded exactly like a detail"


def test_installing_the_ring_twice_does_not_duplicate_handlers(clean_root_logger: None) -> None:
    ring = ErrorRing()

    assert install_error_ring(ring) is ring
    assert install_error_ring(ring) is ring
    install_error_ring(ring)

    holders = [handler for handler in logging.getLogger().handlers if handler is ring]
    assert len(holders) == 1

    logging.getLogger("allice_core.tests.install").error("one record, once")
    assert [record.message for record in ring.records()] == ["one record, once"]


def test_the_ring_is_the_root_logger_and_only_the_root_logger() -> None:
    """`main()` hands uvicorn ``log_config=None`` so one attachment really is the whole history."""
    source = Path(__file__).resolve().parents[1] / "allice_core"
    main_source = (source / "main.py").read_text(encoding="utf-8")

    ring = ErrorRing()

    assert RING_LOGGERS == ("",)
    assert install_error_ring(ring) is ring
    try:
        # A child logger's record reaches the root handler by propagation, exactly as every
        # `allice_core.*` and every uvicorn record does now.
        logging.getLogger("allice_core.tests.child").error("one record, once")
        assert [record.message for record in ring.records()] == ["one record, once"]
    finally:
        if ring in logging.getLogger().handlers:
            logging.getLogger().removeHandler(ring)
    assert "log_config=None" in main_source, "without it uvicorn's dictConfig clears its handlers"


def test_the_shared_ring_is_one_object_per_process() -> None:
    assert shared_ring() is shared_ring()
    assert shared_ring() is not ErrorRing()


async def test_the_route_reports_what_the_ring_kept() -> None:
    ring = ErrorRing()
    ring.handle(_record(logging.WARNING, "allice_core.voice", "kokoro voices are missing"))
    ring.handle(_record(logging.ERROR, "allice_core.memory", "password=hunter2 rejected"))
    diagnostics, _ = _diagnostics(ring=ring)

    async with _client(diagnostics) as client:
        body = (await client.get("/diagnostics")).json()

    assert [entry["message"] for entry in body["errors"]] == [
        "kokoro voices are missing",
        "password=[redacted] rejected",
    ]
    assert body["errors"][0]["level"] == "WARNING"
    assert body["errors"][1]["logger"] == "allice_core.memory"
    assert body["errors"][0]["at"].endswith("Z")


# --------------------------------------------------------------------------- the wiring


def test_the_ring_is_installed_in_main_and_not_by_the_factory(tmp_path: Path) -> None:
    """`create_app` never touches the logging tree; `main()` is the one place that does."""
    source = Path(__file__).resolve().parents[1] / "allice_core"
    main_source = (source / "main.py").read_text(encoding="utf-8")
    app_source = (source / "app.py").read_text(encoding="utf-8")
    factory = app_source[app_source.index("def create_app(") :]

    assert "install_error_ring()" in main_source
    assert "Diagnostics(port=port" in main_source, "the port is handed to the payload"
    assert "install_error_ring" not in factory, "the factory is called hundreds of times by tests"
    assert "create_app(diagnostics=Diagnostics(port=port, ring=ring))" in main_source


async def test_the_seam_is_what_makes_the_payload_injectable() -> None:
    """No seam, no fake: the two probes are the process's own (and this test touches neither)."""
    app = create_app(settings_provider=Settings, enable_voice=False)

    assert app.state.diagnostics.port is None, "the factory cannot know the port; main() fills it"
    assert app.state.diagnostics.pid > 0
    assert isinstance(app.state.diagnostics.endpoint, EndpointInfo)
    assert isinstance(app.state.diagnostics.errors(), tuple)
