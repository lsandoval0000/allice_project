"""The on-demand model acquisition job behind ``POST/GET /voice/prefetch`` (SP-8 4.2, R-016/R-020).

An installed Allice ships no uv and no Python — and, deliberately, no CUDA runtime — so the speech
weights and the GPU payload have to be obtainable from inside the running app. This module owns
that job: one object per app, started **only** by an explicit POST. Nothing here runs at boot, at
first launch, on a settings change or after a voice failure, and no SSE event is published — the
Voice tab polls ``GET /voice/prefetch`` while it shows a running job.

Three families, fixed order ``cuda → whisper → kokoro``::

    cuda    the 2 456.3 MB ``nvidia/`` payload (:mod:`allice_core.voice.payload`) — what 4.1's
            ``(CPU fallback: degraded)`` detail is reporting the absence of
    whisper faster-whisper medium (``prefetch()``)
    kokoro  the Kokoro ONNX graph and voice styles (``prefetch_kokoro()``)

``families`` is optional and defaults to ``("whisper", "kokoro")``, so no multi-gigabyte transfer
starts by accident and the wizard's "Prepare speech" step keeps meaning speech only. One failing
family does not cancel the others: a machine that cannot fetch the payload still gets its speech
weights, and each family's own state says what happened.

The job is idempotent while running — a second POST returns the **same** job (same ``jobId``)
rather than starting a second download — and it needs neither ``voice.enabled`` nor a loaded voice
runtime: it only writes files, which is what makes it usable from a fresh install whose first turn
is still on the CPU.

The ``prefetch``/``prefetch_kokoro``/``install_cuda`` names are looked up at call time (they are
module globals, not bound defaults), so a test can monkeypatch
``allice_core.voice.prefetch_job.prefetch`` and run every route offline.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, TypeAlias

from allice_core.control.redact import redact_text
from allice_core.voice.assets import DEFAULT_STT_MODEL_SIZE, kokoro_model_dir, stt_model_dir
from allice_core.voice.payload import PayloadProgress, cuda_state, install_cuda
from allice_core.voice.prefetch import (
    is_prefetched,
    kokoro_is_prefetched,
    prefetch,
    prefetch_kokoro,
)

__all__ = [
    "DEFAULT_FAMILIES",
    "FAMILIES",
    "GPU_FAMILY",
    "GPU_RESTART_DETAIL",
    "FamilyStatus",
    "PrefetchJob",
    "PrefetchState",
    "PrefetchStatus",
    "normalise_families",
]

logger = logging.getLogger(__name__)

#: ``queued`` is a family the POST asked for whose download has not started yet — ``idle``
#: would read as "not installed" in the tab while the job is merely waiting for its turn.
PrefetchState: TypeAlias = Literal["idle", "queued", "running", "done", "error"]

#: Every family the job knows, in the fixed order it runs them.
FAMILIES: Final[tuple[str, ...]] = ("cuda", "whisper", "kokoro")

#: What a POST with no ``families`` asks for: the speech models, never the 2.4 GB payload.
DEFAULT_FAMILIES: Final[tuple[str, ...]] = ("whisper", "kokoro")

GPU_FAMILY: Final = "cuda"

#: The line the Voice tab shows after a payload install: the DLLs are registered once, at model
#: load, so a payload that lands while the sidecar runs cannot take effect. Nothing restarts the
#: sidecar by itself — the person quits and reopens Allice.
GPU_RESTART_DETAIL: Final = "Quit and reopen Allice to use GPU speech"


@dataclass(frozen=True, slots=True)
class FamilyStatus:
    """One family's state and — for a failure or a restart note — its own bounded detail."""

    state: PrefetchState = "idle"
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class PrefetchStatus:
    """A snapshot of the job, for ``GET``/``POST`` (the JSON body is derived from this)."""

    state: PrefetchState
    families: dict[str, FamilyStatus]
    detail: str | None
    restart_required: bool
    job_id: str | None
    started_at: float | None
    finished_at: float | None


