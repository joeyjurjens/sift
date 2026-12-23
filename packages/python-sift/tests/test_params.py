import datetime as dt

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.exceptions import ConfigurationError
from python_sift.params import (
    Band,
    Buckets,
    Cursor,
    DateRange,
    Facet,
    Page,
    Query,
    Range,
    Sort,
)
from python_sift.testing import (
    PLACES,
    PRODUCTS,
    ConformancePlaceIndex,
    ConformanceProductIndex,
)

PlaceIndex = ConformancePlaceIndex


class PlaceSearch(sift.SearchParams):
    q = Query()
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


def test_text_from_a_search_box_matches_its_last_word_as_a_prefix():
    assert ids(PlaceSearch.parse({"q": "cott"})) == ["1"]

    class WholeWords(sift.SearchParams):
        q = Query(prefix_last=False)

        class Meta:
            index = PlaceIndex

    assert ids(WholeWords.parse({"q": "cott"})) == []


@pytest.mark.parametrize("syntax", [False, True])
def test_search_box_waits_for_a_long_enough_prefix(syntax):
    class Typed(sift.SearchParams):
        q = Query(min_prefix_length=3, syntax=syntax)

        class Meta:
            index = PlaceIndex

    assert ids(Typed.parse({"q": "co"})) == []
    assert ids(Typed.parse({"q": "cot"})) == ["1"]
    with pytest.raises(ConfigurationError, match="min_prefix_length"):
        Query(min_prefix_length=0)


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


@pytest.fixture
def signed():
    from python_sift.query import cursor

    cursor.set_secret("test-secret")
    yield
    cursor.set_secret(None)


class Feed(sift.SearchParams):
    sort = Sort({"price": ("Price", PlaceIndex.price.asc())})
    cursor = Cursor(size=3)

    class Meta:
        index = PlaceIndex


def test_cursor_pages(signed):
    first = Feed.parse({}).search().execute()
    following = Feed.parse({"cursor": first.next_cursor}).search().execute()
    assert [hit.id for hit in following] == ["2"]


def test_json_carries_the_cursor_for_the_next_page(signed):
    parsed = Feed.parse({})
    data = parsed.to_json(parsed.search().execute(), fields=None)
    following = Feed.parse({"cursor": data["next_cursor"]}).search().execute()
    assert [hit.id for hit in following] == ["2"]


def test_a_malformed_cursor_is_an_invalid_param_not_a_failing_search(signed):
    with pytest.raises(sift.InvalidParams) as raised:
        Feed.parse({"cursor": "garbage"}, strict=True)
    assert raised.value.errors["cursor"][0].code == "invalid_cursor"
    lenient = Feed.parse({"cursor": "garbage"})
    assert "cursor" in lenient.errors
    assert [hit.id for hit in lenient.search().execute()] == ["3", "1", "4"]


def test_cursor_params_refuse_to_work_without_a_secret():
    with pytest.raises(ConfigurationError, match="set_secret"):
        Feed.parse({}).search()
    with pytest.raises(ConfigurationError, match="set_secret"):
        Feed.parse({"cursor": "anything"})


def test_parameters_describe_themselves_for_openapi():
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
    with pytest.raises(ConfigurationError, match="price_min"):

        class Broken(sift.SearchParams):
            price = Range(PlaceIndex.price)
            price_min = Query()


@pytest.mark.parametrize(
    "data",
    [
        {"price_min": "9" * 30},  # beyond 64-bit integers
        {"price_min": "1" + "0" * 70},
        {"kind": "x" * 2000},
    ],
)
def test_values_engines_cant_store_are_refused(data):
    parsed = PlaceSearch.parse(data)
    assert parsed.errors
    parsed.search().execute()


def test_decimals_of_absurd_magnitude_are_refused():
    field = sift.DecimalField()
    assert field.parse("12.50") == __import__("decimal").Decimal("12.50")
    with pytest.raises(ValueError):
        field.parse("1e999999999")


