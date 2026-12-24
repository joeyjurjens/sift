"""Keyword and analyzed fields and pins on engines that filter for them:
searches that never find the same document, one after the other."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.results import Bucket, Stats
from python_sift.testing.base import aids, ids


class Products(sift.Index):
    title = sift.TextField()
    code = sift.KeywordField(searchable=True, filterable=True)
    brand = sift.KeywordField(filterable=True, facetable=True, sortable=True)
    price = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    typing = sift.Profile(sift.Searched(code, match=sift.Matching.PREFIX))

    class Meta:
        name = "hosted_codes"


ROWS = [
    ("1", "red lamp", "red1", "Zed", 10),
    ("2", "red red table", "red2", "Acme", 40),
    ("3", "chair", "red", "Acme", 20),
    ("4", "red red red stool", "x4", "Best", 30),
    ("5", "blue desk", "x5", "Best", 50),
]


@pytest.fixture
def backend():
    found = backends["default"]
    emulated = {Feature.TEXT_KEYWORD_VALUES, Feature.TEXT_ANALYZERS}
    left = {Feature.TEXT_MINIMUM_MATCH, Feature.RANKING_BOOST}
    features = found.features
    found.features = replace(
        features,
        supported=features.supported - emulated - left,
        emulated=(features.emulated | emulated) - left,
        limits=Limits(max_page_size=250),
    )
    keys = ("id", "title", "code", "brand", "price")
    rows = [dict(zip(keys, row, strict=True)) for row in ROWS]
    found.upsert(Products, Products.prepare_many(rows)).wait()
    return found


@pytest.fixture
def asked(backend, monkeypatch) -> list[Any]:
    searches: list[Any] = []
    execute = backend._execute

    def recorded(index, spec):
        searches.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    return searches


def test_equal_codes_come_before_the_words(backend):
    assert ids(Products.search("red")) == ["3", "4", "2", "1"]
    assert asyncio.run(aids(Products.search("red"))) == ["3", "4", "2", "1"]
    # The document whose code is "red" isn't found twice.
    assert Products.search("red").execute().total == 4


def test_equal_codes_come_before_those_they_start(backend):
    typed = Products.search().query("red", profile=Products.typing)
    found = typed.execute()
    assert found.hits[0].id == "3"
    assert {hit.id for hit in found} == {"1", "2", "3"} and found.total == 3
    assert ids(Products.search().query("red2", profile=Products.typing)) == ["2"]


@pytest.mark.parametrize("size", [1, 2, 3, 10])
@pytest.mark.parametrize("pins", [(), ("5",), ("4", "missing", "5")])
@pytest.mark.parametrize("order", [None, "price", "-price", "brand"])
def test_pages_split_one_ranking(backend, size, pins, order):
    query: Any = Products.search("red").rewritten().query
    search = Products.search().query(sift.Pinned(pins, query) if pins else query)
    if order:
        field = Products.brand if order == "brand" else Products.price
        search = search.order_by(field.desc() if order[0] == "-" else field.asc())
    whole = ids(search.page(1, size=50))
    lead = [key for key in pins if key != "missing"]
    assert whole[: len(lead)] == lead
    assert sorted(whole) == sorted({"1", "2", "3", "4", *lead})
    if order:
        prices = {row[0]: (row[3] if order == "brand" else row[4]) for row in ROWS}
        rest = [prices[key] for key in whole[len(lead) :]]
        assert rest == sorted(rest, reverse=order[0] == "-")
    paged = []
    for number in range(1, 8):
        page = search.page(number, size=size).execute()
        assert page.total == len(whole)
        paged += [hit.id for hit in page]
    assert paged == whole
    assert [hit.id for hit in search.scan(size=size)] == whole


def test_facets_add_up_and_keep_their_selections(backend):
    brand, price = Products.brand, Products.price
    ranges = price.ranges([(None, 25), (25, None)], stats=True)
    found = Products.search("red").facet(brand.terms(size=1), ranges).execute()
    assert found.facets[brand].buckets == (Bucket("Acme", 2),)
    assert [b.count for b in found.facets[price].buckets] == [2, 2]
    assert found.facets[price].stats == Stats(10, 40)
    chosen = Products.search("red").facet(brand.terms(multi=True).select("Acme"))
    picked = chosen.execute()
    assert [hit.id for hit in picked] == ["3", "2"] and picked.total == 2
    assert {b.value: b.count for b in picked.facets[brand].buckets} == {
        "Acme": 2,
        "Best": 1,
        "Zed": 1,
    }
    assert Products.search("red").facet_values(brand, "ac") == [Bucket("Acme", 2)]


def test_a_search_takes_as_many_requests_for_any_page(backend, asked):
    for number in (1, 2, 3):
        asked.clear()
        Products.search("red").page(number, size=1).execute()
        assert len(asked) <= 3
        assert all(spec.page_size == 1 for spec in asked)


def test_collapsing_reads_codes_as_words(backend):
    found = Products.search("red").collapse(Products.brand).execute()
    assert found.total == len(found) == len({hit.doc.brand for hit in found})


def test_a_value_beyond_one_searchs_list_is_still_counted_in_full(backend):
    rows = [
        {"id": f"c{n}", "title": "stand", "code": "oak", "brand": f"b{n % 60:02}"}
        for n in range(120)
    ]
    rows += [
        {"id": f"t{n}", "title": "oak", "code": f"z{n}", "brand": "Rare"}
        for n in range(50)
    ]
    rows.append({"id": "both", "title": "stand", "code": "oak", "brand": "Rare"})
    backend.max_values_per_facet = 60
    prepared = Products.prepare_many({**row, "price": 1} for row in rows)
    backend.upsert(Products, prepared).wait()
    brand = Products.brand
    found = Products.search("oak").facet(brand.terms(size=1)).execute()
    assert found.facets[brand].buckets == (Bucket("Rare", 51),)
    chosen = brand.terms(size=1, multi=True).select("b07")
    picked = Products.search("oak").facet(chosen).execute()
    assert picked.total == 2
    assert Bucket("Rare", 51) in picked.facets[brand].buckets
    assert Products.search("oak").facet_values(brand, "ra") == [Bucket("Rare", 51)]


def test_pins_alone_have_their_own_pages(backend):
    query: Any = Products.search("  ").rewritten().query
    search = Products.search().query(sift.Pinned(("4", "5"), query))
    whole = ids(search)
    assert [ids(search.page(n, size=1)) for n in range(1, len(whole) + 1)] == [
        [key] for key in whole
    ]


def test_words_are_dropped_only_when_no_search_finds_anything(backend):
    relaxed = sift.Match("red red1", operator=sift.Operator.AND, relax=True)
    # A code is compared with all that was typed, also once words are dropped.
    assert set(ids(Products.search().query(relaxed))) == {"1", "2", "4"}
    exact = sift.Match("x4", operator=sift.Operator.AND, relax=True)
    assert ids(Products.search().query(exact)) == ["4"]


@pytest.mark.parametrize("pins", [(), ("5",)])
def test_collapsing_with_and_without_pins(backend, pins):
    query: Any = Products.search("red").rewritten().query
    search = Products.search().query(sift.Pinned(pins, query) if pins else query)
    found = search.collapse(Products.brand).execute()
    brands = [hit.doc.brand for hit in found]
    assert len(brands) == len(set(brands)) == found.total == 3
    assert found.hits[0].id == (pins[0] if pins else found.hits[0].id)
