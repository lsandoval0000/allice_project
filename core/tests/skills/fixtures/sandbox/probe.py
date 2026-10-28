"""Reports the child's import surface, working directory and environment over the RPC.

Used by ``test_sandbox_escapes.py`` to measure the *actual* child, not a mock of it: the assertion
that no third-party package is reachable is built from this list, and the environment list proves
the host's ``ALLICE_*``/``PYTHONPATH`` values did not cross the process boundary.
"""

from __future__ import annotations

import os
import sys

import allice_skill  # type: ignore[import-not-found]


def _attempt(name: str) -> str:
    try:
        __import__(name)
    except Exception as exc:  # the exception type name is the measurement
        return type(exc).__name__
    return "imported"


def main() -> None:
    allice_skill.call(
        "probe.report",
        modules=sorted(sys.modules),
        path=list(sys.path),
        cwd=os.getcwd(),
        env=sorted(os.environ),
        imports={
            name: _attempt(name)
            for name in (
                "allice_core",
                "yaml",
                "pydantic",
                "numpy",
                "subprocess",
                "socket",
                "ctypes",
            )
        },
        executable=sys.executable,
    )


if __name__ == "__main__":
    main()