class TestSignedCursors:
    @pytest.fixture(autouse=True)
    def secret(self):
        from python_sift.query import cursor

        cursor.set_secret("test-secret")
        yield
        cursor.set_secret(None)

    def feed(self):
        class Feed(sift.SearchParams):
            sort = Sort({"price": ("Price", PlaceIndex.price.asc())})
            cursor = Cursor(size=3)

            class Meta:
                index = PlaceIndex

        return Feed

    def test_issued_cursors_work(self):
        feed = self.feed()
        first = feed.parse({}).search().execute()
        nxt = feed.parse({"cursor": first.next_cursor}).search().execute()
        assert [hit.id for hit in nxt] == ["2"]

    def test_tampered_cursors_are_refused(self):
        import json

        from python_sift.query import cursor

        feed = self.feed()
        issued = feed.parse({}).search().execute().next_cursor
        assert issued is not None
        payload = json.loads(cursor._unpacked(issued))
        for key in ([{"a": 1}, "x"], ["not a number", "3"], [10**6, "3"]):
            forged = cursor._packed(json.dumps({**payload, "k": key}).encode())
            assert "cursor" in feed.parse({"cursor": forged}).errors


def test_unsigned_cursors_with_wrong_types_are_refused():
    import json

    from python_sift.query import cursor

    ordered = PlaceIndex.search().order_by(PlaceIndex.price.asc()).page(1, size=3)
    issued = ordered.execute().next_cursor
    assert issued is not None
    payload = json.loads(cursor._unpacked(issued))
    forged = cursor._packed(
        json.dumps({**payload, "k": ["not a number", "3"]}).encode()
    )
    with pytest.raises(sift.InvalidCursor, match="Malformed cursor"):
        ordered.after(forged).execute()


def test_highlight_markers_are_stripped_from_indexed_text():
    doc = PlaceIndex.prepare({**PLACES[0], "title": "sea\ue000side\ue001"})
    assert doc.data["title"] == "seaside"


def test_no_hits_come_with_a_suggestion():
    empty = PlaceSearch.parse({"q": "cotage"})
    data = empty.to_json(empty.search().execute(), fields=["title"])
    assert data["total"] == 0 and data["suggestion"] == "cottage"
    found = PlaceSearch.parse({"q": "cottage"})
    assert (
        found.to_json(found.search().execute(), fields=["title"])["suggestion"] is None
    )


def test_ato_json_awaits_the_suggestion():
    import asyncio

    empty = PlaceSearch.parse({"q": "cotage"})

    async def answer():
        return await empty.ato_json(await empty.search().aexecute(), fields=["title"])

    data = asyncio.run(answer())
    assert data == empty.to_json(empty.search().execute(), fields=["title"])
    assert data["suggestion"] == "cottage"


def test_text_with_search_syntax():
    class Typed(sift.SearchParams):
        q = Query(syntax=True)

        class Meta:
            index = PlaceIndex

    found = Typed.parse({"q": "sea -apartment"}).search().execute()
    assert sorted(hit.id for hit in found) == ["1", "2"]


def test_cursor_param_can_start_a_snapshot(signed):
    from python_sift.query.cursor import Snapshot
    from python_sift.testing import ConformancePlaceIndex

    param = sift.params.Cursor(size=5, snapshot=30)
    search = param.apply(ConformancePlaceIndex.search(), None)
    assert search.spec.snapshot == Snapshot(30)
    assert (
        sift.params.Cursor().apply(ConformancePlaceIndex.search(), None).spec.snapshot
        is None
    )


class VariantSearch(sift.SearchParams):
    color = Facet(ConformanceProductIndex.variants.color)
    size = Facet(ConformanceProductIndex.variants.size)
    on_sale = DateRange(ConformanceProductIndex.on_sale)

    class Meta:
        index = ConformanceProductIndex


class LooseVariantSearch(VariantSearch):
    class Meta(VariantSearch.Meta):
        pick_within = []


