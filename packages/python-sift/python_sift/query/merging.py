"""Facet counts over parts of the results that share no documents."""

from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from python_sift.query.facets import Facet, HistogramFacet, TermsFacet
from python_sift.results import Bucket, FacetResult, Stats

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend


def merged(
    backend: "BaseBackend", facet: Facet, parts: Sequence[FacetResult]
) -> FacetResult:
    """One facet counted over parts of the results."""
    counts: Counter[Any] = Counter()
    chosen: set[Any] = set()
    labels = (
        {backend.bucket_identity(value): value for value in facet.selected}
        if isinstance(facet, TermsFacet)
        else {}
    )
    for bucket in (bucket for part in parts for bucket in part.buckets):
        value = bucket.value
        if isinstance(facet, TermsFacet):
            value = labels.setdefault(backend.bucket_identity(value), value)
        counts[value] += bucket.count
        if bucket.selected:
            chosen.add(value)
    values = list(counts)
    if isinstance(facet, TermsFacet):
        values.sort(key=lambda value: (-counts[value], str(value)))
        values = list(dict.fromkeys((*values[: facet.size], *facet.selected)))
        chosen.update(facet.selected)
    elif isinstance(facet, HistogramFacet):
        values.sort()
    bounds = [part.stats for part in parts if part.stats is not None]
    lows = [stats.min for stats in bounds if stats.min is not None]
    highs = [stats.max for stats in bounds if stats.max is not None]
    limits = [part.bucket_limit for part in parts if part.bucket_limit is not None]
    return FacetResult(
        facet.field,
        tuple(Bucket(value, counts[value], value in chosen) for value in values),
        Stats(min(lows, default=None), max(highs, default=None)) if bounds else None,
        min(limits, default=None),
    )
