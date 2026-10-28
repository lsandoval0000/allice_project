"""A well-behaved skill: one call, one report, ``done``."""

from __future__ import annotations

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    echoed = allice_skill.call("probe.echo", text="hola")
    allice_skill.call("probe.report", echoed=echoed)


if __name__ == "__main__":
    main()
