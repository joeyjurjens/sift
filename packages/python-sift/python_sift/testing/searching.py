"""Searching in general: results, their documents and fields, async searches and refused features."""

import asyncio
import datetime as dt
import pickle

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.cutoff import acutoff, cutoff
from python_sift.exceptions import UnsupportedFeature
from python_sift.grouping import adiversify, group_hits
from python_sift.query.nodes import Fuzzy, Phrase
from python_sift.query.search import Search
from python_sift.schema.fields import GeoPoint
from python_sift.testing.base import ConformanceBase, requires, run_async
from python_sift.testing.documents import ConformancePlaceIndex, ConformanceProductIndex


class SearchingConformance(ConformanceBase):
    def test_score_cutoff_counts_before_paging(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        ranked = (
            search.boost_if(index.kind == "apartment", factor=4)
            .boost_if(index.price == 150, factor=2)
            .only(index.title)
            .facet(index.kind.terms())
        )
        first = cutoff(ranked.page(1, size=1), fraction=0.5)
        assert first.total == 2 and [hit.id for hit in first] == ["4"]
        assert first.hits[0].doc.kind is None
        assert [(b.value, b.count) for b in first.facets[index.kind].buckets] == [
            ("apartment", 2)
        ]
        second = run_async(backend, acutoff(ranked.page(2, size=1), minimum=4))
        assert [hit.id for hit in second] == ["2"]
        assert second.total == 2 and not second.has_next

    def test_score_cutoff_counts_nested_facets_of_fields_left_out(
        self, backend: BaseBackend, products: Search[ConformanceProductIndex]
    ) -> None:
        requires(backend, Feature.RANKING_BOOST, Feature.FACET_TERMS)
        index = ConformanceProductIndex
        ranked = (
            products.boost_if(index.author.country == "nl", factor=4)
            .boost_if(index.author.country == "us", factor=2)
            .only(index.title)
            .facet(index.variants.color.terms(), index.author.country.terms())
        )
        for fraction, count in ((0.5, 2), (0.75, 1)):
            found = cutoff(ranked, fraction=fraction)
            assert [hit.id for hit in found] == ["1", "2"][:count]
            assert all(hit.doc.variants == [] for hit in found)
            colors = found.facets[index.variants.color].buckets
            assert {b.value: b.count for b in colors} == {"red": count, "blue": count}
        countries = found.facets[index.author.country].buckets
        assert [(b.value, b.count) for b in countries] == [("nl", 1)]

    def test_a_search_without_a_query_finds_every_document(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        results = search.execute()
        assert results.total == 4
        assert sorted(hit.id for hit in results) == ["1", "2", "3", "4"]

    def test_documents_round_trip_with_their_types(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        doc = search.filter(index.kind == "cottage").execute().hits[0].doc
        assert doc.title == "Seaside cottage"
        assert doc.price == 120
        assert doc.listed == dt.date(2026, 1, 5)
        assert doc.amenities == ["wifi", "garden"]
        assert doc.location == GeoPoint(52.37, 4.89)
        assert doc.embedding == (0.9, 0.1, 0.0)

    def test_only_returns_the_chosen_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        results = search.query("cabin").only(index.title, index.kind).execute()
        (hit,) = results.hits
        assert (hit.doc.title, hit.doc.kind) == ("Forest cabin", "cabin")
        assert hit.doc.body is None and hit.doc.price is None
        if backend.features.has(Feature.RESULTS_HIGHLIGHT):
            marked = search.query("forest").only(index.kind).highlight(index.body)
            assert "forest" in marked.execute().hits[0].highlights["body"][0].lower()
        if backend.features.has(Feature.PAGINATION_CURSOR):
            ordered = (
                search.order_by(index.price.asc()).only(index.title).page(1, size=2)
            )
            first = ordered.execute()
            second = ordered.after(first.next_cursor).execute()
            assert [hit.id for hit in [*first, *second]] == ["3", "1", "4", "2"]

    def test_group_pages_and_diversified_hits_keep_their_order(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        ranked = (
            search.order_by(index.price.desc())
            .only(index.title)
            .facet(index.kind.terms())
        )
        groups = group_hits(ranked.page(1, size=1), index.kind)
        assert groups.total == 3 and groups.results.total == 4
        (group,) = groups
        assert group.value == "apartment" and group.total == 2
        assert [hit.id for hit in group.hits] == ["2", "4"]
        assert all(hit.doc.kind is None for hit in group.hits)
        second = run_async(backend, adiversify(ranked.page(2, size=2), index.kind))
        assert [hit.id for hit in second] == ["3", "4"]
        assert second.facets[index.kind] == groups.results.facets[index.kind]

    def test_collapse_keeps_the_best_hit_per_group(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.RESULTS_COLLAPSE)
        index = ConformancePlaceIndex
        by_price = search.order_by(index.price.desc()).collapse(index.kind).execute()
        assert [hit.id for hit in by_price] == ["2", "1", "3"]
        grouped = search.order_by(index.price.desc()).collapse(index.kind)
        assert [hit.id for hit in grouped.scan(size=1)] == ["2", "1", "3"]
        assert by_price.total == 3
        relevant = search.query("sea").collapse(index.kind).execute()
        assert [hit.id for hit in relevant][0] == "4"
        assert sorted(hit.id for hit in relevant) == ["1", "4"]
        assert relevant.total == 2
        faceted = search.collapse(index.kind).facet(index.kind.terms()).execute()
        counts = {b.value: b.count for b in faceted.facets[index.kind].buckets}
        assert counts["apartment"] == 2, "facets count documents"

    def test_results_survive_pickling(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Results must pickle, so result caches (e.g. Django's) can store them."""
        index = ConformancePlaceIndex
        results = search.query("sea").facet(index.kind.terms()).execute()
        restored = pickle.loads(pickle.dumps(results))
        assert [hit.id for hit in restored] == [hit.id for hit in results]
        assert restored.hits[0].doc.title == results.hits[0].doc.title
        assert restored.facets[index.kind].buckets == results.facets[index.kind].buckets

    def test_async_searches_find_what_sync_searches_do(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        results = run_async(backend, search.query("loft").aexecute())
        assert [hit.id for hit in results] == ["2"]
        # A second event loop: async clients mustn't outlive their loop.
        index = ConformancePlaceIndex
        faceted = search.query("sea").facet(index.kind.terms())
        again = run_async(backend, faceted.filter(index.price >= 150).aexecute())
        assert sorted(hit.id for hit in again) == ["2", "4"]
        assert {b.value: b.count for b in again.facets[index.kind].buckets} == {
            "apartment": 2
        }

    def test_async_close_lets_later_searches_reconnect(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        async def search_then_close() -> int:
            try:
                return (await search.aexecute()).total
            finally:
                await backend.aclose()

        assert asyncio.run(search_then_close()) == 4
        assert run_async(backend, search.aexecute()).total == 4

    def test_a_backend_that_answers_reports_no_issues(
        self, backend: BaseBackend
    ) -> None:
        assert backend.check() == []

    def test_undeclared_features_raise(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        probes = {
            Feature.TEXT_FUZZY: search.query(Fuzzy("cotage")),
            Feature.TEXT_PHRASE: search.query(Phrase("sea view")),
            Feature.FILTER_STARTSWITH: search.filter(index.kind.startswith("c")),
            Feature.FACET_HISTOGRAM: search.facet(index.price.histogram(interval=10)),
            Feature.FACET_RANGES: search.facet(index.price.ranges([(None, 100)])),
            Feature.FACET_STATS: search.facet(index.price.stats()),
            Feature.RESULTS_HIGHLIGHT: search.query("sea").highlight(index.title),
            Feature.VECTOR_NEAREST: search.query(index.embedding.nearest((1, 0, 0))),
            Feature.REQUEST_HOOKS: search.native(lambda request: request),
        }
        for feature, probe in probes.items():
            if not backend.features.has(feature):
                with pytest.raises(UnsupportedFeature):
                    probe.execute()
