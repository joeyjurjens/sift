"""Boosts on the hosted engines, which have no formula for a score.

Both only tell apart the documents that match a filter. The factors of
several conditions multiply, so every combination of conditions a document
can meet gets a filter and a weight of its own. That doubles with each
condition, which is why there's a limit to them.
"""

import math
from collections.abc import Callable, Iterable, Iterator, Mapping
from itertools import combinations
from typing import TYPE_CHECKING

from python_sift.exceptions import UnsupportedFeature
from python_sift.query.nodes import Compare, Comparison, Node
from python_sift.query.ranking import MAX_MULTIPLIER, AnyBoost, by_condition
from python_sift.query.sorting import SCORE

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec

MAX_CONDITIONS = 5
"""32 combinations. On 200,000 documents they add some 15 ms to a search on
Meilisearch, and 75 ms on Typesense."""


def ordering(spec: "SearchSpec") -> tuple[AnyBoost, ...]:
    """The boosts that order the results: none when fields alone do."""
    if spec.sort and all(item.field != SCORE for item in spec.sort):
        return ()
    return spec.boosts


def factors(
    boosts: Iterable[AnyBoost], compile: Callable[[Node], str]
) -> dict[str, float]:
    """What each condition, as a filter, multiplies the score by."""
    found: dict[str, float] = {}
    for boost in by_condition(boosts):
        condition = boost.condition
        try:
            clause = compile(condition)
        except UnsupportedFeature:
            if isinstance(condition, Compare) and condition.op is Comparison.EQ:
                # Only a blank value can't be compared with. Engines don't
                # index those, and boost_exact() makes one of typed
                # punctuation, which mustn't fail the search.
                continue
            raise
        found[clause] = found.get(clause, 1.0) * boost.factor
    return {clause: factor for clause, factor in found.items() if factor != 1}


def combined(factors: Mapping[str, float]) -> Iterator[tuple[tuple[str, ...], float]]:
    """Every set of conditions with the product of its factors, the largest
    sets first and the empty one last."""
    for size in range(len(factors), -1, -1):
        for clauses in combinations(factors, size):
            product = math.prod(factors[clause] for clause in clauses)
            yield clauses, min(product, MAX_MULTIPLIER)
