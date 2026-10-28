"""Skills: a folder of ``SKILL.md`` files, a confirm-first trust ladder, and a sandboxed runner.

Import surface for the rest of the sidecar. The dependency graph stays acyclic::

    app.py / agent.py  →  skills.library  →  skills.loader  →  skills.trust  →  memory.db
                                          →  skills.trust   →  allice_core.config
                                          →  allice_core.paths

The runner (branch 2) is the only module that reaches into :mod:`allice_core.control`; the loader
and the ladder are pure Python plus the store, so the settings window can list skills without
importing a Windows automation library.
"""

from __future__ import annotations

from allice_core.skills.loader import SKILL_FILE_NAME, Skill, SkillError, scan
from allice_core.skills.trust import (
    ALLOWED_TRANSITIONS,
    TRUST_LEVELS,
    InvalidTrustTransition,
    RunPermission,
    TrustLevel,
    TrustRecord,
    TrustStore,
    UnknownSkill,
    is_trust_level,
    permission_for,
    silent_run,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "SKILL_FILE_NAME",
    "TRUST_LEVELS",
    "InvalidTrustTransition",
    "RunPermission",
    "Skill",
    "SkillError",
    "TrustLevel",
    "TrustRecord",
    "TrustStore",
    "UnknownSkill",
    "is_trust_level",
    "permission_for",
    "scan",
    "silent_run",
]
