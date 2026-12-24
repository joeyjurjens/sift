"""Object and nested fields, picking within one element, and periods."""

import datetime as dt
from typing import Any

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.nodes import Match, Node
from python_sift.query.search import Search
from python_sift.schema.fields import KeywordField, TextField
from python_sift.schema.index import Index
from python_sift.schema.objects import NestedField, Object
from python_sift.testing.base import ConformanceBase, Loaded, requires, run_async
from python_sift.testing.documents import ConformanceProductIndex
from python_sift.text.analysis import PRESETS


class NestedConformance(ConformanceBase):
    def test_nested_range_edges_match_one_value(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FACET_RANGES)
        stock = ConformanceProductIndex.variants.stock
        # Product 1 has 0 and 3. Only product 2 has a value in [1, 3).
        assert [hit.id for hit in products.filter(stock.range(1, 2)).execute()] == ["2"]
        ranges = stock.ranges([(None, 1), (1, 3), (3, None)])
        all_products = products.facet(ranges).only(ConformanceProductIndex.title)
        counted = run_async(backend, all_products.aexecute())
        assert [b.count for b in counted.facets[stock].buckets] == [1, 1, 2]
        found = products.facet(ranges.select((1, 3))).execute()
        assert [hit.id for hit in found] == ["2"]
        assert [b.count for b in found.facets[stock].buckets] == [0, 1, 1]

    def test_object_and_nested_fields_filter_sort_facet_and_round_trip(
        self, products: Search[ConformanceProductIndex]
    ) -> None:
        index = ConformanceProductIndex

        def found(search: Search[ConformanceProductIndex]) -> list[str]:
            return sorted(hit.id for hit in search.execute())

        assert found(products.filter(index.author.country == "nl")) == ["1"]
        assert found(products.filter(index.variants.color == "red")) == ["1", "2"]
        assert found(products.filter(index.variants.stock > 4)) == ["2"]
        assert found(products.filter(index.variants.color.exists())) == ["1", "2"]
        assert found(products.query("trails")) == ["1"]
        ordered = products.filter(index.author.name.exists()).order_by(
            index.author.name.desc()
        )
        assert [hit.id for hit in ordered.execute()] == ["2", "1"]
        facets = products.facet(
            index.author.country.terms(), index.variants.color.terms()
        ).execute()
        countries = {
            b.value: b.count for b in facets.facets[index.author.country].buckets
        }
        colors = {b.value: b.count for b in facets.facets[index.variants.color].buckets}
        assert countries == {"nl": 1, "us": 1}
        assert colors == {"red": 2, "blue": 2}
        docs = {hit.id: hit.doc for hit in products.execute()}
        author = docs["1"].author
        assert author is not None
        assert (author.name, author.country) == ("Ann Lee", "nl")
        assert docs["3"].author is None
        assert [(v.color, v.size, v.stock) for v in docs["2"].variants] == [
            ("red", "S", 5),
            ("blue", "M", 2),
        ]
        assert docs["3"].variants == []

    def test_nested_match_within_one_element(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants

        def found(search: Search[ConformanceProductIndex]) -> list[str]:
            return sorted(hit.id for hit in search.execute())

        red_medium = variants.match((variants.color == "red") & (variants.size == "M"))
        assert found(products.filter(red_medium)) == ["1"]
        # Two separate filters may match different variants.
        both = products.filter(variants.color == "red", variants.size == "M")
        assert found(both) == ["1", "2"]
        in_stock_blue = variants.match(
            (variants.color == "blue") & (variants.stock > 0)
        )
        assert found(products.filter(in_stock_blue)) == ["2"]
        either = variants.match(
            (variants.color == "blue")
            & (variants.size.any_of(["S", "XL"]) | (variants.stock >= 9))
        )
        assert found(products.filter(either)) == ["1"]

    def test_nested_match_tells_which_elements_matched(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants
        red = variants.match((variants.color == "red") & (variants.stock > 2))
        results = products.filter(red).execute()
        matched = {hit.id: hit.matched["variants"] for hit in results}
        assert {
            key: [(v.color, v.stock) for v in value] for key, value in matched.items()
        } == {"1": [("red", 3)], "2": [("red", 5)]}
        first = next(hit for hit in results if hit.id == "2")
        assert first.to_json()["matched"] == {"variants": [0]}
        # Not under an or: a hit there may be for the other reason.
        loose = products.filter(
            red | (ConformanceProductIndex.author.country == "x")
        ).execute()
        assert all(not hit.matched for hit in loose)

    def test_ranges_pick_within_one_element(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(
            backend, Feature.FILTER_NESTED, Feature.FACET_RANGES, Feature.FACET_TERMS
        )
        variants = ConformanceProductIndex.variants
        picked = products.pick_within(variants)
        red = variants.color.terms(multi=True).select("red")
        bands = variants.stock.ranges(
            [(None, 3), (3, 5), (5, None)], multi=True, stats=True
        )
        search = picked.facet(red, bands.select((3, 5)))
        found = run_async(backend, search.aexecute())
        assert [hit.id for hit in found] == ["1"]
        counts = found.facets[variants.stock]
        assert [(b.count, b.selected) for b in counts.buckets] == [
            (0, False),
            (1, True),
            (1, False),
        ]
        # Those of the matching products, whichever variant has them.
        assert counts.stats and (counts.stats.min, counts.stats.max) == (0, 5)
        assert not picked.facet(red, bands.select((None, 3))).execute().hits
        by_color = picked.facet(red, variants.stock.histogram(interval=2)).execute()
        assert [
            (b.value, b.count) for b in by_color.facets[variants.stock].buckets
        ] == [(2, 1), (4, 1)]

    def test_facets_pick_within_one_element(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FILTER_NESTED, Feature.FACET_TERMS)
        variants = ConformanceProductIndex.variants

        def picked(colors: list[str], sizes: list[str]) -> Any:
            return (
                products.pick_within(variants)
                .facet(
                    variants.color.terms(multi=True).select(*colors),
                    variants.size.terms(multi=True).select(*sizes),
                )
                .execute()
            )

        # Separately, "red" and "M" find both; within one variant, only 1.
        loose = products.facet(
            variants.color.terms(multi=True).select("red"),
            variants.size.terms(multi=True).select("M"),
        ).execute()
        assert sorted(hit.id for hit in loose) == ["1", "2"]
        results = picked(["red"], ["M"])
        assert [hit.id for hit in results] == ["1"]
        assert [(v.color, v.size) for v in results.hits[0].matched["variants"]] == [
            ("red", "M")
        ]
        colors = {
            b.value: (b.count, b.selected)
            for b in results.facets[variants.color].buckets
        }
        # Counted with "M" held within one variant, its own selection left out.
        assert colors == {"red": (1, True), "blue": (1, False)}
        sizes = {
            b.value: (b.count, b.selected)
            for b in results.facets[variants.size].buckets
        }
        # With "red" held: product 1's red variant is M, product 2's is S.
        assert sizes == {"M": (1, True), "S": (1, False)}
        assert picked(["blue"], ["S"]).total == 1
        assert picked(["blue"], ["XL"]).total == 0

    def test_facet_values_pick_within_one_element(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(
            backend, Feature.FILTER_NESTED, Feature.FACET_SEARCH, Feature.FACET_TERMS
        )
        variants = ConformanceProductIndex.variants
        picked = products.pick_within(variants).facet(
            variants.color.terms(multi=True).select("red"),
            variants.size.terms(multi=True).select("M"),
        )
        values = picked.facet_values(variants.color, "r")
        assert [(b.value, b.count) for b in values] == [("red", 1)]
        alternatives = picked.facet_values(variants.size, "s")
        assert [(b.value, b.count) for b in alternatives] == [("S", 1)]

    def test_minimum_match_searches_nested_facet_values(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(
            backend,
            Feature.TEXT_MINIMUM_MATCH,
            Feature.FACET_SEARCH,
            Feature.FACET_TERMS,
        )
        index = ConformanceProductIndex
        matching = products.query(Match("trail road", at_least=1)).only(index.title)
        values = matching.facet_values(index.variants.color, "r")
        assert [(b.value, b.count) for b in values] == [("red", 2)]

    def test_hosted_search_matches_nested_values_without_returning_them(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        if backend.family not in {"meilisearch", "typesense"}:
            pytest.skip("Hosted keyword and token filters only")

        class Variant(Object):
            sku = KeywordField(searchable=True, filterable=True)
            name = TextField(analyzer=PRESETS["names"])

        class Product(Index):
            brand = KeywordField(facetable=True)
            variants = NestedField(Variant)

            class Meta:
                name = "sift_conformance_nested_search"

        products = loaded.ensure(
            backend,
            Product,
            [
                {
                    "id": "1",
                    "brand": "Acme",
                    "variants": [{"sku": "AB12", "name": "Desk lamp"}],
                },
                {
                    "id": "2",
                    "brand": "Atlas",
                    "variants": [{"sku": "AB13", "name": "Lamp stand"}],
                },
            ],
        )
        by_code = products.query("AB12", fields=[Product.variants.sku])
        by_name = products.query(Match("desk", (Product.variants.name.boosted(1),)))
        for search in (by_code, by_name):
            only = search.only(Product.brand)
            for result in (only.execute(), run_async(backend, only.aexecute())):
                (hit,) = result.hits
                assert (hit.id, hit.doc.brand, hit.doc.variants) == ("1", "Acme", [])
            values = search.facet_values(Product.brand, "a")
            assert [(b.value, b.count) for b in values] == [("Acme", 1)]
            assert (
                run_async(backend, search.afacet_values(Product.brand, "a")) == values
            )

    def test_picked_facets_count_with_the_other_facets_selections(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FILTER_NESTED, Feature.FACET_TERMS)
        index = ConformanceProductIndex
        variants = index.variants
        results = (
            products.pick_within(variants)
            .facet(
                variants.color.terms(multi=True).select("red"),
                variants.size.terms(multi=True),
                index.author.country.terms().select("nl"),
            )
            .execute()
        )
        assert [hit.id for hit in results] == ["1"]
        # Only product 1 is by an author from "nl": its red variant is M.
        sizes = {b.value: b.count for b in results.facets[variants.size].buckets}
        assert sizes == {"M": 1}
        colors = {b.value: b.count for b in results.facets[variants.color].buckets}
        assert colors == {"red": 1, "blue": 1}

    def test_nested_values_sort_and_filter_by_their_smallest_and_largest(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        stock = ConformanceProductIndex.variants.stock
        lowest_first = products.filter(stock.min().exists()).order_by(stock.min().asc())
        assert [hit.id for hit in lowest_first.execute()] == ["1", "2"]
        highest_first = products.filter(stock.max().exists()).order_by(
            stock.max().desc()
        )
        assert [hit.id for hit in highest_first.execute()] == ["2", "1"]
        assert [hit.id for hit in products.filter(stock.max() >= 5).execute()] == ["2"]

    def test_periods_cover_overlap_and_lie_within(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FILTER_NESTED)
        on_sale = ConformanceProductIndex.on_sale

        def found(node: Node) -> list[str]:
            return sorted(hit.id for hit in products.filter(node).execute())

        july = dt.date(2027, 7, 1)
        assert found(on_sale.covers(july.replace(day=6), july.replace(day=9))) == [
            "1",
            "2",
        ]
        assert found(on_sale.covers(july.replace(day=8), july.replace(day=12))) == ["2"]
        # Two periods with a gap between them don't cover it together.
        assert found(on_sale.covers(july.replace(day=8), dt.date(2027, 8, 5))) == []
        assert found(on_sale.overlaps(july.replace(day=15), july.replace(day=25))) == [
            "2"
        ]
        assert found(on_sale.overlaps(july.replace(day=25), dt.date(2027, 8, 2))) == [
            "1"
        ]
        assert found(on_sale.within(july, july.replace(day=31))) == ["1", "2"]
        assert found(on_sale.within(july.replace(day=2), july.replace(day=31))) == ["2"]
        august = products.filter(on_sale.covers(dt.date(2027, 8, 10))).execute()
        assert [(p.start, p.end) for p in august.hits[0].matched["on_sale"]] == [
            (dt.date(2027, 8, 1), dt.date(2027, 8, 31))
        ]
        soonest = products.filter(on_sale.start.min().exists()).order_by(
            on_sale.start.min().asc()
        )
        assert [hit.id for hit in soonest.execute()] == ["1", "2"]

    def test_nested_match_with_negation_works_or_is_refused(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.FILTER_NESTED)
        variants = ConformanceProductIndex.variants

        def found(search: Search[ConformanceProductIndex]) -> list[str]:
            return sorted(hit.id for hit in search.execute())

        red_medium = variants.match((variants.color == "red") & (variants.size == "M"))
        try:
            not_medium = variants.match(
                (variants.color == "red") & ~(variants.size == "M")
            )
            assert found(products.filter(not_medium)) == ["2"]
            assert found(products.exclude(red_medium)) == ["2", "3"]
        except UnsupportedFeature as error:
            pytest.skip(str(error))

    def test_only_returns_the_chosen_object_and_nested_fields(
        self, products: Search[ConformanceProductIndex]
    ) -> None:
        index = ConformanceProductIndex
        docs = {hit.id: hit.doc for hit in products.only(index.variants).execute()}
        assert docs["1"].author is None and docs["1"].title is None
        assert [v.color for v in docs["1"].variants] == ["red", "blue"]
        named = {hit.id: hit.doc for hit in products.only(index.author.name).execute()}
        author = named["1"].author
        assert author is not None
        assert (author.name, author.country) == ("Ann Lee", None)
