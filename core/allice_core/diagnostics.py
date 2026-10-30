"""Diagnostics: the sidecar's bounded error history and its two probes.

The sidecar keeps **no file log**. ``main.py`` writes to stderr only, the Rust supervisor keeps
one line of it (``sidecar.rs``), and an installed build has no console at all — so a person who
reports "it says something about the microphone" has nothing to hand over. This module is the
answer: a ring that remembers the newest warnings and errors **in this process**, and two probes
that can be asked a question instead of being inferred from a log nobody can read.

Three rules shape it:

* **Bounded, always.** :class:`ErrorRing` is a ``deque(maxlen=...)`` of
  :data:`MAX_ERROR_RECORDS` records. It never grows, it never blocks and it never spills to disk;
  a thousand warnings cost exactly 200 records of memory.
* **Redacted like every other detail.** A record's message goes through
  :func:`allice_core.control.redact.redact_text` — the same function every user-facing ``detail``
  already uses — so ``password=hunter2`` in an exception string is masked before it is ever stored.
  Nothing here can carry the subscription key: the key is read from the environment and this module
  never formats it into a message.
* **A missing tool is data, not an error.** An absent ``nvidia-smi`` is
  ``available: false`` with a sentence saying so. The probes are read-only observations; neither
  one can take a request down, retry, or start a download.

The ring is installed by :func:`allice_core.main.main`, **not** by ``create_app``: the app factory
is called hundreds of times by the test suite, and a factory that touched the global logging tree
would collect the suite's own warnings into every app it built.

Two probes, two shapes, both explicit actions:

* :func:`probe_gpu` runs ``nvidia-smi --query-gpu=name,memory.total,memory.used`` with a 2 s bound
  and ``CREATE_NO_WINDOW`` (no console flash), and is called by ``GET /diagnostics``.
* :func:`probe_endpoint` makes **exactly one** ``GET .../v1/models`` and reports the HTTP status.
  It is called only by ``POST /diagnostics/endpoint`` — never on boot, never on a page load, so a
  settings window cannot hammer opencode-go by being opened.

Both are injected through the :class:`Diagnostics` object handed to ``create_app``, so a test can
hand in a fake runner/opener and run the real routes with no process and no socket.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Protocol, TypeAlias, cast

from allice_core import __version__
from allice_core.control.redact import redact_text
from allice_core.llm.opencode import SESSION_HEADER, USER_AGENT, session_id

__all__ = [
    "ENDPOINT_TIMEOUT_SECONDS",
    "GPU_TIMEOUT_SECONDS",
    "MAX_ERROR_RECORDS",
    "MODELS_ENDPOINT",
    "Diagnostics",
    "EndpointInfo",
    "ErrorRecord",
    "ErrorRing",
    "GpuInfo",
    "install_error_ring",
    "probe_endpoint",
    "probe_gpu",
    "shared_ring",
]

logger = logging.getLogger(__name__)

#: The ``User-Agent`` request header name, spelled out so the probe's headers read as a table.
USER_AGENT_HEADER: Final = "User-Agent"

#: How many records the ring keeps. The newest wins: a 201st record evicts the oldest.
MAX_ERROR_RECORDS: Final = 200

#: Everything at or above this level is kept. ``WARNING`` rather than ``ERROR`` because the
#: sidecar's interesting failures are warnings ("voice models missing", "skills are off"), and an
#: error-only ring would be empty on exactly the machine that needs it.
CAPTURED_LEVEL: Final = logging.WARNING

#: The GPU probe's bound. ``nvidia-smi`` answers in tens of milliseconds on a healthy machine; two
#: seconds is generous and still invisible next to a person's patience.
GPU_TIMEOUT_SECONDS: Final = 2.0

#: The endpoint probe's bound. The shell's catalog sync allows 15 s to connect; this probe returns
#: nothing but a status, so it is shorter — still long enough for a slow TLS handshake.
ENDPOINT_TIMEOUT_SECONDS: Final = 10.0

#: The catalog endpoint (GR-002), the same literal as ``MODELS_ENDPOINT`` in
#: ``src/pages/settings/tabs/catalogSync.ts``. Deliberately not derived from
#: ``opencode.baseUrl``: that setting points at the *chat* gateway, and the catalog has its own
#: documented URL. A probe of a different endpoint would be a true fact about the wrong thing.
MODELS_ENDPOINT: Final = "https://opencode.ai/inference/go/v1/models"

#: What the payload's ``endpoint.detail`` says before the first ``POST /diagnostics/endpoint``.
NEVER_PROBED_DETAIL: Final = (
    "the model endpoint has not been checked in this session; press Check endpoint to ask it"
)

#: ``creationflags`` for ``nvidia-smi``: a console window must never flash on the user's screen.
#: Zero off Windows, where the flag does not exist and no console is created anyway.
_NO_WINDOW: Final = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: How much of the catalog body is read to count the models. The real answer is ~40 KB; the bound
#: only stops a surprised response from being read into memory all the way.
_MAX_BODY_BYTES: Final = 1024 * 1024


# --------------------------------------------------------------------------- the error ring


@dataclass(frozen=True, slots=True)
class ErrorRecord:
    """One captured log record, already redacted and bounded.

    ``at`` is UTC and second-resolution, because a diagnostic payload is compared between runs by
    a person holding two files, not by a scheduler.
    """

    at: str
    level: str
    logger: str
    message: str


def _stamp(created: float) -> str:
    """A log record's creation time as ``2026-10-30T14:05:09Z``."""
    return datetime.fromtimestamp(created, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ErrorRing(logging.Handler):
    """A bounded handler that keeps the newest :data:`MAX_ERROR_RECORDS` warnings and errors.

    Attached to the root logger (and to ``uvicorn.error``, whose records do not propagate), it is
    the only history this process has. ``emit`` is written defensively: a handler that raises can
    make its *caller* fail, and a diagnostics feature must never be able to break the thing it
    observes.
    """

    def __init__(self, capacity: int = MAX_ERROR_RECORDS) -> None:
        super().__init__(level=CAPTURED_LEVEL)
        if capacity < 1:
            raise ValueError("the error ring needs room for at least one record")
        self.capacity = capacity
        # The bound is the deque's, not a check: it is impossible for this to exceed `capacity`,
        # even under a burst from several threads.
        self._records: deque[ErrorRecord] = deque(maxlen=capacity)
        # Format-free: the message is `record.getMessage()`, never the logging formatter's output.
        self.setFormatter(None)

    def emit(self, record: logging.LogRecord) -> None:
        """Keep one redacted, clipped copy of ``record``. Never raises.

        The level is checked here as well as by the logger that called this handler: ``emit`` is
        public on a ``Handler``, so the ring's "warnings and errors only" contract must hold even
        when something hands it a record directly (a test, a future second attachment point).
        """
        if record.levelno < self.level:
            return
        try:
            message = redact_text(record.getMessage())
        except Exception:  # a broken `__str__` in a log argument must not break logging
            self.handleError(record)
            return
        self._records.append(
            ErrorRecord(
                at=_stamp(record.created),
                level=record.levelname,
                logger=record.name,
                message=message,
            )
        )

    def records(self) -> tuple[ErrorRecord, ...]:
        """The kept records, oldest first — a log is read forwards, the tab shows it backwards."""
        return tuple(self._records)

    def clear(self) -> None:
        """Forget everything kept so far (tests and a deliberate reset; boot never calls it)."""
        self._records.clear()


_SHARED_RING: ErrorRing | None = None


def shared_ring() -> ErrorRing:
    """The process's one ring, created on first use.

    One object for the whole process on purpose: ``main()`` installs it, ``create_app`` reads it,
    and a second app in the same process (the test suite builds dozens) sees the same history
    instead of a fresh empty one.
    """
    global _SHARED_RING
    if _SHARED_RING is None:
        _SHARED_RING = ErrorRing()
    return _SHARED_RING


#: The loggers the ring is attached to: the root logger, and only it.
#:
#: Root receives every ``allice_core.*`` record by propagation, and — because ``main()`` hands
#: uvicorn ``log_config=None`` — uvicorn's own ``uvicorn.error``/``uvicorn.access`` records too.
#: Uvicorn's default logging configuration would be fatal to a root *or* child attachment: it runs
#: ``dictConfig`` inside ``Server.serve()``, which clears the handlers of every logger it names
#: (measured on this tree: a handler added to ``uvicorn`` before ``serve()`` is gone afterwards;
#: the root logger's is not). Off that path, one attachment captures everything exactly once.
RING_LOGGERS: Final[tuple[str, ...]] = ("",)


def install_error_ring(ring: ErrorRing | None = None) -> ErrorRing:
    """Attach ``ring`` (default: :func:`shared_ring`) to :data:`RING_LOGGERS`, once.

    Idempotent **per logger and per ring**: calling it twice — a reload, a second ``main()`` in a
    test — leaves one handler attached, so no record is captured twice. It never removes a handler
    it did not add, and it changes no level: the ring's own level is :data:`CAPTURED_LEVEL` and the
    loggers keep theirs.
    """
    target = ring if ring is not None else shared_ring()
    for name in RING_LOGGERS:
        holder = logging.getLogger(name)
        if not any(handler is target for handler in holder.handlers):
            holder.addHandler(target)
    return target


# --------------------------------------------------------------------------- the GPU probe


@dataclass(frozen=True, slots=True)
class GpuInfo:
    """What ``nvidia-smi`` said, or why it could not be asked.

    ``available`` is false for every "cannot answer" case — no tool, a timeout, a non-zero exit, an
    unparsable line — and ``detail`` always carries the reason. There is no error state: a machine
    without an NVIDIA GPU is not a broken machine.
    """

    available: bool
    name: str | None = None
    total_mb: int | None = None
    used_mb: int | None = None
    detail: str | None = None


#: ``nvidia-smi`` seam: ``runner(executable, timeout) -> (returncode, stdout, stderr)``.
#:
#: Shaped like a subprocess result rather than like :class:`GpuInfo` so a test can assert what the
#: probe did with a realistic answer (including a non-zero exit) instead of only the summary.
GpuRunner: TypeAlias = Callable[[str, float], "tuple[int, str, str]"]

#: The one query the probe asks: name, total MiB, used MiB, one line per GPU, no units suffix.
_GPU_ARGS: Final[tuple[str, ...]] = (
    "--query-gpu=name,memory.total,memory.used",
    "--format=csv,noheader,nounits",
)


def _run_nvidia_smi(executable: str, timeout: float) -> tuple[int, str, str]:
    """Run one ``nvidia-smi`` query with no console window and a hard timeout."""
    completed = subprocess.run(
        [executable, *_GPU_ARGS],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        creationflags=_NO_WINDOW,
    )
    return completed.returncode, completed.stdout, completed.stderr


def _parse_gpu_row(row: str) -> tuple[str, int, int] | None:
    """``NVIDIA GeForce RTX 3060, 12288, 654`` → ``("NVIDIA GeForce RTX 3060", 12288, 654)``.

    Split from the right: a marketing name may contain a comma, the two numbers never do.
    """
    parts = row.rsplit(",", 2)
    if len(parts) != 3:
        return None
    name = parts[0].strip()
    try:
        total = int(parts[1].strip())
        used = int(parts[2].strip())
    except ValueError:
        return None
    if not name or total <= 0 or used < 0:
        return None
    return name, total, used


def probe_gpu(
    *,
    runner: GpuRunner | None = None,
    which: Callable[[str], str | None] | None = None,
) -> GpuInfo:
    """Ask ``nvidia-smi`` for the GPU's name and memory. Never raises.

    ``runner`` and ``which`` are seams: the tests hand in a fake command and a fake lookup so the
    probe's decision table is exercised without a process. Both default to the real thing.
    """
    locate = which if which is not None else shutil.which
    executable = locate("nvidia-smi")
    if executable is None:
        return GpuInfo(
            available=False,
            detail=(
                "nvidia-smi was not found on PATH: this machine has no NVIDIA driver reporting "
                "tool, so GPU memory cannot be read"
            ),
        )
    run = runner if runner is not None else _run_nvidia_smi
    started = time.perf_counter()
    try:
        code, out, err = run(executable, GPU_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return GpuInfo(
            available=False,
            detail=f"nvidia-smi did not answer within {GPU_TIMEOUT_SECONDS:g} s",
        )
    except OSError as exc:  # FileNotFoundError, PermissionError, a stuck driver
        return GpuInfo(
            available=False,
            detail=redact_text(f"nvidia-smi could not be started: {type(exc).__name__}: {exc}"),
        )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    if code != 0:
        first = err.strip().splitlines()[0] if err.strip() else "no output"
        return GpuInfo(
            available=False,
            detail=redact_text(f"nvidia-smi exited with code {code}: {first}"),
        )
    rows = [line for line in out.splitlines() if line.strip()]
    parsed = _parse_gpu_row(rows[0]) if rows else None
    if parsed is None:
        seen = rows[0][:80] if rows else "no output"
        return GpuInfo(
            available=False,
            detail=redact_text(f"nvidia-smi answered in an unexpected format: {seen}"),
        )
    name, total, used = parsed
    detail = f"nvidia-smi answered in {elapsed_ms} ms"
    if len(rows) > 1:
        detail += f"; {len(rows)} GPUs present, reporting the first"
    return GpuInfo(available=True, name=name, total_mb=total, used_mb=used, detail=detail)


# --------------------------------------------------------------------------- the endpoint probe


class HttpResponse(Protocol):
    """The bit of a ``urlopen`` answer the probe reads (so an opener seam is trivial to fake)."""

    @property
    def status(self) -> int: ...

    def read(self, amt: int | None = ...) -> bytes: ...


#: ``urlopen``-shaped seam: ``opener(request, timeout) -> response``.
#:
#: :func:`allice_core.voice.payload.load_manifest` established this style for the one other place
#: the sidecar fetches a URL; the request object is exposed (rather than a bare URL) so a test can
#: assert the headers — the probe must send the GR-002 pair and must send **no** credential.
HttpOpener: TypeAlias = Callable[[urllib.request.Request, float], HttpResponse]


@dataclass(frozen=True, slots=True)
class EndpointInfo:
    """One model-endpoint check: the HTTP status it answered, or why it did not.

    ``state`` is one of ``ok`` (2xx), ``unauthorized`` (401/403), ``http-error`` (any other status
    came back), ``unreachable`` (no answer at all) or ``unknown`` (nothing was asked yet). The
    distinction matters: "the server said 500" and "there is no network" send a person to two
    different places, and a payload that collapsed them would be useless.
    """

    state: str
    detail: str | None = None
    status: int | None = None
    url: str = MODELS_ENDPOINT
    checked_at: str | None = None
    models: int | None = None


def _open_models(request: urllib.request.Request, timeout: float) -> HttpResponse:
    """The real opener: one GET, with the probe's 10 s bound."""
    return cast(HttpResponse, urllib.request.urlopen(request, timeout=timeout))


def _state_for(status: int) -> str:
    """The state a status code means, in the payload's vocabulary."""
    if 200 <= status < 300:
        return "ok"
    if status in (401, 403):
        return "unauthorized"
    return "http-error"


def _status_meaning(status: int) -> str:
    """One short clause naming what a non-2xx status means, so the tab need not translate it."""
    if status in (401, 403):
        return "the endpoint refused the request"
    if status == 404:
        return "the catalog URL is not served by this gateway"
    if status == 429:
        return "the gateway is rate-limiting this client"
    if status >= 500:
        return "the gateway failed the request"
    return "the endpoint did not accept the request"


def _count_models(response: HttpResponse) -> int | None:
    """How many entries the catalog body lists, or ``None`` when it cannot be read.

    Nothing depends on this number: it is the one field that tells "200 from a captive portal" from
    "200 from opencode-go", and a body that is not a model list simply leaves it absent.
    """
    try:
        raw = response.read(_MAX_BODY_BYTES)
    except OSError:
        return None
    try:
        payload: object = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(payload, dict):
        payload = payload.get("data")
    if isinstance(payload, list):
        return len(payload)
    return None


def probe_endpoint(
    *,
    opener: HttpOpener | None = None,
    now: Callable[[], str] | None = None,
) -> EndpointInfo:
    """Make exactly one ``GET`` of the model catalog and report what happened. Never raises.

    One request, no retry, no fallback URL, no ``HEAD`` beforehand — the acceptance is a request
    count of one, and it is asserted by counting through the ``opener`` seam. The subscription key
    is not sent: the catalog answered 200 without it (GR-002), and this probe must never be the
    place a credential leaks into a request log.
    """
    clock = now if now is not None else (lambda: _stamp(time.time()))
    request = urllib.request.Request(
        MODELS_ENDPOINT,
        method="GET",
        headers={
            "Accept": "application/json",
            USER_AGENT_HEADER: USER_AGENT,
            SESSION_HEADER: session_id(),
        },
    )
    open_url = opener if opener is not None else _open_models
    started = time.perf_counter()
    try:
        response = open_url(request, ENDPOINT_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        # A status *is* an answer: 401 from the gateway is a fact about the gateway, not a failure
        # of the probe, so it is reported with the code rather than swallowed as "unreachable".
        status = int(exc.code)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return EndpointInfo(
            state=_state_for(status),
            detail=f"GET {MODELS_ENDPOINT} answered HTTP {status} in {elapsed_ms} ms: "
            f"{_status_meaning(status)}",
            status=status,
            checked_at=clock(),
        )
    except OSError as exc:
        # URLError, a refused connection, a timeout — all "no answer", all the same state.
        reason = getattr(exc, "reason", exc)
        return EndpointInfo(
            state="unreachable",
            detail=redact_text(
                f"GET {MODELS_ENDPOINT} got no answer within {ENDPOINT_TIMEOUT_SECONDS:g} s: "
                f"{reason}"
            ),
            checked_at=clock(),
        )

    status = int(response.status)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    models = _count_models(response) if _state_for(status) == "ok" else None
    detail = f"GET {MODELS_ENDPOINT} answered HTTP {status} in {elapsed_ms} ms"
    if _state_for(status) != "ok":
        detail += f": {_status_meaning(status)}"
    elif models is not None:
        detail += f" · {models} models listed"
    return EndpointInfo(
        state=_state_for(status),
        detail=detail,
        status=status,
        checked_at=clock(),
        models=models,
    )


# --------------------------------------------------------------------------- the diagnostics object


class Diagnostics:
    """Everything ``GET /diagnostics`` needs that is not one of the app's collaborators.

    The app owns the collaborators (voice, memory, control, the camera) and projects them into
    ``SubsystemReport``s itself; this object owns what belongs to the *process*: its identity, the
    error ring, the GPU probe and the last endpoint answer.

    Injected through ``create_app(diagnostics=...)``. The default instance is what a sidecar built
    without one uses — it reads the shared ring and the real probes, and reports ``port: None``
    because nothing told it the port it is listening on (``main()`` does).
    """

    def __init__(
        self,
        *,
        port: int | None = None,
        ring: ErrorRing | None = None,
        pid: int | None = None,
        version: str = __version__,
        gpu_probe: Callable[[], GpuInfo] | None = None,
        endpoint_probe: Callable[[], EndpointInfo] | None = None,
        endpoint: EndpointInfo | None = None,
    ) -> None:
        self.port = port
        self.ring = ring if ring is not None else shared_ring()
        self.pid = pid if pid is not None else os.getpid()
        self.version = version
        self._gpu_probe = gpu_probe if gpu_probe is not None else probe_gpu
        self._endpoint_probe = endpoint_probe if endpoint_probe is not None else probe_endpoint
        self._endpoint = (
            endpoint
            if endpoint is not None
            else EndpointInfo(state="unknown", detail=NEVER_PROBED_DETAIL)
        )

    def errors(self) -> tuple[ErrorRecord, ...]:
        """The ring's records, oldest first."""
        return self.ring.records()

    @property
    def endpoint(self) -> EndpointInfo:
        """The last endpoint answer (``unknown`` until :meth:`check_endpoint` is called)."""
        return self._endpoint

    def gpu(self) -> GpuInfo:
        """Run the GPU probe now — it is a live measurement, never a cached one."""
        return self._gpu_probe()

    def check_endpoint(self) -> EndpointInfo:
        """Ask the model endpoint once and remember the answer for the next ``GET /diagnostics``."""
        info = self._endpoint_probe()
        self._endpoint = info
        return info
