"""The audit trail: one durable line per decision, redacted, and never able to fail an action.

The file is the product's accountability record, so the tests are about the two properties a
reader depends on: a line is *whole* (one JSON object, never interleaved, even from 8 threads) and
a line is *safe* (no credential value, no absolute path in the panel-visible string, bounded
strings). The degradation test is the third: an unwritable directory is reported once and the
action still runs.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from allice_core import paths
from allice_core.config import settings_path
from allice_core.control.audit import (
    AUDIT_FILE_NAME,
    AuditLog,
    AuditRecord,
    audit_path,
)
from allice_core.control.redact import (
    MASKED,
    MAX_ARG_CHARS,
    MAX_SUMMARY_CHARS,
    redact_args,
    redact_text,
    task_summary,
)

#: What an absolute path looks like to a reader — the thing a summary may never contain.
_ABSOLUTE_PATH = re.compile(r"[A-Za-z]:\\|\\\\|(?:^|\s)/")


def _lines(path: Path) -> list[dict[str, object]]:
    raw = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in raw.splitlines()]


def test_the_audit_file_is_created_in_the_configured_data_home() -> None:
    log = AuditLog()

    assert log.append(AuditRecord(task_id="task-1", tool="uia.click", decision="allow")) is True

    expected = paths.data_dir() / AUDIT_FILE_NAME
    assert audit_path() == expected
    assert expected.is_file()
    assert audit_path().parent == paths.data_dir()


def test_the_audit_file_follows_a_relocated_data_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The path is resolved per append, so a relocation after construction is honoured."""
    relocated = tmp_path / "relocated-home"
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(relocated))
    log = AuditLog()

    assert log.append(AuditRecord(task_id="t", tool="uia.click", decision="allow")) is True

    assert audit_path() == relocated / AUDIT_FILE_NAME
    assert (relocated / AUDIT_FILE_NAME).is_file()


def test_the_audit_file_sits_beside_the_settings_document() -> None:
    assert audit_path().parent == settings_path().parent
    assert audit_path().name == "audit.jsonl"


def test_one_record_carries_every_documented_field(tmp_path: Path) -> None:
    path = tmp_path / AUDIT_FILE_NAME
    log = AuditLog(path)
    record = AuditRecord(
        task_id="task-7",
        tool="input.type_text",
        decision="approved",
        step=3,
        capabilities=("input.send", "uia.act"),
        args={"text": "hola", "password": "hunter2"},
        outcome="ok",
        detail="input.type_text text=hola",
        duration_ms=12.5,
    )

    assert log.append(record) is True

    rows = _lines(path)
    assert len(rows) == 1
    row = rows[0]
    assert set(row) == {
        "ts",
        "taskId",
        "step",
        "tool",
        "capabilities",
        "decision",
        "args",
        "outcome",
        "detail",
        "durationMs",
    }
    assert row["taskId"] == "task-7"
    assert row["step"] == 3
    assert row["tool"] == "input.type_text"
    assert row["capabilities"] == ["input.send", "uia.act"]  # sorted
    assert row["decision"] == "approved"
    assert row["outcome"] == "ok"
    # `text` is user content that may be a password, so it is masked even though its name says
    # nothing about credentials (see `PRIVATE_ARG_KEYS`); `password` is masked by its name. The
    # masked `text` keeps its length (GR-020 rider 3) so a write step is still attributable, while a
    # credential-shaped key gets no length of its own.
    assert row["args"] == {"text": MASKED, "textLength": 4, "password": MASKED}
    assert row["durationMs"] == 12.5

    stamp = datetime.fromisoformat(str(row["ts"]))
    assert stamp.tzinfo is not None
    assert stamp.utcoffset() == timedelta(0)
    assert stamp <= datetime.now(UTC)


def test_a_decision_row_without_a_duration_keeps_the_field_null(tmp_path: Path) -> None:
    path = tmp_path / AUDIT_FILE_NAME

    AuditLog(path).append(AuditRecord(task_id="t", tool="uia.click", decision="denied"))

    row = _lines(path)[0]
    assert row["durationMs"] is None
    assert row["args"] == {}
    assert row["step"] == 0


def test_provenance_is_additive_and_an_ordinary_record_keeps_its_ten_keys() -> None:
    """SP-7 D3: ``via``/``skill`` are emitted only when set, so every existing row is unchanged.

    The property has to hold on the record itself, not only on a written file: a reader comparing
    key sets is how "an ordinary row still looks the same" is checked without a comparison run.
    """
    ordinary = AuditRecord(task_id="task-1", tool="uia.click", decision="allow")
    assert set(ordinary.to_wire()) == {
        "ts",
        "taskId",
        "step",
        "tool",
        "capabilities",
        "decision",
        "args",
        "outcome",
        "detail",
        "durationMs",
    }
    assert "via" not in ordinary.to_wire()

    tagged = AuditRecord(
        task_id="skill-note-writer-1a2b3c4d",
        tool="fs.write",
        decision="allow",
        via="skill",
        skill="note-writer",
    )
    wire = tagged.to_wire()
    assert set(wire) == set(ordinary.to_wire()) | {"via", "skill"}
    assert (wire["via"], wire["skill"]) == ("skill", "note-writer")
    # The positional contract is untouched: the first three fields are the original three.
    assert list(wire)[:3] == ["ts", "taskId", "step"]
    assert wire["tool"] == "fs.write"
    assert wire["decision"] == "allow"


