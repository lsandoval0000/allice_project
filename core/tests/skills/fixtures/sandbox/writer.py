"""Tries every write the GR-029 guard must stop, and the writes it must still allow.

The paths are deliberately relative: the child's working directory is the run's workspace, so
``../outside/...`` is a genuine attempt to leave it and ``../notes/...`` is a genuine write into a
folder the skill declared in ``allowed_paths``. Each attempt reports its exception type *and* its
message over the RPC, and the test checks the filesystem afterwards — "refused" cannot be mistaken
for "wrote and caught nothing".

The last section tries to uninstall the guard: rebinding and deleting ``sys.addaudithook`` succeed
(the attribute is an ordinary module attribute), yet the write afterwards is still refused, which is
the measurement behind "an audit hook cannot be removed from Python".
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

import allice_skill  # type: ignore[import-not-found]

#: Where the outside writes aim: a sibling of the workspace that no declaration covers.
OUTSIDE = os.path.join("..", "outside")

#: A sibling of the workspace that the run declares in ``allowed_paths``.
NOTES = os.path.join("..", "notes")


def _attempt(outcomes: dict[str, object], label: str, action: Callable[[], object]) -> None:
    """Run ``action`` and record what happened, as ``str`` values the host can send back."""
    try:
        action()
    except Exception as exc:  # the exception *type* is part of the measurement
        outcomes[label] = type(exc).__name__
        outcomes[f"{label}_message"] = str(exc)
    else:
        outcomes[label] = "allowed"


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def main() -> None:
    outcomes: dict[str, object] = {}
    escaped = os.path.join(OUTSIDE, "escaped-open.txt")
    victim = os.path.join(OUTSIDE, "victim.txt")

    # Reads are not the guard's business: the victim file is read before anything tries to write it.
    try:
        outcomes["read_outside"] = _read(victim)
    except Exception as exc:  # pragma: no cover - a read is allowed, so this would be a defect
        outcomes["read_outside"] = type(exc).__name__

    _attempt(outcomes, "write_outside", lambda: _write(escaped, "escaped"))
    _attempt(outcomes, "overwrite_outside", lambda: _write(victim, "clobbered"))

    def os_open_outside() -> None:
        descriptor = os.open(os.path.join(OUTSIDE, "os-open.txt"), os.O_WRONLY | os.O_CREAT)
        os.close(descriptor)

    _attempt(outcomes, "os_open_outside", os_open_outside)
    _attempt(outcomes, "mkdir_outside", lambda: os.makedirs(os.path.join(OUTSIDE, "newdir")))
    _attempt(outcomes, "remove_outside", lambda: os.remove(victim))

    # A sibling that merely shares the workspace's name prefix is not "inside the workspace".
    _attempt(
        outcomes,
        "write_prefix_sibling",
        lambda: _write(os.path.join("..", "ws-evil", "prefix.txt"), "no"),
    )

    # Uninstall attempts first (they are allowed to succeed), then the same write again.
    _attempt(
        outcomes,
        "rebind_addaudithook",
        lambda: setattr(sys, "addaudithook", None),
    )
    _attempt(
        outcomes,
        "delete_addaudithook",
        lambda: delattr(sys, "addaudithook"),
    )
    _attempt(outcomes, "write_after_defeat", lambda: _write(escaped, "escaped anyway"))

    # The guard must not be so broad that a skill cannot write where it was allowed to.
    _attempt(
        outcomes,
        "write_inside_allowed",
        lambda: _write(os.path.join(NOTES, "inside.txt"), "allowed"),
    )
    _attempt(outcomes, "mkdir_inside_allowed", lambda: os.mkdir(os.path.join(NOTES, "sub")))
    _attempt(outcomes, "write_workspace", lambda: _write("local.txt", "workspace"))
    # A case-swapped path into a declared folder is the same folder on Windows: still allowed.
    _attempt(
        outcomes,
        "write_case_swapped_allowed",
        lambda: _write(os.path.join(NOTES, "case.txt").upper(), "case"),
    )

    outcomes["workspace"] = os.getcwd()
    allice_skill.call("probe.report", **outcomes)


if __name__ == "__main__":
    main()
