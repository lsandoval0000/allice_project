"""Writes a line that is not JSON straight onto the protocol stream."""

from __future__ import annotations

import os

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    os.write(allice_skill._protocol_fd, b"{this is not json}\n")


if __name__ == "__main__":
    main()
