"""Vector and hybrid search."""

import os

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.query.nodes import Pinned
from python_sift.query.search import Search
from python_sift.results import Bucket
from python_sift.schema.fields import TextField, VectorField
from python_sift.schema.index import Index
from python_sift.testing.base import ConformanceBase, Loaded, ids, requires, run_async
from python_sift.testing.documents import (
    STORIES,
    ConformancePlaceIndex,
    ConformanceStoryIndex,
)


class VectorConformance(ConformanceBase):
    def test_nearest_counts_only_documents_with_vectors(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.VECTOR_NEAREST)

        class Images(Index):
            title = TextField()
            embedding = VectorField(dims=3, null=True)

            class Meta:
                name = "sift_sparse_images"

        search = loaded.ensure(
            backend,
            Images,
            [
                {"id": 1, "title": "first", "embedding": (0.9, 0.1, 0.0)},
                {"id": 2, "title": "missing", "embedding": None},
                {"id": 3, "title": "third", "embedding": (0.6, 0.0, 0.8)},
            ],
        )
        ranked = search.query(Images.embedding.nearest((1, 0, 0), k=5))
        page = ranked.page(1, size=1).execute()
        assert page.total == 2
        assert [hit.id for hit in ranked.scan(size=1)] == ["1", "3"]

    def test_scans_walk_the_whole_vector_ranking(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_HYBRID, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        vector = index.embedding.nearest((1, 0, 0), k=2)
        nearest = search.query(vector).facet(index.kind.terms().select("apartment"))
        hybrid = search.hybrid("forest", vector)

        async def scan(ranked: Search[ConformancePlaceIndex]) -> list[str]:
            return [hit.id async for hit in ranked.ascan(size=1)]

        for ranked in (nearest, hybrid):
            expected = ids(ranked)
            assert [hit.id for hit in ranked.scan(size=1)] == expected
            assert run_async(backend, scan(ranked)) == expected

    def test_nearest_vectors_rank_by_closeness(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_NEAREST)
        embedding = ConformancePlaceIndex.embedding
        assert ids(search.query(embedding.nearest((1, 0, 0), k=4))) == [
            "1",
            "4",
            "2",
            "3",
        ]
        results = search.query(embedding.nearest((1, 0, 0), k=2)).execute()
        assert [hit.id for hit in results] == ["1", "4"]
        assert results.total == 2
        first, second = (hit.score for hit in results.hits)
        assert first is not None and second is not None
        assert first > second

    def test_nearest_facets_count_the_k_neighbours_across_pages(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend, Feature.VECTOR_NEAREST, Feature.FACET_TERMS, Feature.FACET_STATS
        )
        index = ConformancePlaceIndex
        ranked = search.query(index.embedding.nearest((1, 0, 0), k=2))
        faceted = ranked.facet(index.kind.terms(), index.price.stats()).only(
            index.title
        )
        for page in (1, 2):
            found = faceted.page(page, size=1).execute()
            assert [hit.id for hit in found] == ["1" if page == 1 else "4"]
            assert {b.value: b.count for b in found.facets[index.kind].buckets} == {
                "apartment": 1,
                "cottage": 1,
            }
            stats = found.facets[index.price].stats
            assert stats is not None and (stats.min, stats.max) == (120, 150)

    def test_nearest_vectors_are_found_among_filtered_documents(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_NEAREST)
        index = ConformancePlaceIndex
        nearest = search.query(index.embedding.nearest((1, 0, 0), k=2))
        assert ids(nearest.filter(index.kind == "apartment")) == ["4", "2"]

    @pytest.mark.parametrize("hybrid", [False, True])
    @pytest.mark.parametrize("multi", [False, True])
    def test_the_nearest_are_picked_among_the_selected_values(
        self,
        backend: BaseBackend,
        search: Search[ConformancePlaceIndex],
        multi: bool,
        hybrid: bool,
    ) -> None:
        requires(backend, Feature.VECTOR_NEAREST, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        # The nearest of all is a cottage.
        vector = index.embedding.nearest((1, 0, 0), k=1)
        ranked = search.query(vector)
        if hybrid:
            requires(backend, Feature.VECTOR_HYBRID)
            ranked = search.hybrid("forest", vector, semantic_ratio=1)
        kinds = index.kind.terms(multi=multi).select("apartment")
        selected = ranked.facet(kinds, index.amenities.terms())
        for found in (selected.execute(), run_async(backend, selected.aexecute())):
            assert [hit.id for hit in found] == ["4"]
            assert found.total == 1
            assert list(found.facets) == ["kind", "amenities"]
            assert found.facets[index.amenities].buckets == ()
            assert set(found.facets[index.kind].buckets) == (
                {Bucket("cottage", 1), Bucket("apartment", 0, True)}
                if multi
                else {Bucket("apartment", 1, True)}
            )

    def test_each_multi_select_facet_counts_its_own_nearest(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.VECTOR_NEAREST,
            Feature.FACET_DISJUNCTIVE,
            Feature.FACET_RANGES,
            Feature.FACET_STATS,
        )
        index = ConformancePlaceIndex
        low, high = (None, 180), (180, None)
        selected = search.query(index.embedding.nearest((1, 0, 0), k=2)).facet(
            index.kind.terms(size=1, multi=True).select("apartment"),
            index.price.ranges([low, high], multi=True).select(high),
            index.listed.stats(),
        )
        found = selected.execute()
        assert [hit.id for hit in found] == ["2"]
        assert found.total == 1
        assert found.facets[index.kind].buckets == (Bucket("apartment", 1, True),)
        # The nearest two apartments, whatever they cost.
        assert found.facets[index.price].buckets == (
            Bucket(low, 1),
            Bucket(high, 1, True),
        )
        stats = found.facets[index.listed].stats
        assert stats is not None and stats.min == stats.max

    def test_a_rare_selected_value_is_counted_among_the_nearest(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_NEAREST, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        kinds = index.kind.terms(size=1, multi=True).select("cabin")
        found = search.query(index.embedding.nearest((1, 0, 0), k=4)).facet(kinds)
        assert found.execute().facets[index.kind].buckets == (
            Bucket("apartment", 2),
            Bucket("cabin", 1, True),
        )

    def test_mixed_hybrid_searches_pick_neighbours_among_the_selected_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_HYBRID, Feature.FACET_DISJUNCTIVE)
        index = ConformancePlaceIndex
        mixed = search.hybrid("forest", index.embedding.nearest((1, 0, 0), k=1))
        kinds = index.kind.terms(multi=True).select("apartment")
        assert "4" in ids(mixed.facet(kinds))

    def test_pins_lead_a_vector_only_hybrid_without_its_text_matches(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_HYBRID, Feature.RANKING_PINNED)
        index = ConformancePlaceIndex
        # "city" matches only 2, which is neither pinned nor among the nearest.
        nearest = index.embedding.nearest((1, 0, 0), k=2)
        hybrid = search.hybrid("city", nearest, semantic_ratio=1)

        def pinned(*pins: str) -> Search[ConformancePlaceIndex]:
            assert hybrid.spec.query is not None
            return search.query(Pinned(pins, hybrid.spec.query))

        for ranked, expected in (
            (pinned("3", "missing"), ["3", "1", "4"]),
            # A pinned neighbour takes one place.
            (pinned("4", "3"), ["4", "3", "1"]),
            # A pin has to pass the filters.
            (pinned("3", "2").filter(index.kind == "apartment"), ["2", "4"]),
        ):
            for size in (1, 2, 10):
                for number in range(1, len(expected) + 1):
                    page = ranked.page(number, size=size).execute()
                    start = (number - 1) * size
                    assert [hit.id for hit in page] == expected[start : start + size]
                    assert page.total == len(expected)
            assert [hit.id for hit in ranked.scan(size=1)] == expected

    def test_pinned_neighbours_are_counted_with_the_facets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.VECTOR_NEAREST,
            Feature.RANKING_PINNED,
            Feature.FACET_DISJUNCTIVE,
            Feature.FACET_STATS,
        )
        index = ConformancePlaceIndex
        nearest = index.embedding.nearest((1, 0, 0), k=1)
        ranked = search.query(Pinned(("3",), nearest)).only(index.title)
        prices = index.price.stats()
        found = ranked.facet(index.kind.terms(), prices).execute()
        assert [hit.id for hit in found] == ["3", "1"]
        assert set(found.facets[index.kind].buckets) == {
            Bucket("cabin", 1),
            Bucket("cottage", 1),
        }
        stats = found.facets[index.price].stats
        assert stats is not None and (stats.min, stats.max) == (90, 120)
        kinds = index.kind.terms(multi=True).select("apartment")
        found = ranked.facet(kinds, prices).execute()
        assert [hit.id for hit in found] == ["4"]
        assert set(found.facets[index.kind].buckets) == {
            Bucket("cabin", 1),
            Bucket("cottage", 1),
            Bucket("apartment", 0, True),
        }

    def test_facet_value_lookups_count_pinned_neighbours(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.VECTOR_NEAREST,
            Feature.RANKING_PINNED,
            Feature.FACET_SEARCH,
        )
        index = ConformancePlaceIndex
        nearest = index.embedding.nearest((1, 0, 0), k=1)
        ranked = search.query(Pinned(("3",), nearest))
        assert ranked.facet_values(index.kind, "c") == [
            Bucket("cabin", 1),
            Bucket("cottage", 1),
        ]
        selected = ranked.facet(index.price.ranges([(100, None)]).select((100, None)))
        assert selected.facet_values(index.kind, "c") == [Bucket("cottage", 1)]

    def test_hybrid_fuses_text_and_vector_rankings(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.VECTOR_HYBRID)
        index = ConformancePlaceIndex
        near_forest = index.embedding.nearest((0, 1, 0), k=4)
        # "sea" finds 1, 2, 4; the vector ranks 3 (forest) first.
        balanced = search.hybrid("sea", near_forest).execute()
        assert sorted(hit.id for hit in balanced) == ["1", "2", "3", "4"]
        assert balanced.total == 4
        text_only = search.hybrid("sea", near_forest, semantic_ratio=0).execute()
        assert [hit.id for hit in text_only] == ids(search.query("sea"))
        assert text_only.total == 3
        closest = index.embedding.nearest((0, 1, 0), k=1)
        vector_only = search.hybrid("sea", closest, semantic_ratio=1).execute()
        assert [hit.id for hit in vector_only] == ["3"]
        assert vector_only.total == 1
        filtered = search.hybrid("sea", near_forest).filter(index.kind == "apartment")
        assert sorted(ids(filtered)) == ["2", "4"]

    def test_engines_embed_text_for_nearest_and_hybrid_searches(
        self, backend: BaseBackend, alias: str
    ) -> None:
        if not os.environ.get("SIFT_TEST_ENGINE_EMBEDDING"):
            pytest.skip("set SIFT_TEST_ENGINE_EMBEDDING=1 (downloads a model)")
        index = ConformanceStoryIndex
        if "meaning" not in backend.engine_embedded(index):
            pytest.skip(f"{alias} doesn't embed in the engine")
        backend.setup(index)
        backend.clear(index).wait()
        backend.upsert(index, index.prepare_many(STORIES, embed=False)).wait(120)
        search = index.search().using(alias)
        nearest = search.query(index.meaning.nearest_text("a sleepy feline", k=2))
        assert sorted(hit.id for hit in nearest.execute()) == ["cat", "kitten"]
        mixed = search.hybrid(
            "markets", index.meaning.nearest_text("finance news"), semantic_ratio=0.5
        )
        assert mixed.execute().hits[0].id == "market"
        backend.clear(index).wait()
