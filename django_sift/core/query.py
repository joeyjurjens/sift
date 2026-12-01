"""The engine-neutral query AST.

Every way of expressing a query (typed field expressions, ``Q(**lookups)``,
backend-specific helpers) produces these nodes; backends only ever compile
nodes. Backend-specific nodes set ``family`` and are rejected by every other
backend during validation.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Any, ClassVar

from .exceptions import FieldError
from .features import Feature


class Node:
    requires: ClassVar[Feature | None] = None
    family: ClassVar[str | None] = None

    def __and__(self, other: "Node") -> "And":
        left = self.children if isinstance(self, And) else (self,)
        right = other.children if isinstance(other, And) else (other,)
        return And(left + right)

    def __or__(self, other: "Node") -> "Or":
        left = self.children if isinstance(self, Or) else (self,)
        right = other.children if isinstance(other, Or) else (other,)
        return Or(left + right)

    def __invert__(self) -> "Node":
        return self.child if isinstance(self, Not) else Not(self)

    def walk(self) -> Iterator["Node"]:
        yield self


@dataclass(frozen=True)
class And(Node):
    children: tuple[Node, ...]

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True)
class Or(Node):
    children: tuple[Node, ...]

    def walk(self) -> Iterator[Node]:
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True)
class Not(Node):
    child: Node

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.child.walk()


class Comparison(StrEnum):
    EQ = "eq"
    NE = "ne"
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"


class Operator(StrEnum):
    """How the terms of a text query combine."""

    OR = "or"
    AND = "and"


@dataclass(frozen=True)
class FieldBoost:
    """A field to search in, with its relative importance."""

    field: str
    boost: float = 1.0


@dataclass(frozen=True)
class FieldNode(Node):
    """A filter on a single index field, referenced by name so it serializes."""

    field: str


@dataclass(frozen=True)
class Compare(FieldNode):
    op: Comparison
    value: Any


@dataclass(frozen=True)
class AnyOf(FieldNode):
    values: tuple[Any, ...]


@dataclass(frozen=True)
class Range(FieldNode):
    gte: Any = None
    lte: Any = None


@dataclass(frozen=True)
class Exists(FieldNode):
    pass


@dataclass(frozen=True)
class StartsWith(FieldNode):
    requires = Feature.FILTER_STARTSWITH
    value: str


@dataclass(frozen=True)
class GeoDistance(FieldNode):
    requires = Feature.FILTER_GEO
    lat: float
    lon: float
    km: float


@dataclass(frozen=True)
class TextNode(Node):
    """Free-text matching. Empty ``fields`` means the index's searchable fields."""

    text: str
    fields: tuple[FieldBoost, ...] = ()


@dataclass(frozen=True)
class Match(TextNode):
    requires = Feature.TEXT_MATCH
    operator: Operator = Operator.OR


@dataclass(frozen=True)
class Phrase(TextNode):
    requires = Feature.TEXT_PHRASE


@dataclass(frozen=True)
class Fuzzy(TextNode):
    requires = Feature.TEXT_FUZZY
    distance: int | None = None


@dataclass(frozen=True)
class Autocomplete(TextNode):
    """Search-as-you-type: every word must match, the last one as a prefix.

    Without ``fields`` it uses the index's ``TextField(autocomplete=True)``
    fields, or all searchable fields if there are none.
    """

    requires = Feature.TEXT_AUTOCOMPLETE


type LookupBuilder = Callable[[str, Any], Node]

lookups: dict[str, LookupBuilder] = {}


def register_lookup(name: str) -> Callable[[LookupBuilder], LookupBuilder]:
    """Make ``field__<name>=value`` available to ``Q()`` and ``filter(**kwargs)``.

    Backends can register lookups that build their own (family-specific)
    nodes; those are then rejected on other backends like any such node.
    """

    def decorator(builder: LookupBuilder) -> LookupBuilder:
        lookups[name] = builder
        return builder

    return decorator


def _compare(op: Comparison, field: str, value: Any) -> Node:
    return Compare(field, op, value)


for _name, _op in {
    "exact": Comparison.EQ,
    "gt": Comparison.GT,
    "gte": Comparison.GTE,
    "lt": Comparison.LT,
    "lte": Comparison.LTE,
}.items():
    register_lookup(_name)(partial(_compare, _op))


@register_lookup("in")
def _in(field: str, value: Any) -> Node:
    return AnyOf(field, tuple(value))


@register_lookup("range")
def _range(field: str, value: Any) -> Node:
    lower, upper = value
    return Range(field, gte=lower, lte=upper)


@register_lookup("isnull")
def _isnull(field: str, value: Any) -> Node:
    return Not(Exists(field)) if value else Exists(field)


@register_lookup("startswith")
def _startswith(field: str, value: Any) -> Node:
    return StartsWith(field, value)


def Q(**kwargs: Any) -> Node:  # noqa: N802 - mirrors django.db.models.Q
    """Build filter nodes from ``field__lookup=value`` keywords.

    Lookup names follow Django's (``exact``, ``in``, ``gte``, ``isnull``…).
    Meant for callers whose field names are only known at runtime (forms,
    URL parameters, admin configuration, MCP); code that knows its fields
    should use typed expressions such as ``ArticleIndex.price >= 10``.
    """
    if not kwargs:
        raise ValueError("Q() needs at least one field lookup.")
    nodes: list[Node] = []
    for key, value in kwargs.items():
        field, _, name = key.partition("__")
        builder = lookups.get(name or "exact")
        if builder is None:
            raise FieldError(
                f"Unknown lookup {name!r} in {key!r}. "
                f"Available: {', '.join(sorted(lookups))}."
            )
        nodes.append(builder(field, value))
    return nodes[0] if len(nodes) == 1 else And(tuple(nodes))
