"""Filters checked in Python, on documents as sift stores them.

The memory backend filters with this, and the features sift runs itself
on every engine check hits' elements with it: which elements of a nested
field matched (``python_sift.query.matching``) and the per-element facet counts
of ``pick_within`` (``python_sift.query.picking``).
"""

import datetime as dt
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from python_sift.backends.base.compiler import Compiler, handles
from python_sift.query.nodes import (
    And,
    AnyOf,
    Compare,
    Comparison,
    DocumentIds,
    Exists,
    GeoBox,
    GeoDistance,
    GeoPolygon,
    Node,
    Not,
    Or,
    Range,
    StartsWith,
    TextNode,
    Within,
)
from python_sift.query.ranking import MAX_MULTIPLIER, AnyBoost, by_condition

type Data = Mapping[str, Any]
type Predicate = Callable[[Data], bool]

ID_KEY = "\x00id"
"""Where a document's id is in the data, so id filters can see it."""

_COMPARATORS: dict[Comparison, Callable[[Any, Any], bool]] = {
    Comparison.EQ: lambda a, b: a == b,
    Comparison.NE: lambda a, b: a != b,
    Comparison.GT: lambda a, b: a > b,
    Comparison.GTE: lambda a, b: a >= b,
    Comparison.LT: lambda a, b: a < b,
    Comparison.LTE: lambda a, b: a <= b,
}


def comparable(value: Any) -> Any:
    """``value``, with a datetime as a moment in UTC. A naive datetime is
    UTC, as on every engine, so it compares with aware ones instead of
    raising, and aware ones in other zones compare by the moment."""
    if not isinstance(value, dt.datetime):
        return value
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def stored_values(value: Any) -> list[Any]:
    """A stored value as a list: a list field's items, a single value, or none."""
    if value is None:
        return []
    return list(value) if isinstance(value, list | tuple) else [value]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi, dlambda = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    # Rounding near antipodes can put the argument just beyond one.
    return 6371.0 * 2 * math.asin(min(math.sqrt(a), 1.0))


def element_test(
    path: str, node: Node, identity: Callable[[Any], Any] | None = None
) -> Predicate:
    """``node`` as a test of one element of the nested field ``path``.

    Elements are stored with their own keys (``color``), while filters name
    sub-fields by their path (``variants.color``).
    """
    test = PredicateCompiler(identity).compile(node)
    prefix = f"{path}."
    return lambda element: test({prefix + key: value for key, value in element.items()})


def condition_factor(boosts: Iterable[AnyBoost]) -> Callable[[Data], float]:
    """What the conditional boosts among ``boosts`` multiply a document's
    score by: the factors of the conditions it matches, multiplied."""
    compiler = PredicateCompiler()
    tests = [
        (compiler.compile(boost.condition), boost.factor)
        for boost in by_condition(boosts)
    ]
    return lambda data: min(
        math.prod(factor for test, factor in tests if test(data)), MAX_MULTIPLIER
    )


class PredicateCompiler(Compiler[Predicate]):
    """Compiles filter nodes to predicates over a stored document."""

    def __init__(self, identity: Callable[[Any], Any] | None = None) -> None:
        self.identity = identity

    def _key(self, value: Any) -> Any:
        if self.identity is not None and isinstance(value, str):
            return self.identity(value)
        return comparable(value)

    @handles(And)
    def and_(self, node: And) -> Predicate:
        parts = [self.compile(child) for child in node.children]
        return lambda data: all(part(data) for part in parts)

    @handles(Or)
    def or_(self, node: Or) -> Predicate:
        parts = [self.compile(child) for child in node.children]
        return lambda data: any(part(data) for part in parts)

    @handles(Not)
    def not_(self, node: Not) -> Predicate:
        inner = self.compile(node.child)
        return lambda data: not inner(data)

    @handles(Within)
    def within(self, node: Within) -> Predicate:
        test = element_test(node.path, node.child, self.identity)
        return lambda data: any(test(element) for element in data.get(node.path) or ())

    @handles(Compare)
    def compare(self, node: Compare) -> Predicate:
        compare = _COMPARATORS[node.op]
        # For multi-valued fields "!=" must hold for every value, the rest for any.
        quantifier = all if node.op is Comparison.NE else any
        key = self._key if node.op in (Comparison.EQ, Comparison.NE) else comparable
        wanted = key(node.value)
        return lambda data: quantifier(
            compare(key(v), wanted) for v in stored_values(data.get(node.field))
        )

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Predicate:
        wanted = {self._key(v) for v in node.values}
        return lambda data: any(
            self._key(v) in wanted for v in stored_values(data.get(node.field))
        )

    @handles(Range)
    def range(self, node: Range) -> Predicate:
        lowest, highest = comparable(node.gte), comparable(node.lte)
        exclusive = comparable(node.lt)

        def matches(value: Any) -> bool:
            return (
                (lowest is None or value >= lowest)
                and (highest is None or value <= highest)
                and (exclusive is None or value < exclusive)
            )

        return lambda data: any(
            matches(comparable(v)) for v in stored_values(data.get(node.field))
        )

    @handles(Exists)
    def exists(self, node: Exists) -> Predicate:
        return lambda data: bool(stored_values(data.get(node.field)))

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Predicate:
        return lambda data: any(
            str(v).startswith(node.value) for v in stored_values(data.get(node.field))
        )

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Predicate:
        def matches(data: Data) -> bool:
            point = data.get(node.field)
            return (
                point is not None
                and haversine_km(point.lat, point.lon, node.lat, node.lon) <= node.km
            )

        return matches

    @handles(GeoBox)
    def geo_box(self, node: GeoBox) -> Predicate:
        def matches(data: Data) -> bool:
            point = data.get(node.field)
            if point is None or not node.bottom <= point.lat <= node.top:
                return False
            if node.left <= node.right:
                return node.left <= point.lon <= node.right
            return point.lon >= node.left or point.lon <= node.right

        return matches

    @handles(GeoPolygon)
    def geo_polygon(self, node: GeoPolygon) -> Predicate:
        def matches(data: Data) -> bool:
            point = data.get(node.field)
            return point is not None and node.contains(point.lat, point.lon)

        return matches

    @handles(DocumentIds)
    def document_ids(self, node: DocumentIds) -> Predicate:
        wanted = set(node.ids)
        return lambda data: data.get(ID_KEY) in wanted

    @handles(TextNode)
    def text(self, node: TextNode) -> Predicate:
        raise TypeError("Text queries belong in search(), not filter().")
