"""The closed vocabulary of capabilities a control tool can require.

Every tool declares the capabilities it exercises (``uia.read``, ``input.send``, ``fs.delete`` …)
and the gate decides from that set, never from the tool's name. The literal is deliberately closed:
a tool that declares ``"uia.write"`` or a typo must fail when the registry loads, not silently
bypass the switch that was supposed to cover it.

The nine names are the ones the gate's policy asks about. ``screen.capture`` is the only capability
with its own switch today (``permissions.screenCapture``); the rest are covered by
``permissions.computerControl`` and are kept separate so a later node can gate one of them without
re-classifying every tool.
"""

from __future__ import annotations

from typing import Final, Literal, TypeAlias, get_args

__all__ = ["ALL_CAPABILITIES", "Capability", "is_capability"]

Capability: TypeAlias = Literal[
    "uia.read",
    "uia.act",
    "input.send",
    "screen.capture",
    "shell.run",
    "fs.read",
    "fs.write",
    "fs.delete",
    "proc.run",
]

#: Every capability, derived from the literal so the two can never disagree.
ALL_CAPABILITIES: Final[frozenset[Capability]] = frozenset(get_args(Capability))


def is_capability(value: str) -> bool:
    """Whether ``value`` is a declared capability (a string outside the literal is not)."""
    return value in ALL_CAPABILITIES
