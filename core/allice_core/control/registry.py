"""The declarative tool registry: what a control tool is, and how one is invoked.

A tool is *declared*, never discovered: each one names the capabilities it exercises, whether it is
irreversible or merely destructive, and carries a typed callable whose signature **is** the JSON
schema the planner shows the model. That single declaration is what the gate, the audit trail and
the planner all read, so a new tool cannot acquire a permission by forgetting to ask for one — the
gate is asked about ``spec.capabilities``, which only the declaration can set.

``dispatch`` is deliberately the *last* step of the call path and knows nothing about
permissions: the planner asks the gate, writes the decision row, and only then dispatches (node
3.6's ordering). Keeping the two apart is what makes "a denied tool never reaches dispatch"
checkable with a spy instead of an assurance.

Everything here is pure Python. The Windows primitives live in sibling modules and import their
library lazily, so importing the registry never loads COM or a screen-capture DLL.
"""

from __future__ import annotations

import functools
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final, Literal, TypeAlias, TypeVar, cast

from allice_core.control.capabilities import ALL_CAPABILITIES, Capability
from allice_core.control.redact import clip_value, redact_text

__all__ = [
    "DEFAULT_OBSERVATION_CHARS",
    "SPEC_ATTRIBUTE",
    "Observation",
    "ObservationStatus",
    "Registry",
    "ToolSpec",
    "control_tool",
    "spec_of",
]

logger = logging.getLogger(__name__)

ObservationStatus: TypeAlias = Literal["ok", "denied", "timeout", "aborted", "error", "unavailable"]


@dataclass(frozen=True, slots=True)
class Observation:
    """The result of one tool call, in a shape the planner can always read.

    A failure is an ``Observation``, never an exception: the planner has to be able to tell the
    model "that failed, try another way" instead of crashing a task. Two failure *kinds* are carried
    as separate flags because they mean opposite things to the planner, and conflating them once
    ended a live task over a mistyped window name (node 5.1(a)):

    * ``target_missing`` — the locator (a window title, a control name) matched nothing. That is a
      recoverable mistake by the model: the observation goes back to it so it can look again. It is
      **not** evidence that the accessibility tree is unusable.
    * ``tree_unusable`` — a tree that was read and has nothing in it (fewer than three lines, or not
      one named control). That is the signal the grounding policy reads, because there is genuinely
      nothing to click by name.

    They exist here rather than in the UIA module because the planner must branch on them without
    importing it.
    """

    status: ObservationStatus
    summary: str
    detail: str = ""
    data: Mapping[str, object] = field(default_factory=dict)
    tree_unusable: bool = False
    target_missing: bool = False


