"""Searching facet values (``Search.facet_values()``) where an engine
can't, or not exactly as sift means it."""

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from python_sift.query.facets import TermsFacet
from python_sift.text.words import words

if TYPE_CHECKING:
    from python_sift.results import Bucket, Results

TEXT_TYPES = frozenset({"text", "keyword"})
"""Field types engines can search facet values of natively."""


@dataclass(frozen=True, kw_only=True)
class ValuePage(TermsFacet):
    """A page of buckets in count order, independent of the page of hits."""

    offset: int
    prefix: str
    wanted: int


def value_matches(value: object, prefix: str) -> bool:
    """Whether a facet value has a word starting with ``prefix`` (ignoring case)."""
    text = str(value).lower()
    prefix = prefix.lower()
    return text.startswith(prefix) or any(
        word.startswith(prefix) for word in words(text)
    )


def count_values(found: "Results[Any]", field: str, prefix: str) -> list["Bucket"]:
    """Count each matching value once per document before taking the top values."""
    from python_sift.query.evaluate import stored_values
    from python_sift.results import Bucket

    counts: Counter[Any] = Counter()
    for hit in found:
        values = set(stored_values(hit.doc._data.get(field)))
        counts.update(value for value in values if value_matches(value, prefix))
    ranked = sorted(counts.items(), key=lambda pair: (-pair[1], str(pair[0])))
    return [Bucket(value, count) for value, count in ranked]
