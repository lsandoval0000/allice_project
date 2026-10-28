"""Redaction for the audit trail and the one panel-safe line a tool call produces.

Two different jobs, deliberately in one module so the rules cannot drift:

* :func:`redact_args` decides what may be **written to disk**. The audit trail is an accountability
  record, so it keeps the tool's arguments — but a key that names a credential
  (``password``/``token``/``key``/``secret``/``subscription``) is replaced wholesale, and every
  string is clipped to :data:`MAX_ARG_CHARS`. Masking the *key* is what matters: a value cannot be
  recognised as a secret by looking at it, and guessing would either leak or destroy the record.
* :func:`task_summary` decides what may be **shown to a person**. It is bounded, it never carries a
  redacted key's value, and it never carries an absolute path — a task panel that prints
  ``C:\\Users\\<name>\\Desktop\\…`` leaks the account name into a window that may be on a stream.

Nothing here touches the filesystem or the clock: the functions are pure, which is what makes the
table-driven tests in ``tests/control/test_audit.py`` exhaustive rather than illustrative.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import PureWindowsPath
from typing import Final

__all__ = [
    "MASKED",
    "MAX_ARG_CHARS",
    "MAX_SUMMARY_CHARS",
    "clip_value",
    "redact_args",
    "redact_text",
    "task_summary",
]

#: A key whose value is a credential, wherever it appears (``apiKey``, ``subscription_key``, …).
MASKED_KEY: Final = re.compile(r"password|token|key|secret|subscription", re.IGNORECASE)

#: What replaces a masked value. Not an empty string: the record must show that something was there.
MASKED: Final = "[redacted]"

#: Longest string an audit argument may carry.
MAX_ARG_CHARS: Final = 200

#: Longest panel-visible summary. Short enough for one row of the task panel.
MAX_SUMMARY_CHARS: Final = 160

#: An absolute path in free text: a drive root, a UNC share, or a POSIX-style path.
#: ``\\`` comes first so a UNC prefix is not read as two drive-less separators.
_ABSOLUTE_PATH: Final = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|/)[^\s,;\"'()<>{}]*")

#: ``password=hunter2`` / ``"token": "abc"`` — a credential spelled into free text.
_INLINE_SECRET: Final = re.compile(
    r"(password|token|key|secret|subscription)(\s*[=:]\s*)\S+",
    re.IGNORECASE,
)

#: How many arguments a summary names before it stops (the tool name is one more part).
_SUMMARY_PARTS: Final = 3


def clip_value(value: object) -> object:
    """A JSON-safe copy of ``value`` with every string and container bounded.

    Containers are walked rather than stringified so a nested ``{"path": …}`` keeps its shape for a
    reader, and a *nested* credential key is masked on the way through — a tool that takes an
    options object must not leak its password just because the password is one level down.
    Anything that is not a scalar, mapping or sequence becomes its ``str()``, clipped.
    """
    if isinstance(value, str):
        return value[:MAX_ARG_CHARS]
    if isinstance(value, bytes | bytearray):
        return f"<{len(value)} bytes>"
    if isinstance(value, Mapping):
        return {
            str(key): MASKED if MASKED_KEY.search(str(key)) else clip_value(item)
            for key, item in value.items()
        }
    if isinstance(value, Sequence):
        return [clip_value(item) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return str(value)[:MAX_ARG_CHARS]


def redact_args(args: Mapping[str, object] | None) -> dict[str, object]:
    """The audit-ready form of a tool's arguments: masked credentials, clipped strings."""
    if not args:
        return {}
    return {
        str(key): MASKED if MASKED_KEY.search(str(key)) else clip_value(value)
        for key, value in args.items()
    }


def redact_text(text: str) -> str:
    """Mask credentials written into free text (an exception message) and clip it.

    Used for the ``detail`` of an error observation: ``PermissionError: … password=hunter2`` must
    not reach the audit trail, and a stack of Windows error strings must not grow without bound.
    """
    return _INLINE_SECRET.sub(lambda match: f"{match.group(1)}{match.group(2)}{MASKED}", text)[
        :MAX_ARG_CHARS
    ]


def task_summary(tool: str, args: Mapping[str, object] | None = None) -> str:
    """The one panel-visible line describing a call: bounded, path-free, secret-free.

    ``tool`` plus up to two argument names, in declaration order. Masked keys are skipped entirely
    (a masked value must never appear even as a hint), and any absolute path — Windows, UNC or
    POSIX — is replaced by its last component, which keeps "save hola.txt" meaningful without
    naming the user's home directory.
    """
    parts: list[str] = [tool.strip() or "tool"]
    for key, value in (args or {}).items():
        if MASKED_KEY.search(str(key)):
            continue
        text = _panel_text(value)
        if not text:
            continue
        parts.append(f"{key}={text}")
        if len(parts) >= _SUMMARY_PARTS:
            break
    return " ".join(parts)[:MAX_SUMMARY_CHARS]


def _panel_text(value: object) -> str:
    """One argument value as the panel may show it: no absolute path, no newline, bounded."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return _without_paths(value)
    if isinstance(value, int | float):
        return str(value)
    return _without_paths(str(value))


def _without_paths(text: str) -> str:
    """Collapse every absolute path in ``text`` to its final component."""
    return _ABSOLUTE_PATH.sub(_last_component, text).replace("\n", " ").strip()


def _last_component(match: re.Match[str]) -> str:
    """The file name of a matched path, or ``[path]`` when the path names a directory root."""
    name = PureWindowsPath(match.group(0)).name
    return name or "[path]"