def test_one_tagged_field_alone_does_not_emit_the_other() -> None:
    """Each key stands alone: a row that knows the skill but not the run kind stays half-tagged."""
    wire = AuditRecord(
        task_id="t", tool="fs.write", decision="allow", skill="note-writer"
    ).to_wire()

    assert "skill" in wire
    assert "via" not in wire


def test_two_hundred_concurrent_appends_from_eight_threads_stay_whole(tmp_path: Path) -> None:
    path = tmp_path / AUDIT_FILE_NAME
    log = AuditLog(path)

    def append(step: int) -> bool:
        return log.append(
            AuditRecord(
                task_id=f"task-{step % 4}",
                tool="uia.click",
                decision="allow",
                step=step,
                # Long enough that a half-written line would be an invalid JSON object.
                args={"text": "x" * 120, "label": f"row {step}"},
            )
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(append, range(200)))

    assert all(results)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 200
    rows = [json.loads(line) for line in lines]
    assert sorted(int(row["step"]) for row in rows) == list(range(200))
    assert all(isinstance(row["ts"], str) for row in rows)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"password": "hunter2"}, {"password": MASKED}),
        ({"apiKey": "sk-live-123"}, {"apiKey": MASKED}),
        ({"subscription_key": "abc"}, {"subscription_key": MASKED}),
        ({"clientSecret": "s"}, {"clientSecret": MASKED}),
        # A name that merely mentions a credential is masked too: the registry never needs it, and
        # a false positive costs a placeholder while a false negative costs a leaked secret.
        ({"tokenCount": 12}, {"tokenCount": MASKED}),
        ({"path": r"C:\notes.txt"}, {"path": r"C:\notes.txt"}),
    ],
)
def test_redaction_masks_every_credential_key(
    args: dict[str, object], expected: dict[str, object]
) -> None:
    redacted = redact_args(args)

    assert redacted == expected
    assert "hunter2" not in json.dumps(redacted)
    assert "sk-live-123" not in json.dumps(redacted)


def test_redaction_clips_strings_and_walks_containers() -> None:
    long_text = "a" * (MAX_ARG_CHARS + 50)

    redacted = redact_args(
        {
            "stdout": long_text,
            "options": {"password": "hunter2", "path": long_text},
            "items": [long_text, 7, None, True],
            "blob": b"\x00" * 8,
            "number": 3.5,
        }
    )

    assert redacted["stdout"] == long_text[:MAX_ARG_CHARS]
    assert redacted["options"] == {"password": MASKED, "path": long_text[:MAX_ARG_CHARS]}
    assert redacted["items"] == [long_text[:MAX_ARG_CHARS], 7, None, True]
    assert redacted["blob"] == "<8 bytes>"
    assert redacted["number"] == 3.5


def test_hotkey_keys_are_auditable_while_typed_text_stays_masked() -> None:
    """Node 5.1 defect 5, both halves in one test.

    Before: `redact_args` masked any key matching ``key``, so every hotkey row read
    ``{"keys": "[redacted]"}`` and the trail could not say ``ctrl+s`` from ``ctrl+shift+n``. After:
    a key *name* list is kept verbatim, and the ``text`` a task types is masked, because that is the
    value that may be a password.
    """
    assert redact_args({"keys": ["ctrl", "s"]}) == {"keys": ["ctrl", "s"]}
    assert redact_args({"text": "hunter2", "keys": ["enter"]}) == {
        "text": MASKED,
        "textLength": 7,
        "keys": ["enter"],
    }
    # The exemption is an exact name, not a pattern: a credential-shaped key is still masked.
    assert redact_args({"apiKey": "sk-live-123", "keys": ["ctrl", "s"]}) == {
        "apiKey": MASKED,
        "keys": ["ctrl", "s"],
    }
    # And it survives into the record, which is what actually reaches `audit.jsonl`.
    chord_row = AuditRecord(
        task_id="t",
        tool="input.hotkey",
        decision="allow",
        args={"keys": ["ctrl", "s"]},
    ).to_wire()
    assert chord_row["args"] == {"keys": ["ctrl", "s"]}
    text_row = AuditRecord(
        task_id="t",
        tool="input.type_text",
        decision="allow",
        args={"text": "hunter2"},
    ).to_wire()
    assert text_row["args"] == {"text": MASKED, "textLength": 7}
    assert "hunter2" not in json.dumps(text_row)


