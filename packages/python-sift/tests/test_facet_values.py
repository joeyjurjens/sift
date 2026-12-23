import asyncio
import re

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.facet_values import value_matches
from python_sift.backends.elasticsearch import ElasticsearchBackend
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


@pytest.mark.parametrize("response", [{"timed_out": True}, {"_shards": {"failed": 1}}])
def test_partial_facet_responses_are_engine_errors(monkeypatch, response):
    backend = ElasticsearchBackend("test", {})
    monkeypatch.setattr(backend, "search", lambda alias, body: response)
    with pytest.raises(sift.BackendError):
        backend.facet_values(PlaceIndex, PlaceIndex.search().spec, "kind", "c", 1)


def test_uncertain_counts_are_replaced_with_complete_shard_counts(monkeypatch):
    backend = ElasticsearchBackend("test", {})

    def search(alias, body):
        assert body["size"] == 0
        if "composite" in body["aggs"]["facet_kind"]:
            result = {"buckets": [{"key": {"value": "cabin"}, "doc_count": 8}]}
        else:
            result = {
                "values": {
                    "buckets": [{"key": "cabin", "doc_count": 5}],
                    "doc_count_error_upper_bound": 3,
                }
            }
        return {"aggregations": {"facet_kind": result}}

    monkeypatch.setattr(backend, "search", search)
    found = backend.facet_values(PlaceIndex, PlaceIndex.search().spec, "kind", "c", 1)
    assert [(b.value, b.count) for b in found] == [("cabin", 8)]


def test_async_search_expands_user_syntax_without_rewriters():
    results = asyncio.run(PlaceIndex.search(sift.UserQuery("sea -loft")).aexecute())
    assert {hit.id for hit in results} == {"1", "4"}