def normalise_families(families: Sequence[str] | None) -> tuple[str, ...]:
    """The families to run: known names only, deduplicated, in the fixed order; empty = default.

    An unknown name is dropped rather than run or refused, and an explicit empty list means "the
    default" — the HTTP model validates the names it accepts, so this is the job's own guard for
    a direct caller (the wizard, a test) that got it wrong.
    """
    if not families:
        return DEFAULT_FAMILIES
    requested = set(families)
    selected = tuple(name for name in FAMILIES if name in requested)
    return selected or DEFAULT_FAMILIES


class PrefetchJob:
    """One acquisition job per app: idle until a POST, then one task, then done or error.

    The job keeps the **last** run's answer, which is what makes "a second POST while running
    returns the same job" a property of the object rather than of a lock: while the task is alive
    every POST answers the same ``jobId``, and a POST after it finished starts a new job with a new
    id (a repair run is a legitimate request).
    """

    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._state: PrefetchState = "idle"
        self._families: dict[str, FamilyStatus] = {name: FamilyStatus() for name in FAMILIES}
        self._detail: str | None = None
        self._restart_required = False
        self._job_id: str | None = None
        self._started_at: float | None = None
        self._finished_at: float | None = None
        self._task: asyncio.Task[None] | None = None
        self._force = False

    @property
    def running(self) -> bool:
        """True while the worker task is alive (the POST idempotence rule reads this)."""
        return self._state == "running" and self._task is not None and not self._task.done()

    def status(self) -> PrefetchStatus:
        """A snapshot: the job's own state, with the disk's truth where nothing has run.

        A family the job has not touched reports what is on disk — ``done`` when the weights or the
        payload are already installed, ``idle`` otherwise — so a reinstall reads ``cuda:"done"``
        without downloading anything, and "done" always means "installed", not "installed by this
        process". When the job itself has nothing to say (``idle``), the first family's own note
        becomes the detail, so "no payload at <manifest>; downloading from <url>" reaches the
        tab before the button is pressed.
        """
        families = {name: self._family_status(name) for name in FAMILIES}
        detail = self._detail
        if detail is None:
            detail = next((family.detail for family in families.values() if family.detail), None)
        return PrefetchStatus(
            state=self._state,
            families=families,
            detail=detail,
            restart_required=self._restart_required,
            job_id=self._job_id,
            started_at=self._started_at,
            finished_at=self._finished_at,
        )

    def start(
        self, families: Sequence[str] | None = None, *, force: bool = False
    ) -> PrefetchStatus:
        """Start the job, or return the one already running (never called by anything automatic).

        ``force`` is the repair switch an installed app has — the CLI's ``--force`` is not an
        option there, because an installed Allice ships no uv and no Python. It re-downloads the
        speech families even when they read as installed; the GPU payload is never force-fetched
        (a 2 474 MB repair is not something a settings button should imply).

        Must be called with a running event loop (it creates the worker task); the FastAPI handler
        is that caller.
        """
        if self.running:
            logger.info("prefetch: job %s is already running; returning it", self._job_id)
            return self.status()
        requested = normalise_families(families)
        self._force = force
        self._job_id = uuid.uuid4().hex
        self._state = "running"
        self._detail = f"running: {', '.join(requested)}"
        # ``restart_required`` is *not* reset here: it is a property of this process's lifetime
        # ("the payload landed but the DLLs were registered before it"), so a later whisper-only
        # run must not clear it — only a relaunch does.
        self._families = {name: FamilyStatus() for name in FAMILIES}
        # The families are marked here, not in the worker: the POST's own body must already say
        # what the job is doing, and the task cannot run before the handler returns. Everything
        # after the first is "queued" — "idle" would read as "not installed" in the tab while the
        # job is simply waiting for the family in front of it.
        for position, name in enumerate(requested):
            self._families[name] = FamilyStatus("running" if position == 0 else "queued")
        self._started_at = self._clock()
        self._finished_at = None
        self._task = asyncio.get_running_loop().create_task(self._run(requested))
        logger.info("prefetch: job %s started for %s", self._job_id, ", ".join(requested))
        return self.status()

    async def _run(self, families: tuple[str, ...]) -> None:
        """Run the requested families in order; one failure never cancels the others."""
        errors: list[str] = []
        for name in FAMILIES:
            if name not in families:
                continue
            self._families[name] = FamilyStatus("running")
            # A payload that was already complete before this job needs no relaunch: its DLLs
            # were registered with it at model load, so only a payload that *lands* now sets the
            # restart flag — a reinstall must not claim a relaunch is pending.
            landed_payload = name == GPU_FAMILY and cuda_state().state != "done"
            try:
                detail = await asyncio.to_thread(self._install, name)
            except Exception as exc:
                message = _bounded(str(exc).strip() or type(exc).__name__)
                self._families[name] = FamilyStatus("error", message)
                errors.append(f"{name}: {message}")
                logger.warning("prefetch: %s failed: %s", name, message)
                continue
            if landed_payload:
                # The DLLs are registered once, at model load: a payload that lands while the
                # sidecar runs cannot take effect, and nothing restarts the sidecar by itself.
                self._restart_required = True
            family_detail = (
                GPU_RESTART_DETAIL
                if name == GPU_FAMILY and self._restart_required
                else _bounded(detail)
            )
            self._families[name] = FamilyStatus("done", family_detail)
            self._detail = family_detail
        self._finished_at = self._clock()
        if errors:
            self._state = "error"
            self._detail = _bounded("; ".join(errors))
        else:
            self._state = "done"
            done = ", ".join(name for name in families if self._families[name].state == "done")
            summary = f"ready: {done}" if done else "nothing to do"
            self._detail = _bounded(
                f"{summary}. {GPU_RESTART_DETAIL}" if self._restart_required else summary
            )
        logger.info("prefetch: job %s finished (%s)", self._job_id, self._state)

    def _install(self, name: str) -> str:
        """One family on a worker thread: blocking I/O and hashing never touch the event loop."""
        if name == GPU_FAMILY:
            destination = install_cuda(
                progress=self._on_cuda_progress, detail=self._on_cuda_detail
            )
            return f"cuda runtime installed in {destination}"
        if name == "whisper":
            target = prefetch(DEFAULT_STT_MODEL_SIZE, force=self._force)
            return f"whisper weights in {target}"
        target = prefetch_kokoro(force=self._force)
        return f"kokoro graph and voices in {target}"

    def _on_cuda_progress(self, event: PayloadProgress) -> None:
        """Turn one payload progress event into the bounded ``detail`` the GET reports.

        Called from the worker thread; a plain attribute assignment read by the event loop is
        enough here — the value is a string and the next event replaces it.
        """
        self._detail = _bounded(
            f"cuda: {event.done_files}/{event.total_files} files "
            f"({_megabytes(event.done_bytes):.0f} MB of {_megabytes(event.total_bytes):.0f} MB)"
        )

    def _on_cuda_detail(self, text: str) -> None:
        """The payload's one viewer-facing line (where it downloads from) -> ``detail``.

        The payload reports its source before the transfer starts, including the visible fallback
        ("no payload at <path>; downloading from <url>") that used to exist only in the log. It is
        rendered through the same bounded ``_bounded`` pipeline as everything else, and the first
        progress event — or the family's own result — replaces it, the way a progress line is
        replaced.
        """
        self._detail = _bounded(text)

    def _family_status(self, name: str) -> FamilyStatus:
        """The family's own state: the job's record, else what is on disk right now."""
        recorded = self._families[name]
        if recorded.state != "idle":
            return recorded
        if name == GPU_FAMILY:
            disk = cuda_state()
            return FamilyStatus(disk.state, disk.detail)
        if name == "whisper":
            directory = stt_model_dir()
            return (
                FamilyStatus("done", f"whisper weights in {directory}")
                if is_prefetched(directory)
                else FamilyStatus()
            )
        directory = kokoro_model_dir()
        return (
            FamilyStatus("done", f"kokoro graph and voices in {directory}")
            if kokoro_is_prefetched(directory)
            else FamilyStatus()
        )


def _megabytes(size: int) -> float:
    return size / 1_000_000  # decimal MB, the unit the control's label uses


def _bounded(text: str) -> str:
    """A detail the UI can draw: secrets masked and clipped, exactly like every other detail."""
    return redact_text(text)