def test_a_masked_write_records_its_length_but_never_its_value() -> None:
    """GR-020 rider 3: ``uia.set_text``'s row keeps the mask *and* says how much was written.

    Before: ``{"window": …, "control": …, "text": "[redacted]"}`` — indistinguishable from a write
    of nothing, which is why the measured Save As step that typed 30 characters into a *label*
    looked exactly like the step that wrote the editor. After: ``textLength`` says 30 and the text
    itself is still gone.
    """
    path = r"C:\Users\Luis\Desktop\hola.txt"
    args = {"window": "Save As", "control": "File name:", "text": path}

    redacted = redact_args(args)

    assert redacted == {
        "window": "Save As",
        "control": "File name:",
        "text": MASKED,
        "textLength": len(path),
    }
    assert "hola.txt" not in json.dumps(redacted)
    assert "Luis" not in json.dumps(redacted)


@pytest.mark.parametrize(
    "args",
    [
        {"path": r"C:\Users\Luis\AppData\Roaming\Allice\settings.json"},
        {"path": "\\\\server\\share\\secrets\\notes.txt"},
        {"path": "/home/luis/private/notes.md"},
        {"path": "C:\\a.txt", "password": "hunter2"},
        {"stdout": "a" * 5000},
        {"text": "hunter2"},
        {"nested": {"path": r"D:\work\report.docx"}},
        {"nested": [r"E:\one\a.txt", r"E:\two\b.txt"]},
    ],
)
def test_the_panel_summary_is_bounded_path_free_and_secret_free(args: dict[str, object]) -> None:
    summary = task_summary("fs.write", args)

    assert isinstance(summary, str)
    assert 0 < len(summary) <= MAX_SUMMARY_CHARS
    assert _ABSOLUTE_PATH.search(summary) is None
    assert "hunter2" not in summary
    assert "Luis" not in summary
    for value in args.values():
        if isinstance(value, str) and len(value) > MAX_SUMMARY_CHARS:
            assert value not in summary


def test_the_panel_summary_names_the_file_but_not_its_directory() -> None:
    summary = task_summary("fs.write", {"path": r"C:\Users\Luis\Desktop\hola.txt"})

    assert summary == "fs.write path=hola.txt"


def test_the_panel_summary_skips_a_masked_key_entirely() -> None:
    summary = task_summary("shell.run", {"password": "hunter2", "cmdlet": "Get-Date"})

    assert summary == "shell.run cmdlet=Get-Date"
    assert MASKED not in summary  # not even a placeholder: the key is not the panel's business


def test_the_panel_summary_names_at_most_two_arguments() -> None:
    summary = task_summary("uia.act", {"window": "Notepad", "control": "Save", "third": "ignored"})

    assert summary == "uia.act window=Notepad control=Save"


def test_an_unwritable_trail_degrades_once_and_never_raises(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "blocked"
    blocker.write_text("not a directory", encoding="utf-8")
    log = AuditLog(blocker / AUDIT_FILE_NAME)

    with caplog.at_level(logging.WARNING, logger="allice_core.control.audit"):
        first = log.append(AuditRecord(task_id="t", tool="uia.click", decision="allow"))
        second = log.append(AuditRecord(task_id="t", tool="uia.click", decision="allow"))

    assert (first, second) == (False, False)
    warnings = [record for record in caplog.records if record.name == "allice_core.control.audit"]
    assert len(warnings) == 1
    assert "continue without an audit row" in warnings[0].getMessage()


def test_a_plain_mapping_is_written_as_is(tmp_path: Path) -> None:
    path = tmp_path / AUDIT_FILE_NAME
    log = AuditLog(path)

    assert log.append({"taskId": "t", "tool": "x", "decision": "allow"}) is True

    assert _lines(path) == [{"taskId": "t", "tool": "x", "decision": "allow"}]


def test_redact_text_masks_an_inline_credential_and_clips() -> None:
    text = redact_text(f"PermissionError: password=hunter2 token: abc123 {'z' * 500}")

    assert "hunter2" not in text
    assert "abc123" not in text
    assert len(text) <= MAX_ARG_CHARS
    assert MASKED in text


async def test_the_append_is_safe_from_another_thread_while_the_loop_runs(tmp_path: Path) -> None:
    """The sidecar appends from the loop and from ``to_thread`` work; the lock makes that OK."""
    path = tmp_path / AUDIT_FILE_NAME
    log = AuditLog(path)

    await asyncio.to_thread(
        log.append, AuditRecord(task_id="t", tool="uia.click", decision="allow")
    )
    await asyncio.sleep(0)
    log.append(AuditRecord(task_id="t", tool="uia.click", decision="denied"))

    assert [row["decision"] for row in _lines(path)] == ["allow", "denied"]
