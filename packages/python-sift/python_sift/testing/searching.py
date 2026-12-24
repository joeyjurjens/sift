"""Searching in general: results, their documents and fields, async searches and refused features."""

import asyncio
import datetime as dt
import math
import pickle
from collections.abc import Iterable

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.nodes import (
    DocumentIds,
    Everything,
    Fuzzy,
    Match,
    Phrase,
    Pinned,
)
from python_sift.query.search import Search
from python_sift.schema.fields import GeoPoint, KeywordField, TextField, VectorField
from python_sift.schema.index import Index
from python_sift.testing.base import (
    ConformanceBase,
    Loaded,
    aids,
    ids,
    requires,
    run_async,
)
from python_sift.testing.documents import ConformancePlaceIndex


class SearchingConformance(ConformanceBase):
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

    def test_documents_without_a_value_are_groups_of_their_own(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.RESULTS_COLLAPSE)

        class Prints(Index):
            title = TextField(searchable=True)
            series = KeywordField(filterable=True, facetable=True, null=True)
            at = VectorField(dims=2)

            class Meta:
                name = "sift_conformance_prints"

        def series(number: int) -> str | None:
            return None if number % 4 == 0 else f"series {number % 7}"

        def groups(numbers: Iterable[int]) -> int:
            found = [series(number) for number in numbers]
            return found.count(None) + len(set(found) - {None})

        rows = [
            {
                "id": n,
                "title": "blue print" if n % 2 else "print",
                "series": series(n),
                "at": (math.cos(n / 40), math.sin(n / 40)),
            }
            for n in range(40)
        ]
        search = loaded.ensure(backend, Prints, rows)
        near = Prints.at.nearest((1, 0), k=25)
        cases: dict[str, tuple[Search[Prints], int]] = {
            "everything": (search, groups(range(40))),
            "few": (search.filter(DocumentIds(("0", "4", "1", "8"))), 4),
            "without any": (search.filter(~Prints.series.exists()), 10),
        }
        if backend.features.has(Feature.TEXT_MATCH):
            cases["text"] = (search.query("blue"), groups(range(1, 40, 2)))
            cases["nothing"] = (search.query("green"), 0)
        if backend.features.has(Feature.VECTOR_NEAREST):
            cases["nearest"] = (search.query(near), groups(range(25)))
        if backend.features.has(Feature.VECTOR_HYBRID):
            cases["hybrid"] = (
                search.query("blue").hybrid("blue", near),
                groups({*range(25), *range(1, 40, 2)}),
            )
        if backend.features.has(Feature.RANKING_PINNED):
            # Two of one group, one without a group and one that isn't there.
            pins = ("8", "9", "2", "missing")
            cases["pins"] = (
                search.query(Pinned(pins, Everything())),
                groups(range(40)),
            )
            if backend.features.has(Feature.TEXT_MATCH):
                cases["pins on text"] = (
                    search.query(Pinned(pins, Match("blue"))),
                    groups({8, 9, 2, *range(1, 40, 2)}),
                )
            if backend.features.has(Feature.VECTOR_NEAREST):
                cases["pins on the nearest"] = (
                    search.query(Pinned(("38", "9"), near)),
                    groups({38, *range(25)}),
                )
        for name, (ranked, expected) in cases.items():
            grouped = ranked.collapse(Prints.series)
            whole = grouped.page(1, size=50).execute()
            assert (len(whole), whole.total) == (expected, expected), name
            found = [hit.id for hit in whole]
            pages = max(1, -(-expected // 6))
            walked = [ids(grouped.page(n, size=6)) for n in range(1, pages + 1)]
            assert [key for page in walked for key in page] == found, name
            assert all(walked) or not expected, "no page on offer is empty"
            assert grouped.page(1, size=6).execute().num_pages == pages, name
            assert run_async(backend, aids(grouped.page(1, size=50))) == found
            named = [series(int(key)) for key in found if series(int(key))]
            assert len(named) == len(set(named)), name
            # Facets of a hybrid search are the text's where sift ranks it, and
            # an engine that does so itself may not while collapsing.
            if name != "hybrid" and backend.features.has(Feature.FACET_TERMS):
                facet = Prints.series.terms(size=10)
                counted = grouped.facet(facet).execute()
                plain = ranked.facet(facet).execute()
                assert counted.total == expected, name
                assert counted.facets == plain.facets, name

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
