"""Searching facet values (``Search.facet_values()``) where an engine
can't, or not exactly as sift means it."""

from dataclasses import dataclass

from python_sift.query.facets import TermsFacet
from python_sift.text.words import words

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
