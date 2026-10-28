"""Append-only JSONL audit trail for every control decision and every control action.

One file, :func:`audit_path` — ``audit.jsonl`` beside ``settings.json`` in the one data home
:mod:`allice_core.paths` computes. JSONL rather than a database table because the file is a *log*
read by a person (``Get-Content -Tail 40``) and by no query; keeping it out of ``allice.db`` also
keeps the memory schema untouched.

The rules that make the file trustworthy:

* **One line per record, one write per line.** The JSON is serialised *before* the lock and written
  with a single ``write`` of ``line + "\\n"`` while the caller holds a process-wide
  :class:`threading.Lock`. The sidecar appends from the event loop and from ``asyncio.to_thread``
  work, so interleaved half-lines are a real risk, not a theoretical one; 200 concurrent appends
  from 8 threads are a test, not an aspiration.
* **A failure never fails an action.** An unwritable directory, a full disk or a locked file turns
  the append into a no-op that returns ``False`` and is reported *once* at warning level. Losing a
  log line is bad; losing the user's action because the log line could not be written is worse.
* **Redacted on the way in.** :func:`~allice_core.control.redact.redact_args` masks credential keys
  and clips strings; the record cannot be "fixed later" because there is no later.

Nothing here decides *whether* something may run: the gate writes the decision row, the planner
writes the outcome row.

**Provenance is additive (SP-7 D3).** A row may carry ``via`` (the run's kind: only ``skill``
today) and ``skill`` (the skill's name). Both are optional and are emitted **only when set**, so an
ordinary control row keeps exactly the ten keys it always had and every existing greppable query
still works; a reader filters skill rows with ``via == "skill"`` rather than by guessing from the
task id. The gate never sets them — its decision rows stay untagged and correlate with the run's
outcome rows through the shared ``taskId`` (``skill-<name>-<hex8>``), because the gate cannot know
which skill a call belongs to and inventing a ``skill`` parameter there would be a second source of
truth.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from allice_core import paths
from allice_core.control.redact import clip_value, redact_args

__all__ = [
    "AUDIT_FILE_NAME",
    "DECISIONS",
    "OUTCOMES",
    "PROVENANCE_VIA_SKILL",
    "AuditLog",
    "AuditRecord",
    "audit_path",
]

logger = logging.getLogger(__name__)

#: The file name, in the data home the settings document lives in.
AUDIT_FILE_NAME: Final = "audit.jsonl"

#: The only ``via`` value written today: a call made by a run of an installed skill (SP-7).
PROVENANCE_VIA_SKILL: Final = "skill"

#: The decisions a row may record. Documentation, not validation: a typo in a caller must never be
#: able to fail an action, and branch 3 adds ``budget`` for a step-budget stop.
DECISIONS: Final[frozenset[str]] = frozenset(
    {"allow", "approved", "denied", "timeout", "cancelled", "budget"}
)

#: What became of the call a decision was about.
OUTCOMES: Final[frozenset[str]] = frozenset(
    {"allowed", "denied", "cancelled", "ok", "error", "timeout", "aborted", "unavailable", "budget"}
)


def audit_path() -> Path:
    """Location of the audit trail: ``<data home>/audit.jsonl``.

    Computed through :func:`allice_core.paths.data_dir` and never spelled out here, so the file
    follows the same relocation hook (tests, tooling) as the settings document and the database.
    """
    return paths.data_dir() / AUDIT_FILE_NAME


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """One row: who asked for what, what was decided, and what happened.

    ``decision`` is the gate's answer (``allow``/``approved``/``denied``/``timeout``/``cancelled``)
    and ``outcome`` is the call's result; they are separate fields because a confirmation's
    decision is written before the tool runs. ``args`` is redacted by :meth:`to_wire`, so a caller
    may pass the raw arguments it received.

    ``via`` and ``skill`` are the skill run's provenance (:data:`PROVENANCE_VIA_SKILL`). They are
    ``None`` for every ordinary control row and *left out of the wire form* in that case, so a row
    written by the planner, the gate or the grounding policy is byte-for-byte what it was before
    these fields existed — the schema grew by two optional keys, not by two always-empty ones.
    """

    task_id: str
    tool: str
    decision: str
    step: int = 0
    capabilities: tuple[str, ...] = ()
    args: Mapping[str, object] = field(default_factory=dict)
    outcome: str = ""
    detail: str = ""
    duration_ms: float | None = None
    #: How the call was made: ``"skill"`` for a run of an installed skill. Appended after the ten
    #: original fields on purpose — the positional order ``task_id, tool, decision`` is a contract
    #: every existing caller and test relies on.
    via: str | None = None
    #: The name of the skill the call belongs to (the folder name the ladder keys on).
    skill: str | None = None

    def to_wire(self) -> dict[str, object]:
        """The JSON object written to disk, with a UTC timestamp and redacted arguments.

        The ten base keys are always present, in their historical order. ``via``/``skill`` are
        appended only when they are set, which is what keeps "an ordinary row is unchanged" a
        property a test can assert by comparing the whole key set.
        """
        payload: dict[str, object] = {
            "ts": _timestamp(),
            "taskId": self.task_id,
            "step": self.step,
            "tool": self.tool,
            "capabilities": sorted(self.capabilities),
            "decision": self.decision,
            "args": redact_args(self.args),
            "outcome": self.outcome,
            "detail": clip_value(self.detail),
            "durationMs": self.duration_ms,
        }
        if self.via is not None:
            payload["via"] = self.via
        if self.skill is not None:
            payload["skill"] = self.skill
        return payload


def _timestamp() -> str:
    """UTC ISO-8601 with milliseconds and a ``Z`` suffix (locale- and timezone-free)."""
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class AuditLog:
    """An append-only JSONL file that never raises.

    Args:
        path: Explicit file (tests, tooling). Defaults to :func:`audit_path` resolved *per append*,
            so the file follows ``ALLICE_DATA_DIR`` even if it is relocated after construction.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._explicit = path
        self._lock = threading.Lock()
        self._warned = False

    @property
    def path(self) -> Path:
        """The file this log appends to right now."""
        return self._explicit if self._explicit is not None else audit_path()

    def append(self, record: AuditRecord | Mapping[str, object]) -> bool:
        """Append one record; returns whether it reached the disk.

        A mapping is written as-is, which is the escape hatch for a hand-written row (tooling); the
        gate and the planner pass :class:`AuditRecord`. Serialisation and I/O failures are reported
        once and swallowed — an audit trail may not take an action down with it.
        """
        payload = record.to_wire() if isinstance(record, AuditRecord) else dict(record)
        try:
            line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)
        except (TypeError, ValueError) as exc:
            self._warn("an audit record could not be serialised", exc)
            return False

        with self._lock:
            target = self.path
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("a", encoding="utf-8", newline="\n") as handle:
                    handle.write(f"{line}\n")
            except OSError as exc:
                self._warn(f"the audit trail at {target} could not be written", exc)
                return False
        return True

    def _warn(self, problem: str, exc: object) -> None:
        """Report a failure once per process; a busy disk must not flood the log it cannot write."""
        if self._warned:
            return
        self._warned = True
        logger.warning("%s (%s); control actions continue without an audit row", problem, exc)