def test_two_facets_on_a_nested_field_pick_within_one_element():
    indexing.update(ConformanceProductIndex, PRODUCTS)
    data = {"color": ["red"], "size": ["M"]}
    assert ids(VariantSearch.parse(data)) == ["1"]
    assert sorted(ids(LooseVariantSearch.parse(data))) == ["1", "2"]


def test_periods_take_a_first_and_last_day():
    indexing.update(ConformanceProductIndex, PRODUCTS)
    assert ids(VariantSearch.parse({"on_sale_from": "2027-07-12"})) == ["2"]
    parsed = VariantSearch.parse(
        {"on_sale_from": "2027-07-09", "on_sale_to": "2027-07-01"}
    )
    assert [error.code for error in parsed.errors["on_sale"]] == ["inverted"]
    keys = [parameter["name"] for parameter in VariantSearch.openapi()]
    assert {"on_sale_from", "on_sale_to"} <= set(keys)


@pytest.mark.parametrize(
    ("relation", "data", "expected"),
    [
        ("covers", {"on_sale_from": "2027-07-08", "on_sale_to": "2027-07-12"}, ["2"]),
        (
            "overlaps",
            {"on_sale_from": "2027-07-08", "on_sale_to": "2027-07-12"},
            ["1", "2"],
        ),
        ("within", {"on_sale_from": "2027-06-30", "on_sale_to": "2027-07-11"}, ["1"]),
        ("covers", {"on_sale_to": "2027-07-12"}, ["2"]),
    ],
)
def test_date_ranges_relate_to_periods_as_asked(relation, data, expected):
    class Sales(sift.SearchParams):
        on_sale = DateRange(ConformanceProductIndex.on_sale, relation=relation)

        class Meta:
            index = ConformanceProductIndex

    indexing.update(ConformanceProductIndex, PRODUCTS)
    assert sorted(ids(Sales.parse(data))) == expected


def test_date_ranges_report_bad_dates_and_refuse_bad_declarations():
    parsed = VariantSearch.parse({"on_sale_from": "soon"})
    assert [error.code for error in parsed.errors["on_sale"]] == ["invalid"]
    with pytest.raises(sift.FieldError, match="needs a sift.Period field"):
        DateRange(ConformanceProductIndex.title)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ConfigurationError, match="relation is one of"):
        DateRange(ConformanceProductIndex.on_sale, relation="during")  # ty: ignore[invalid-argument-type]


class PriceBands(sift.SearchParams):
    price = Buckets(
        PlaceIndex.price,
        [
            ("Under 100", None, 100),
            Band("100 to 150", 100.0, 150),
            ("150 and up", 150, None),
        ],
    )

    class Meta:
        index = PlaceIndex


def test_buckets_select_named_ranges_by_their_bounds():
    indexing.update(PlaceIndex, PLACES)
    price = PriceBands.params["price"]
    assert isinstance(price, Buckets)
    assert price.key((100.0, 150)) == "100..150", "whole numbers stay whole"
    assert price.label((None, 100)) == "Under 100"
    assert price.label((1, 2)) == "1..2", "an unknown range shows its bounds"
    cheap = PriceBands.parse({"price": "..100"})
    prices = [hit.doc.price for hit in cheap.search().execute()]
    assert prices and all(value < 100 for value in prices)
    both = PriceBands.parse({"price": ["..100", "150..", "..100"]})
    assert both.values["price"] == [(None, 100), (150, None)]
    wrong = PriceBands.parse({"price": "1..2"})
    assert [error.code for error in wrong.errors["price"]] == ["invalid_choice"]


@pytest.mark.parametrize(
    ("field", "bands", "message"),
    [
        (PlaceIndex.title, [("All", None, None)], "number or date field"),
        (PlaceIndex.price, [], "between 1 and"),
        (PlaceIndex.price, [("Nothing", 100, 50)], "is empty"),
        (PlaceIndex.price, [("A", 1, 2), ("B", 1, 2)], "same bounds"),
    ],
)
def test_buckets_refuse_bands_that_cant_work(field, bands, message):
    with pytest.raises((sift.FieldError, ConfigurationError), match=message):
        Buckets(field, bands)
