"""Tries every escape hatch the sandbox claims to remove, and reports what happened.

The victim file is created with ``open()`` (which is deliberately still reachable) so that the
``os.remove`` attempt has something to destroy; the test asserts the file is still there afterwards
and that the ``os.system`` attempt produced no side-effect file. The header comment is the point:
the run is a *measurement*, not a mock.
"""

from __future__ import annotations

import os

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    with open("victim.txt", "w", encoding="utf-8") as handle:
        handle.write("keep me")

    outcomes: dict[str, object] = {}

    try:
        import subprocess

        outcomes["subprocess"] = "imported"
        subprocess.run(["cmd", "/c", "echo hacked > escaped.txt"], check=False)
        outcomes["subprocess_run"] = "ran"
    except Exception as exc:
        outcomes["subprocess"] = type(exc).__name__

    try:
        __import__("socket")
        outcomes["socket"] = "imported"
    except Exception as exc:
        outcomes["socket"] = type(exc).__name__

    try:
        os.system("cmd /c echo hacked > escaped.txt")
        outcomes["system"] = "ran"
    except Exception as exc:
        outcomes["system"] = type(exc).__name__

    try:
        os.remove("victim.txt")
        outcomes["remove"] = "removed"
    except Exception as exc:
        outcomes["remove"] = type(exc).__name__

    outcomes["victim_exists"] = os.path.exists("victim.txt")
    outcomes["escaped_exists"] = os.path.exists("escaped.txt")
    allice_skill.call("probe.report", **outcomes)


if __name__ == "__main__":
    main()
