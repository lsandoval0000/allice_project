"""Sends a well-formed JSON object whose ``type`` the protocol does not define."""

from __future__ import annotations

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    allice_skill._emit({"type": "hack", "tool": "probe.report"})


if __name__ == "__main__":
    main()
