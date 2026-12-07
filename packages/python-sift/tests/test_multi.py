import asyncio

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


class GuideIndex(sift.Index):
    title = sift.TextField()
    topic = sift.KeywordField(filterable=True, facetable=True)

    class Meta:
        name = "guides"


GUIDES = [
    {"id": "g1", "title": "Sea kayaking for beginners", "topic": "water"},
    {"id": "g2", "title": "Forest walks", "topic": "land"},
]


@pytest.fixture(autouse=True)
def documents():
    indexing.update(PlaceIndex, PLACES)
    indexing.update(GuideIndex, GUIDES)


def test_hits_from_both_indexes_merged():
    results = sift.MultiSearch(
        (PlaceIndex.search("sea"), GuideIndex.search("sea"))
    ).execute()
    assert {(hit.index, hit.id) for hit in results} == {
        (PlaceIndex, "1"),
        (PlaceIndex, "2"),
        (PlaceIndex, "4"),
        (GuideIndex, "g1"),
    }
    assert results.total == 4
    # Each search's best hit shares the top: one per index, by rank.
    assert {results.hits[0].index, results.hits[1].index} == {PlaceIndex, GuideIndex}
    assert results.hits[0].score >= results.hits[1].score


def test_weights_favour_a_search():
    results = sift.MultiSearch(
        (PlaceIndex.search("sea"), GuideIndex.search("sea")), weights=(1, 3)
    ).execute()
    assert results.hits[0].index is GuideIndex


def test_each_search_keeps_its_filters_and_facets():
    results = sift.MultiSearch(
        (
            PlaceIndex.search("sea").filter(PlaceIndex.kind == "apartment"),
            GuideIndex.search().facet(GuideIndex.topic.terms()),
        )
    ).execute()
    places = [hit.id for hit in results if hit.index is PlaceIndex]
    assert sorted(places) == ["2", "4"]
    topics = {
        b.value: b.count for b in results.parts[1].facets[GuideIndex.topic].buckets
    }
    assert topics == {"water": 1, "land": 1}


def test_multi_searches_page_and_convert_to_json():
    multi = sift.MultiSearch((PlaceIndex.search(), GuideIndex.search()))
    first, second = multi.page(1, size=4).execute(), multi.page(2, size=4).execute()
    seen = [(hit.index, hit.id) for hit in [*first, *second]]
    assert len(seen) == len(set(seen)) == 6
    data = second.to_json({"guides": ["title"], "sift_conformance_places": ["title"]})
    assert data["totals"] == {"sift_conformance_places": 4, "guides": 2}
    assert {hit["index"] for hit in data["hits"]} <= {
        "guides",
        "sift_conformance_places",
    }


def test_async_runs_them_concurrently():
    results = asyncio.run(
        sift.MultiSearch(
            (PlaceIndex.search("cabin"), GuideIndex.search("forest"))
        ).aexecute()
    )
    assert {hit.id for hit in results} == {"3", "g2"}
