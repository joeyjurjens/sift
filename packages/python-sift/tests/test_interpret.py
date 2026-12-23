import asyncio

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.interpret import Bound, QueryFilters
from python_sift.params import Query
from python_sift.testing import PLACES
from python_sift.testing import ConformancePlaceIndex as Place

RULES = QueryFilters(
    {
        "apartments": Place.kind == "apartment",
        "garden": Place.amenities == "garden",
        "garden homes": Place.kind == "cottage",
        "under": Bound(Place.price, "lt"),
        "at most": Bound(Place.price, "lte"),
        "since": Bound(Place.listed, "gte"),
    }
)


@pytest.fixture(params=["memory", "sqlite"])
def places(request, search_backends, tmp_path):
    if request.param == "sqlite":
        search_backends["default"] = {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": f"sqlite:///{tmp_path / 'places.db'}"},
        }
    indexing.update(Place, PLACES)
    return Place.search()


def test_filters_use_the_longest_phrase_and_keep_existing_restrictions(places):
    parsed = RULES.parse("Garden  Homes quiet AT MOST 120")
    assert parsed.text == "quiet"
    assert [m.phrase for m in parsed.matches] == ["Garden  Homes", "AT MOST 120"]
    assert [hit.id for hit in parsed.apply(places).execute()] == ["1"]
    limited = parsed.apply(places.filter(Place.price < 120))
    assert not asyncio.run(limited.aexecute()).total


def test_filters_alone_and_typed_bounds(places):
    parsed = RULES.parse("apartments under 200 since 2026-03-01")
    assert parsed.text == ""
    assert [hit.id for hit in parsed.apply(places).execute()] == ["4"]


def test_query_parameter_preserves_input_and_search_syntax(places):
    class Params(sift.SearchParams):
        q = Query(extract=RULES, syntax=True)

        class Meta:
            index = Place

    raw = 'apartments "sea view"'
    params = Params.parse({"q": raw})
    assert params.values["q"] == raw
    result = params.search().execute()
    assert [hit.id for hit in result] == ["4"]
    assert result.query_text == '"sea view"'
    assert Params.parse({"q": "garden homes"}).search().execute().total == 1


@pytest.mark.parametrize(
    "text",
    [
        '"garden homes"',
        "-apartments",
        "gardeners",
        "garden or apartments",
        "under 1.5",
        "under",
        "under 123456789012345678901",
        "since 2026-02-31",
    ],
)
def test_ambiguous_or_invalid_phrases_stay_text(text):
    parsed = RULES.parse(text)
    assert not parsed.matches and parsed.text == text


def test_duplicate_phrases_and_unfilterable_fields_are_refused():
    with pytest.raises(sift.ConfigurationError, match="Duplicate"):
        QueryFilters({"RED": Place.price < 10, "red ": Place.price > 20})
    with pytest.raises(sift.ConfigurationError, match="filterable"):
        Bound(Place.title, "lt")