#: The observation budget a tool gets unless it declares its own. The value is the planner's
#: ``MAX_OBSERVATION_CHARS`` and lives here too because the planner imports this module, not the
#: other way round; ``planner.MAX_OBSERVATION_CHARS`` is defined from it, so the two cannot drift.
DEFAULT_OBSERVATION_CHARS: Final = 500


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One declarable tool: what it is called, what it needs, and what it does.

    ``irreversible`` and ``destructive`` are two flags on purpose (R-011): an irreversible action
    (deleting a file, killing a process, writing the registry) always confirms and cannot be
    switched off, while a destructive-but-reversible one (overwriting a file, sending a message,
    closing a window) honours ``permissions.destructiveAlwaysConfirm``. One flag for both would
    make that switch decorative.

    ``observation_chars`` is the tool's own observation budget (SP-8 node 8.1). It defaults to
    :data:`DEFAULT_OBSERVATION_CHARS` — the planner-wide 500 — and a tool whose *answer is an
    inventory* declares a larger one: ``uia.list_windows`` needs to show a whole desktop, and at 500
    characters the window a task needs was cut out of the list it was given (measured, GR-035).

    ``callable`` is the *wrapped* function: :func:`control_tool` builds it with
    :func:`functools.wraps`, so ``inspect.signature`` reports the original's parameters and the
    planner's schema generation sees ``{window, control}`` rather than ``(*args, **kwargs)``.
    """

    name: str
    description: str
    capabilities: frozenset[Capability]
    callable: Callable[..., object]
    irreversible: bool = False
    destructive: bool = False
    observation_chars: int = DEFAULT_OBSERVATION_CHARS


#: Attribute the decorator stores its :class:`ToolSpec` under (read back by :func:`spec_of`).
SPEC_ATTRIBUTE: Final = "__control_spec__"

_F = TypeVar("_F", bound=Callable[..., object])


class Registry:
    """The tools a planner may call, in declaration order.

    Order is part of the contract: node 3.6 registers one agent tool per spec in this order, and a
    test pins it so a dict rewrite or a sort cannot reorder the model's tool list silently.

    No gate is configured here (node 1.3's acceptance covers exactly that state): the confirmation
    policy runs *before* dispatch, and this class stays a plain, auditable executor.
    """

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> ToolSpec:
        """Add one tool; an unknown capability or a duplicate name is a programming error.

        Raises:
            ValueError: the spec carries a capability outside :data:`Capability`, or its name is
                already registered. Both are import-time bugs in the declaring module, so they are
                raised where they happen rather than at the first call.
        """
        unknown = sorted(spec.capabilities - ALL_CAPABILITIES)
        if unknown:
            raise ValueError(
                f"tool {spec.name!r} declares unknown capabilities {unknown}; "
                "see allice_core.control.capabilities.Capability"
            )
        if not spec.capabilities:
            raise ValueError(f"tool {spec.name!r} declares no capabilities; the gate needs one")
        if spec.name in self._specs:
            raise ValueError(f"a tool named {spec.name!r} is already registered")
        self._specs[spec.name] = spec
        return spec

    def register_tools(self, specs: Iterable[ToolSpec]) -> None:
        """Register several specs in the order given."""
        for spec in specs:
            self.register(spec)

    def get(self, name: str) -> ToolSpec | None:
        """The spec named ``name``, or ``None``."""
        return self._specs.get(name)

    def specs(self) -> tuple[ToolSpec, ...]:
        """Every spec, in declaration order."""
        return tuple(self._specs.values())

    def names(self) -> tuple[str, ...]:
        """Every declared name, in declaration order."""
        return tuple(self._specs)

    def __len__(self) -> int:
        return len(self._specs)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._specs

    async def dispatch(
        self,
        tool: str | ToolSpec,
        args: Mapping[str, object] | None = None,
    ) -> Observation:
        """Run one tool and report what happened. Never raises for a tool's own failure.

        Args:
            tool: A registered name or the spec itself (a caller that already resolved it).
            args: Keyword arguments, as the model supplied them. Named tools fail loudly, so an
                argument the spec does not accept surfaces as an ``error`` observation.

        A tool that returns an :class:`Observation` keeps it (the primitives build their own
        ``timeout``/``aborted``/``unavailable`` results); anything else becomes ``ok`` with the
        value clipped into ``data``. ``TimeoutError`` and every other ``Exception`` become
        ``error`` with a redacted detail.
        """
        spec = self.get(tool) if isinstance(tool, str) else tool
        if spec is None:
            return Observation(
                status="error",
                summary=f"unknown tool {tool}",
                detail=redact_text(f"no tool named {tool} is registered"),
            )
        try:
            result = spec.callable(**dict(args or {}))
            if inspect.isawaitable(result):
                result = await cast(Awaitable[object], result)
        except TimeoutError as exc:
            return Observation(
                status="error",
                summary=f"{spec.name} timed out",
                detail=redact_text(f"TimeoutError: {exc}"),
            )
        except Exception as exc:  # a tool's failure is data, not a crash
            logger.debug("control tool %s failed", spec.name, exc_info=True)
            return Observation(
                status="error",
                summary=f"{spec.name} failed",
                detail=redact_text(f"{type(exc).__name__}: {exc}"),
            )
        if isinstance(result, Observation):
            return result
        return Observation(
            status="ok",
            summary=f"{spec.name} finished",
            data={"result": clip_value(result)},
        )


def control_tool(
    *,
    name: str,
    description: str,
    capabilities: Iterable[Capability | str],
    irreversible: bool = False,
    destructive: bool = False,
    observation_chars: int = DEFAULT_OBSERVATION_CHARS,
) -> Callable[[_F], _F]:
    """Declare a control tool, preserving its signature for the planner's schema.

    The returned decorator wraps the function with :func:`functools.wraps` — ``__wrapped__`` points
    at the undecorated function and ``inspect.signature`` reports its parameters — and stores the
    resulting :class:`ToolSpec` on the wrapper under :data:`SPEC_ATTRIBUTE`. That is exactly the
    form node 3.6 hands to ``agent.tool(...)``, where a ``__wrapped__``-less wrapper would produce
    an empty schema and a model that cannot call the tool.

    Capabilities are validated **when the module is imported**, not on first use: a typo in a tool
    declaration must fail the suite, not reach a user's machine as a bypassed switch.

    Raises:
        ValueError: a capability outside :data:`Capability`, or none at all.
    """

    def decorate(function: _F) -> _F:
        declared: frozenset[Capability] = frozenset(_checked(name, capabilities))
        unknown = sorted(declared - ALL_CAPABILITIES)
        if unknown:
            raise ValueError(f"tool {name!r} declares unknown capabilities {unknown}")
        if not declared:
            raise ValueError(f"tool {name!r} declares no capabilities; the gate needs one")
        if observation_chars <= 0:
            raise ValueError(
                f"tool {name!r} declares observation_chars={observation_chars}; "
                "an observation budget is a positive number of characters"
            )

        @functools.wraps(function)
        def wrapper(*args: object, **kwargs: object) -> object:
            return function(*args, **kwargs)

        spec = ToolSpec(
            name=name,
            description=description,
            capabilities=declared,
            callable=wrapper,
            irreversible=irreversible,
            destructive=destructive,
            observation_chars=observation_chars,
        )
        setattr(wrapper, SPEC_ATTRIBUTE, spec)
        return cast(_F, wrapper)

    return decorate


def spec_of(function: Callable[..., object]) -> ToolSpec | None:
    """The spec :func:`control_tool` stored on ``function``, or ``None`` for a plain function."""
    spec = getattr(function, SPEC_ATTRIBUTE, None)
    return spec if isinstance(spec, ToolSpec) else None


def _checked(name: str, capabilities: Iterable[Capability | str]) -> frozenset[Capability]:
    """Narrow the declared strings to capabilities, rejecting the ones the literal does not name."""
    declared: set[Capability] = set()
    for capability in capabilities:
        if capability not in ALL_CAPABILITIES:
            raise ValueError(f"tool {name!r} declares unknown capability {capability!r}")
        declared.add(capability)
    return frozenset(declared)
