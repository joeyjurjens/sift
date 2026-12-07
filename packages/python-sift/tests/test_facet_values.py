import asyncio
import re

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.facet_values import value_matches
from python_sift.backends.esfamily.compiler import word_prefix_pattern
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


@pytest.fixture(autouse=True)
def documents():
    indexing.update(PlaceIndex, PLACES)


@pytest.mark.parametrize(
    ("value", "prefix", "expected"),
    [
        ("Adidas", "ad", True),
        ("Under Armour", "arm", True),
        ("Hewlett-Packard", "pack", True),
        ("Underarmour", "arm", False),
        ("Ökologisch", "ök", True),
        ("a.b", "a.", True),
        # Vowel signs and combining accents belong to their words.
        ("हिन्दी पाठ", "पाठ", True),
        ("हिन्दी पाठ", "ठ", False),
        ("nai\u0308ve re\u0301sume\u0301", "re\u0301s", True),
    ],
)
def test_value_matches_word_starts(value, prefix, expected):
    assert value_matches(value, prefix) is expected


def test_word_prefix_pattern_ignores_case_and_escapes():
    pattern = word_prefix_pattern("a.B")
    assert pattern == r"(.*[^a-zA-Z0-9])?[aA]\.[bB].*"
    # Lucene's syntax agrees with Python's for this subset.
    assert re.fullmatch(pattern, "Big A.b store")
    assert not re.fullmatch(pattern, "axb")


def test_facet_values_needs_a_facetable_field():
    with pytest.raises(sift.FieldError):
        PlaceIndex.search().facet_values(PlaceIndex.title, "s")


def test_async_facet_values():
    buckets = asyncio.run(PlaceIndex.search("sea").afacet_values(PlaceIndex.kind, "c"))
    assert [(b.value, b.count) for b in buckets] == [("cottage", 1)]


def test_async_search_expands_user_syntax_without_rewriters():
    results = asyncio.run(PlaceIndex.search(sift.UserQuery("sea -loft")).aexecute())
    assert {hit.id for hit in results} == {"1", "4"}
