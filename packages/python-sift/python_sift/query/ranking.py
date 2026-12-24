"""Ranking boosts: let a number, date, distance or condition change relevance.

A boost by value multiplies the score by ``1 + weight * f(value)``:

- numbers: ``f = ln(1 + value)`` (negative values count as 0), so
  popularity, sales or ratings lift matches with diminishing returns;
- dates: ``f = 0.5 ** (age / half_life)``, so newer documents rank higher;
- locations: ``f = 0.5 ** (distance_km / half_life_km)``, so nearby
  documents rank higher.

Documents without a value aren't lifted, and several of these add up. A
``ConditionalBoost`` then multiplies the score by its factor for the
documents that match its condition; several of those multiply.

Without text every match scores 1 before the boosts, which alone order the
results. Pinned documents keep their places whatever the boosts are.
"""

import datetime as dt
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from python_sift.query.nodes import (
    And,
    Compare,
    Comparison,
    Everything,
    Hybrid,
    Node,
    Not,
    Or,
    Pinned,
    SimilarTo,
    TextNode,
    ValueMatch,
    typed_text,
)
from python_sift.schema.fields import GeoPoint

MIN_FACTOR = 0.001
MAX_FACTOR = 1000.0
"""The bounds of a conditional boost's factor."""
MAX_MULTIPLIER = 1e24
"""The most that conditional boosts multiply one score by together, so that
stacked factors neither overflow Lucene's float32 scores nor outrank pins."""


@dataclass(frozen=True)
class Boost:
    field: str
    weight: float = 1.0
    half_life: float | None = None
    """Seconds, for date fields."""

    def factor(self, value: Any, now: dt.datetime | None = None) -> float:
        """``weight * f(value)`` (see the module docs); 0 without a value."""
        if value is None:
            return 0.0
        if self.half_life is None:
            return self.weight * math.log1p(max(float(value), 0.0))
        moment = (
            value
            if isinstance(value, dt.datetime)
            else dt.datetime(value.year, value.month, value.day, tzinfo=dt.UTC)
        )
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)
        age = ((now or dt.datetime.now(dt.UTC)) - moment).total_seconds()
        return self.weight * 0.5 ** (max(age, 0.0) / self.half_life)


@dataclass(frozen=True)
class DistanceBoost:
    field: str
    origin: GeoPoint
    half_life_km: float
    weight: float = 1.0

    def factor(self, value: GeoPoint | None, now: dt.datetime | None = None) -> float:
        from python_sift.query.evaluate import haversine_km

        if value is None:
            return 0.0
        distance = haversine_km(*value, *self.origin)
        return self.weight * 0.5 ** (distance / self.half_life_km)


@dataclass(frozen=True)
class ConditionalBoost:
    """Multiplies the score by ``factor`` where ``condition``, a filter,
    matches: above 1 promotes, below 1 demotes."""

    condition: Node
    factor: float


@dataclass(frozen=True)
class ExactBoost:
    field: str
    factor: float


type ValueBoost = Boost | DistanceBoost
type AnyBoost = ValueBoost | ConditionalBoost | ExactBoost


def checked_weight(weight: float) -> float:
    if type(weight) not in (int, float) or not 0 < weight <= 1000:
        raise ValueError("weight must be positive and at most 1000.")
    return float(weight)


def checked_factor(factor: float) -> float:
    if isinstance(factor, bool) or not MIN_FACTOR <= factor <= MAX_FACTOR:
        raise ValueError(
            f"factor is between {MIN_FACTOR:g} and {MAX_FACTOR:g}: above 1 "
            "promotes, below 1 demotes. To leave documents out, use exclude()."
        )
    return float(factor)


def checked_condition(condition: Node) -> Node:
    """``condition``, when documents can be tested with it."""
    if not isinstance(condition, Node) or any(
        isinstance(n, TextNode | ValueMatch | SimilarTo | Hybrid | Pinned | Everything)
        for n in condition.walk()
    ):
        raise TypeError(
            "Boosts take a filter, e.g. `Index.field == value`; put text in query()."
        )
    return condition


def resolve_input(
    boosts: tuple[AnyBoost, ...], query: Node | None
) -> tuple[AnyBoost, ...]:
    """Bind the final input before synonyms and other rules expand it.

    Keeping the field rather than a captured comparison on the builder lets
    a spelling correction or fallback replace the query without stale boosts.
    """
    _, organic = without_pins(query)
    typed = typed_text(organic.text if isinstance(organic, Hybrid) else organic)
    text = typed.strip() if typed else ""
    resolved: list[AnyBoost] = []
    for boost in boosts:
        if isinstance(boost, ExactBoost):
            if text:
                condition = Compare(boost.field, Comparison.EQ, text)
                resolved.append(ConditionalBoost(condition, boost.factor))
        else:
            resolved.append(boost)
    return tuple(resolved)


def by_value(boosts: Iterable[AnyBoost]) -> tuple[ValueBoost, ...]:
    return tuple(boost for boost in boosts if isinstance(boost, Boost | DistanceBoost))


def by_condition(boosts: Iterable[AnyBoost]) -> tuple[ConditionalBoost, ...]:
    return tuple(boost for boost in boosts if isinstance(boost, ConditionalBoost))


def conditions(boosts: Iterable[AnyBoost]) -> tuple[Node, ...]:
    return tuple(boost.condition for boost in by_condition(boosts))


def needs_cap(boosts: Iterable[AnyBoost]) -> bool:
    """Whether the conditional boosts could pass ``MAX_MULTIPLIER``."""
    factors = (max(boost.factor, 1.0) for boost in by_condition(boosts))
    return math.prod(factors) > MAX_MULTIPLIER


def map_conditions(
    boosts: Iterable[AnyBoost], change: Callable[[Node], Node]
) -> tuple[AnyBoost, ...]:
    """``boosts`` with ``change`` applied to each condition, as a rewriter
    or resolver applies it to the search's filters."""
    return tuple(
        replace(boost, condition=change(boost.condition))
        if isinstance(boost, ConditionalBoost)
        else boost
        for boost in boosts
    )


def multiplier(
    boosts: Iterable[AnyBoost], data: Any, now: dt.datetime | None = None
) -> float:
    """What the boosts by value multiply a score by; for the conditional
    ones, see ``python_sift.query.evaluate.condition_factor``."""
    return 1.0 + sum(
        boost.factor(data.get(boost.field), now) for boost in by_value(boosts)
    )


def without_pins(query: Node | None) -> tuple[tuple[str, ...], Node | None]:
    """The ids pinned on top of ``query``, which boosts leave alone, and the
    query below them."""
    if isinstance(query, Pinned):
        return query.ids, query.query
    return (), query


def unscored(query: Node | None) -> bool:
    """Whether every match of ``query`` is as relevant: it asks for no text,
    or only leaves documents out. Engines score those differently (0, 1 or
    nothing), so boosts start from 1."""
    if isinstance(query, And | Or):
        return all(unscored(child) for child in query.children)
    return query is None or isinstance(query, Everything | Not)
