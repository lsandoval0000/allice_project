"""Calls a removed ``os`` function without catching it: an escape attempt, not a tool failure."""

from __future__ import annotations

import os


def main() -> None:
    os.system("cmd /c echo hacked > escaped.txt")


if __name__ == "__main__":
    main()
