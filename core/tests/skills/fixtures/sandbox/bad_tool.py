"""Asks for a tool the caller did not declare (the protocol violation the accept line names)."""

from __future__ import annotations

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    allice_skill.call("evil.tool", path="somewhere")


if __name__ == "__main__":
    main()
