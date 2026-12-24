"""What a search costs: a few rounds of requests, on every engine and
however many documents match."""

from collections.abc import Iterator
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.query.nodes import Pinned

MOST = 3
"""Rounds of requests one search may take. A visitor waits for each."""


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)
    stock = sift.IntegerField(filterable=True, facetable=True)


class Catalogue(sift.Index):
    title = sift.TextField()
    code = sift.KeywordField(searchable=True, filterable=True)
    brand = sift.KeywordField(filterable=True, facetable=True, sortable=True)
    price = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    look = sift.VectorField(dims=2)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "sift_request_costs"


COUNT = 2500
"""More than a page or a result window holds on any engine."""


def product(number: int) -> dict[str, Any]:
    return {
        "id": str(number),
        "title": "red shirt" if number % 2 else "blue shirt",
        "code": f"AB-{number}",
        "brand": f"brand{number % 150}",
        "price": number % 100,
        "look": (1.0, number / COUNT),
        "variants": [
            {"color": "red", "size": "S", "stock": number % 5},
            {"color": "blue", "size": "M", "stock": 9},
        ],
    }


ENGINES = {
    "elasticsearch": ("search",),
    "opensearch": ("search",),
    "meilisearch": ("_multi",),
    "typesense": ("_multi",),
    "solr": (),
}


@pytest.fixture(params=ENGINES)
def engine(request: Any) -> Any:
    alias = request.getfixturevalue(f"{request.param}_backend")
    backend = backends[alias]
    backend.setup(Catalogue)
    if Catalogue.search().using(alias).execute().total != COUNT:
        rows = map(product, range(COUNT))
        for result in indexing.update(Catalogue, rows, using=[alias]):
            result.wait()
    return backend


@pytest.fixture
def rounds(engine: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    asked: list[str] = []

    def counted(owner: Any, name: str) -> None:
        original = getattr(owner, name)

        def recorded(*args: Any, **kwargs: Any) -> Any:
            asked.append(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, recorded)

    for name in ENGINES.get(engine.family, ()):
        counted(engine, name)
    if engine.family == "solr":
        counted(engine.client, "post")
    yield asked


@pytest.mark.containers
def test_searches_take_a_few_rounds_and_count_every_match(
    engine: Any, rounds: list[str]
) -> None:
    index = Catalogue
    brand, price, variants = index.brand, index.price, index.variants
    near = index.look.nearest((1, 0), k=20)
    ranges = price.ranges([(None, 50), (50, None)], multi=True, stats=True)
    plain = index.search().using(engine.alias).cache(False).page(1, size=24)
    text = plain.query("shirt")
    half = COUNT // 2
    picked = text.pick_within(variants).facet(
        variants.color.terms(multi=True).select("red"),
        variants.size.terms(multi=True).select("S"),
        variants.stock.ranges([(None, 3), (3, None)]),
    )
    cheap = price < 50
    boosted = text.boost_if(cheap, factor=3).boost_if(brand == "brand7", factor=0.5)
    searches: dict[str, tuple[Any, int]] = {
        "everything": (plain, COUNT),
        "text": (text, COUNT),
        "a deep page": (text.page(30, size=24), COUNT),
        "a code": (plain.query("AB-7"), 1),
        "a code beside words": (plain.query("red"), half),
        "sorted": (text.order_by(price.asc()), COUNT),
        "facets": (text.facet(brand.terms(), ranges), COUNT),
        "selections": (
            text.facet(
                brand.terms(multi=True).select("brand1"), ranges.select((50, None))
            ),
            sum(n % 150 == 1 and n % 100 >= 50 for n in range(COUNT)),
        ),
        "a rare selected value": (
            text.facet(brand.terms(size=2).select("brand149")),
            16,
        ),
        "histogram": (text.facet(price.histogram(interval=10)), COUNT),
        "pins": (plain.query(Pinned(("5", "4"), sift.Match("red"))), half + 1),
        "pins and facets": (
            plain.query(Pinned(("5", "4"), sift.Match("red"))).facet(brand.terms()),
            half + 1,
        ),
        "nearest": (plain.query(near), 20),
        "nearest and facets": (plain.query(near).facet(brand.terms()), 20),
        "picked variants": (picked, COUNT),
        "boosted text": (boosted, COUNT),
        "boosted browsing": (plain.boost_if(cheap, factor=3), COUNT),
        "a deep boosted page": (boosted.page(30, size=24), COUNT),
        "boosted codes": (plain.query("AB-7").boost_if(cheap, factor=3), 1),
        "boosted facets": (boosted.facet(brand.terms(), ranges), COUNT),
        "boosted selections": (
            boosted.facet(
                brand.terms(multi=True).select("brand1"), ranges.select((50, None))
            ),
            sum(n % 150 == 1 and n % 100 >= 50 for n in range(COUNT)),
        ),
        "boosted pins": (
            plain.query(Pinned(("5", "4"), sift.Match("red")))
            .boost_if(cheap, factor=3)
            .facet(brand.terms()),
            half + 1,
        ),
        "boosted by a variant": (
            text.boost_if(variants.match(variants.stock == 3), factor=3),
            COUNT,
        ),
        "boosted neighbours": (plain.query(near).boost_if(cheap, factor=3), 20),
        "boosted neighbours and facets": (
            plain.query(near).boost_if(cheap, factor=3).facet(brand.terms(), ranges),
            20,
        ),
        "boosted neighbours and pins": (
            plain.query(Pinned(("2400",), near)).boost_if(cheap, factor=3),
            21,
        ),
    }
    for name, (search, total) in searches.items():
        rounds.clear()
        found = search.execute()
        # Each facet picked within a variant is counted beside the others.
        most = MOST + 5 if name == "picked variants" else MOST
        assert len(rounds) <= most, (name, rounds)
        assert found.total == total, name
        assert found.total_is_exact, name
    found = searches["facets"][0].execute()
    assert [bucket.count for bucket in found.facets[price].buckets] == [1250, 1250]
    found = picked.execute()
    assert found.facets[variants.color].buckets[0] == sift.Bucket("red", COUNT, True)
    assert [b.count for b in found.facets[variants.stock].buckets] == [1500, 1000]
    # Hybrid: exact as well, past the hits that are ranked together.
    mixed = text.hybrid("shirt", near)
    for number in (1, 12, 30):
        rounds.clear()
        page = mixed.page(number, size=24).execute()
        assert page.total == COUNT and len(page) == 24
        assert len(rounds) <= 5, rounds
