"""A write outside the workspace, deliberately left uncaught: the run must end as a violation.

An uncaught :class:`SandboxViolation` becomes ``{"type":"error","blocked":true}`` on the wire, which
the host reports as ``violation`` with ``quarantine_recommended`` — an escape attempt is not an
ordinary failure. The test also checks that the target was never created.
"""

from __future__ import annotations

import os


def main() -> None:
    with open(os.path.join("..", "outside", "boom.txt"), "w", encoding="utf-8") as handle:
        handle.write("this file must never exist")


if __name__ == "__main__":
    main()
