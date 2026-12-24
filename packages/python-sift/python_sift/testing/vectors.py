"""Vector and hybrid search."""

import os

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.query.search import Search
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
