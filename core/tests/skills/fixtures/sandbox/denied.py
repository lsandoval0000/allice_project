"""Calls a declared tool the dispatcher refuses, and reports the child-side exception."""

from __future__ import annotations

import allice_skill  # type: ignore[import-not-found]


def main() -> None:
    try:
        allice_skill.call("probe.denied", note="please")
    except allice_skill.SkillCallDenied as exc:
        allice_skill.call("probe.report", denied=exc.reason)
    else:
        allice_skill.call("probe.report", denied=None)


if __name__ == "__main__":
    main()
