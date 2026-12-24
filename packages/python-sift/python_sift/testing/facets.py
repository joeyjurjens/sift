"""Facets: terms, multi-select, value search, histograms, ranges and stats."""

import datetime as dt

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.query.facets import CalendarInterval
from python_sift.query.nodes import Everything, Pinned
from python_sift.query.search import Search
from python_sift.results import Stats
from python_sift.schema.fields import KeywordField, ListField
from python_sift.schema.hierarchy import HierarchyField
from python_sift.schema.index import Index
from python_sift.testing.base import ConformanceBase, Loaded, requires, run_async
from python_sift.testing.documents import ConformancePlaceIndex


class FacetConformance(ConformanceBase):
    def test_hierarchy_counts_each_document_once_per_ancestor(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.FACET_TERMS)

        class Catalogue(Index):
            categories = HierarchyField()

            class Meta:
                name = "sift_category_tree"

        category = Catalogue.categories
        search = loaded.ensure(
            backend,
            Catalogue,
            [
                {
                    "id": 1,
                    "categories": ["Home/Light/Lamps", "Home/Light/Bulbs", "Sale"],
                },
                {"id": 2, "categories": "Home/Light/Lamps"},
                {"id": 3, "categories": "Home"},
                {"id": 4, "categories": "Garden/Light"},
            ],
        )
        selected = search.facet(category.hierarchy("Home/Light"))
        results = selected.execute()
        assert sorted(hit.id for hit in results) == ["1", "2"]
        roots = category.tree(results)
        assert [(node.label, node.count) for node in roots] == [
            ("Home", 3),
            ("Garden", 1),
            ("Sale", 1),
        ]
        (light,) = roots[0].children
        assert light.selected and light.count == 2
        assert [(child.label, child.count) for child in light.children] == [
            ("Lamps", 2),
            ("Bulbs", 1),
        ]
        assert category.tree(run_async(backend, selected.aexecute())) == roots

    def test_facet_search_reaches_rare_values_beyond_a_thousand(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.FACET_SEARCH)

        class Brands(Index):
            names = ListField(KeywordField(), facetable=True)

            class Meta:
                name = "sift_conformance_rare_brands"

        common = [f"brand{i}" for i in range(1001)]
        search = loaded.ensure(
            backend,
            Brands,
            [
                {
                    "id": "1",
                    "names": [*common, "Zephyr", "Zenith", "North Star", "North Star"],
                },
                {"id": "2", "names": [*common, "Zephyr", "North Star"]},
                {"id": "3", "names": ["Zephyr"]},
            ],
        )
        found = search.facet_values(Brands.names, "ze", size=2)
        assert [(bucket.value, bucket.count) for bucket in found] == [
            ("Zephyr", 3),
            ("Zenith", 1),
        ]
        later = search.facet_values(Brands.names, "sta")
        assert [(bucket.value, bucket.count) for bucket in later] == [("North Star", 2)]
        if backend.features.has(Feature.FACET_DISJUNCTIVE):
            selected = search.facet(
                Brands.names.terms(multi=True, size=1).select("Zenith", "Absent")
            )
            for result in (selected.execute(), run_async(backend, selected.aexecute())):
                assert result.total == 1
                assert {
                    b.value: b.count for b in result.facets[Brands.names].buckets
                } == {
                    "Zephyr": 3,
                    "Zenith": 1,
                    "Absent": 0,
                }

    def test_terms_facets_count_values_most_first(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        results = search.facet(index.kind.terms()).execute()
        buckets = [(b.value, b.count) for b in results.facets[index.kind].buckets]
        assert buckets[0] == ("apartment", 2)
        assert sorted(buckets[1:]) == [("cabin", 1), ("cottage", 1)]

    def test_a_multi_select_facet_keeps_counting_unselected_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_TERMS, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        results = search.facet(index.kind.terms(multi=True).select("cabin")).execute()
        assert [hit.id for hit in results] == ["3"]
        buckets = {
            b.value: (b.count, b.selected) for b in results.facets[index.kind].buckets
        }
        assert buckets == {
            "apartment": (2, False),
            "cabin": (1, True),
            "cottage": (1, False),
        }

    def test_facet_selection_narrows_other_facets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_TERMS, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        results = search.facet(
            index.amenities.terms().select("garden"), index.kind.terms(multi=True)
        ).execute()
        kinds = {b.value: b.count for b in results.facets[index.kind].buckets}
        assert kinds == {"cabin": 1, "cottage": 1}

    def test_facet_values_are_searched_by_prefix_within_the_search(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_SEARCH)
        index = ConformancePlaceIndex

        def values(search: Search[ConformancePlaceIndex], field, prefix: str):
            return [(b.value, b.count) for b in search.facet_values(field, prefix)]

        assert sorted(values(search, index.kind, "c")) == [("cabin", 1), ("cottage", 1)]
        assert values(search, index.kind, "AP") == [("apartment", 2)]
        assert values(search, index.amenities, "fire") == [("fireplace", 1)]
        assert values(search, index.kind, "x") == []
        assert values(search, index.kind, "  ") == []
        # Counted within the search's text and filters.
        sea = ConformancePlaceIndex.search("sea").using(backend.alias)
        assert values(sea, index.kind, "c") == [("cottage", 1)]
        garden = search.filter(index.amenities == "garden")
        assert values(garden, index.kind, "a") == []
        # The field's own selection doesn't hide its values; others' do.
        chosen = search.facet(index.kind.terms(multi=True).select("cabin"))
        assert values(chosen, index.kind, "ap") == [("apartment", 2)]
        other = search.facet(index.amenities.terms().select("wifi"))
        assert sorted(values(other, index.kind, "c")) == [("cottage", 1)]

    def test_facet_values_are_searched_async_too(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_SEARCH)
        index = ConformancePlaceIndex
        lookups = [
            (search, index.kind, "c"),
            (search.query("sea"), index.kind, "c"),
            (
                search.facet(index.kind.terms(multi=True).select("cabin")),
                index.kind,
                "ap",
            ),
            (search.filter(index.amenities == "garden"), index.amenities, "w"),
        ]

        async def look_up() -> list[list[tuple[object, int]]]:
            return [
                [
                    (b.value, b.count)
                    for b in await searched.afacet_values(field, prefix)
                ]
                for searched, field, prefix in lookups
            ]

        expected = [
            [(b.value, b.count) for b in searched.facet_values(field, prefix)]
            for searched, field, prefix in lookups
        ]
        assert run_async(backend, look_up()) == expected
        assert expected[1] == [("cottage", 1)]

    def test_histograms_count_numbers_and_dates_per_interval(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_HISTOGRAM)
        index = ConformancePlaceIndex
        results = search.facet(
            index.price.histogram(interval=100),
            index.listed.histogram(interval=CalendarInterval.MONTH),
        ).execute()
        prices = {b.value: b.count for b in results.facets[index.price].buckets}
        months = {b.value: b.count for b in results.facets[index.listed].buckets}
        assert prices == {0: 1, 100: 2, 200: 1}
        assert months == {
            dt.date(2026, 1, 1): 1,
            dt.date(2026, 2, 1): 2,
            dt.date(2026, 3, 1): 1,
        }

    def test_histograms_count_within_the_picked_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_HISTOGRAM)
        index = ConformancePlaceIndex
        results = search.facet(
            index.kind.terms().select("apartment"), index.price.histogram(interval=100)
        ).execute()
        prices = {b.value: b.count for b in results.facets[index.price].buckets}
        assert prices == {100: 1, 200: 1}

    def test_async_searches_make_the_same_follow_up_requests(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        # Histograms and pins can take requests after (or before) the search.
        requires(backend, Feature.FACET_HISTOGRAM, Feature.FACET_STATS)
        index = ConformancePlaceIndex
        faceted = search.facet(
            index.listed.histogram(interval=CalendarInterval.MONTH), index.price.stats()
        )
        if backend.features.has(Feature.RANKING_PINNED):
            faceted = faceted.query(Pinned(("3",), Everything()))
        expected = faceted.execute()
        results = run_async(backend, faceted.aexecute())
        assert [hit.id for hit in results] == [hit.id for hit in expected]
        assert results.total == expected.total
        assert results.facets == expected.facets
        assert results.facets[index.price].stats == Stats(90, 200)

    def test_fractional_edges_keep_integer_counts_and_selections_together(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_RANGES, Feature.FACET_DISJUNCTIVE)
        price = ConformancePlaceIndex.price
        bands = [(None, 90.5), (90.5, 120.5), (120.5, None)]
        prices = price.ranges(bands, multi=True)
        for band, ids in zip(bands, [["3"], ["1"], ["2", "4"]], strict=True):
            found = search.facet(prices.select(band)).execute()
            assert sorted(hit.id for hit in found) == ids
            assert [(b.value, b.count) for b in found.facets[price].buckets] == [
                (bands[0], 1),
                (bands[1], 1),
                (bands[2], 2),
            ]

    def test_selected_ranges_narrow_the_hits_and_other_facets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Picked ranges narrow the hits and the other facets; a multi-select
        range facet keeps counting its other ranges, so several can be picked."""
        requires(backend, Feature.FACET_RANGES)
        requires(backend, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        bands = [(None, 100), (100, 150), (150, None)]
        prices = index.price.ranges(bands, multi=True)
        picked = search.facet(
            prices.select((None, 100), (150, None)), index.kind.terms(multi=True)
        )
        results = picked.execute()
        assert sorted(hit.id for hit in results) == ["2", "3", "4"]
        assert [
            (b.value, b.count, b.selected) for b in results.facets[index.price].buckets
        ] == [((None, 100), 1, True), ((100, 150), 1, False), ((150, None), 2, True)]
        kinds = {b.value: b.count for b in results.facets[index.kind].buckets}
        assert kinds == {"apartment": 2, "cabin": 1}, "narrowed by the picked ranges"
        both = search.facet(
            prices.select((None, 100), (150, None)),
            index.kind.terms(multi=True).select("apartment"),
        )
        results = run_async(backend, both.aexecute())
        assert sorted(hit.id for hit in results) == ["2", "4"]
        assert [b.count for b in results.facets[index.price].buckets] == [0, 0, 2], (
            "the range counts follow the other facets' picks"
        )
        single = search.facet(index.price.ranges(bands).select((None, 100))).execute()
        assert [(b.count, b.selected) for b in single.facets[index.price].buckets] == [
            (1, True),
            (0, False),
            (0, False),
        ], "not multi: its own pick narrows it"

    def test_range_facets_count_per_range_with_stats(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_RANGES)
        index = ConformancePlaceIndex
        results = search.facet(
            index.price.ranges([(None, 100), (100, 150), (150, None)], stats=True),
            index.listed.ranges(
                [(None, dt.date(2026, 2, 1)), (dt.date(2026, 2, 1), None)]
            ),
        ).execute()
        prices = results.facets[index.price]
        assert [(b.value, b.count) for b in prices.buckets] == [
            ((None, 100), 1),
            ((100, 150), 1),
            ((150, None), 2),
        ]
        assert prices.stats == Stats(90, 200)
        listed = [(b.value, b.count) for b in results.facets[index.listed].buckets]
        assert listed == [
            ((None, dt.date(2026, 2, 1)), 1),
            ((dt.date(2026, 2, 1), None), 3),
        ]
        narrowed = search.filter(index.kind == "apartment").facet(index.price.stats())
        assert narrowed.execute().facets[index.price].stats == Stats(150, 200)
        dates = search.facet(index.listed.stats()).execute().facets[index.listed]
        assert dates.stats == Stats(dt.date(2026, 1, 5), dt.date(2026, 3, 1))
