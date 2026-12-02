import datetime as dt

import pytest

import sift
from sift import indexing
from sift.params import Cursor, Facet, Page, Range, Sort, Text
from sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


class PlaceSearch(sift.SearchParams):
    q = Text()
    kind = Facet(PlaceIndex.kind, labels={"cabin": "Cabins"})
    amenities = Facet(PlaceIndex.amenities, multi=False, max_selected=2)
    price = Range(PlaceIndex.price)
    listed = Range(PlaceIndex.listed)
    sort = Sort(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "cheapest": ("Cheapest", PlaceIndex.price.asc()),
        }
    )
    page = Page(size=2, size_param="size", max_size=3, max_results=10)

    class Meta:
        index = PlaceIndex


class MultiDict:
    """Shaped like Django's QueryDict or Starlette's QueryParams."""

    def __init__(self, pairs):
        self.pairs = pairs

    def getlist(self, key):
        return [value for name, value in self.pairs if name == key]


@pytest.fixture(autouse=True)
def places():
    indexing.update(PlaceIndex, PLACES)


def ids(parsed):
    return [hit.id for hit in parsed.search().execute()]


def test_values_are_typed_and_applied():
    parsed = PlaceSearch.parse(
        MultiDict(
            [
                ("kind", "apartment"),
                ("kind", "cabin"),
                ("price_min", "100"),
                ("sort", "cheapest"),
            ]
        )
    )
    assert parsed.is_valid
    assert parsed.values["kind"] == ["apartment", "cabin"]
    assert parsed.values["price"] == (100, None)
    assert parsed.values["page"] == sift.params.PageRequest(1, 2)
    assert ids(parsed) == ["4", "2"]


def test_plain_dicts_work_too():
    parsed = PlaceSearch.parse(
        {"listed_max": "2026-02-15", "sort": "cheapest", "size": "3"}
    )
    assert parsed.values["listed"] == (None, dt.date(2026, 2, 15))
    assert ids(parsed) == ["1", "2"]


@pytest.mark.parametrize(
    ("data", "name", "code"),
    [
        ({"q": "x" * 201}, "q", "max_length"),
        ({"amenities": ["wifi", "garden", "fireplace"]}, "amenities", "max_selected"),
        ({"price_min": "cheap"}, "price", "invalid"),
        ({"price_min": "nan"}, "price", "invalid"),
        ({"price_min": "200", "price_max": "100"}, "price", "inverted"),
        ({"sort": "random"}, "sort", "invalid_choice"),
        ({"page": "0"}, "page", "invalid_page"),
        ({"page": "6"}, "page", "too_deep"),
    ],
)
def test_bad_input_is_reported_and_left_out(data, name, code):
    parsed = PlaceSearch.parse(data)
    assert [error.code for error in parsed.errors[name]] == [code]
    parsed.search()  # the rest still searches
    with pytest.raises(sift.InvalidParams):
        PlaceSearch.parse(data, strict=True)


def test_page_size_is_capped():
    assert PlaceSearch.parse({"size": "1000"}).values["page"].size == 3


def test_facets_come_back_labelled():
    parsed = PlaceSearch.parse({"kind": "cabin"})
    data = parsed.to_json(parsed.search().execute(), fields=["title"])
    assert [hit["document"] for hit in data["hits"]] == [{"title": "Forest cabin"}]
    kinds = {item["value"]: item for item in data["facets"]["kind"]}
    assert kinds["cabin"] == {
        "value": "cabin",
        "label": "Cabins",
        "count": 1,
        "selected": True,
    }
    assert kinds["apartment"]["count"] == 2
    assert data["errors"] == {}


def test_cursor_pages():
    class Feed(sift.SearchParams):
        sort = Sort({"price": ("Price", PlaceIndex.price.asc())})
        cursor = Cursor(size=3)

        class Meta:
            index = PlaceIndex

    first = Feed.parse({}).search().execute()
    following = Feed.parse({"cursor": first.next_cursor}).search().execute()
    assert [hit.id for hit in following] == ["2"]
    with pytest.raises(sift.ParamError):
        Feed.parse({"cursor": "garbage"}).search()


def test_openapi_parameters():
    specs = {spec["name"]: spec for spec in PlaceSearch.openapi()}
    assert specs["q"]["schema"] == {"type": "string", "maxLength": 200}
    assert specs["kind"]["schema"]["type"] == "array" and specs["kind"]["explode"]
    assert specs["price_min"]["schema"] == {"type": "integer"}
    assert specs["listed_max"]["schema"] == {"type": "string", "format": "date"}
    assert specs["sort"]["schema"]["enum"] == ["relevance", "cheapest"]
    assert specs["size"]["schema"]["maximum"] == 3


def test_generated_from_an_index():
    generated = sift.SearchParams.for_index(PlaceIndex, page=Page())
    # price and listed are facets as well, so their ranges get their own names.
    assert set(generated.params) == {
        "q",
        "kind",
        "amenities",
        "price",
        "listed",
        "price_range",
        "listed_range",
        "sort",
        "page",
    }
    parsed = generated.parse({"kind": "cabin", "sort": "-price"})
    assert ids(parsed) == ["3"]


def test_conflicting_keys_are_refused():
    with pytest.raises(TypeError, match="price_min"):

        class Broken(sift.SearchParams):
            price = Range(PlaceIndex.price)
            price_min = Text()
