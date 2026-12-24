import asyncio
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.backends.memory import MemoryBackend
from python_sift.exceptions import InvalidCursor, UnsupportedFeature
from python_sift.query import picking
from python_sift.query.cursor import Snapshot
from python_sift.query.search import Search
from python_sift.results import Bucket, Results


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)


class ShirtIndex(sift.Index):
    title = sift.TextField()
    brand = sift.KeywordField(filterable=True, facetable=True)
    available = sift.BooleanField(filterable=True)
    popularity = sift.IntegerField(filterable=True)
    embedding = sift.VectorField(dims=2)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "picked_shirts"


def shirts(red: int) -> Search[ShirtIndex]:
    def shirt(number: int, color: str, size: str):
        return {
            "id": f"{number:06}",
            "title": "Summer shirt",
            "available": True,
            "brand": "local",
            "popularity": 100 if color == "blue" else 1,
            "embedding": (1.0, 0.0),
            "variants": [{"color": color, "size": size}] * 2
            + [{"color": "white", "size": "XS"}],
        }

    indexing.update(
        ShirtIndex,
        [
            *(shirt(number, "red", "M") for number in range(red)),
            shirt(red, "blue", "M"),
            shirt(red + 1, "red", "L"),
            {**shirt(red + 2, "red", "M"), "available": False},
            {**shirt(red + 3, "red", "M"), "brand": "imported"},
            {**shirt(red + 4, "red", "M"), "title": "Jacket"},
        ],
    )
    variants = ShirtIndex.variants
    return (
        ShirtIndex.search("shirt")
        .filter(available=True)
        .pick_within(variants)
        .facet(
            variants.color.terms(multi=True).select("red", "green"),
            variants.size.terms(multi=True).select("M"),
            ShirtIndex.brand.terms().select("local"),
        )
        .only(ShirtIndex.title)
        .page(1, size=1)
    )


@pytest.mark.parametrize("asynchronous", [False, True])
def test_counts_include_late_values_and_only_matching_variants(asynchronous):
    search = shirts(1001).page(2)
    found = asyncio.run(search.aexecute()) if asynchronous else search.execute()
    assert found.total == 1001
    assert [hit.id for hit in found] == ["000001"]
    variants = ShirtIndex.variants
    assert found.facets[variants.color].buckets == (
        Bucket("red", 1001, True),
        Bucket("blue", 1),
        Bucket("green", 0, True),
    )
    assert found.facets[variants.size].buckets == (
        Bucket("M", 1001, True),
        Bucket("L", 1),
    )


def test_facet_value_search_checks_matching_elements_before_slicing():
    search = shirts(1001).page(2)
    variants = ShirtIndex.variants
    assert search.facet_values(variants.color, "w") == []
    assert search.facet_values(variants.color, "r") == [Bucket("red", 1001)]
    assert asyncio.run(search.afacet_values(variants.color, "b", size=1)) == [
        Bucket("blue", 1)
    ]
    split = search.facet(variants.size.terms(multi=True).select("XS"))
    assert split.facet_values(ShirtIndex.brand, "l") == []


def test_numbered_pages_fit_even_when_the_last_batch_would_cross_the_limit():
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {Feature.PAGINATION_CURSOR},
        limits=Limits(max_total_hits=5, max_page_size=3),
    )
    results = shirts(4).execute()
    assert results.facets[ShirtIndex.variants.size].buckets[-1] == Bucket("L", 1)
    with pytest.raises(UnsupportedFeature, match=r"pick_within.*5"):
        shirts(5).execute()


def test_an_odd_paging_limit_needs_only_one_small_remainder(monkeypatch):
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {Feature.PAGINATION_CURSOR},
        limits=Limits(max_total_hits=1999),
    )
    execute = backend._execute
    sizes = []

    def recorded(index, spec):
        if spec.fields == ("variants",):
            sizes.append(spec.page_size)
            assert len(sizes) <= 6
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    results = shirts(1998).execute()
    assert results.facets[ShirtIndex.variants.size].buckets[-1] == Bucket("L", 1)
    assert sizes == [999, 999, 1] * 2


def test_a_facet_over_budget_is_refused_after_its_first_page(monkeypatch):
    monkeypatch.setattr(picking, "MAX_HITS", 3)
    backend = backends["default"]
    backend.features = replace(backend.features, limits=Limits(max_page_size=2))
    execute = backend._execute
    pages = []

    def recorded(index, spec):
        if spec.fields == ("variants",):
            pages.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", recorded)
    search = shirts(3)
    with pytest.raises(
        UnsupportedFeature, match=r"pick_within.*over 3 matches.*filters"
    ):
        search.execute()
    assert len(pages) == 1
    with pytest.raises(UnsupportedFeature, match="over 3 matches"):
        asyncio.run(search.aexecute())


def test_inconsistent_cached_pages_are_counted_again_without_the_cache():
    class Store:
        def __init__(self) -> None:
            self.data: dict[str, Any] = {}

        def get(self, key: str) -> Any:
            return self.data.get(key)

        def set(self, key: str, value: Any, timeout: float | None) -> None:
            self.data[key] = value

    backend = backends["default"]
    assert isinstance(backend, MemoryBackend)
    backend.features = replace(backend.features, limits=Limits(max_page_size=2))
    store: Any = Store()
    backend.cache = sift.ResultCache(store=store)
    search = shirts(3)
    search.execute()
    # Only the first count pages are still cached after an external write.
    for key, value in list(store.data.items()):
        if isinstance(value, Results) and value.spec.after is not None:
            del store.data[key]
    del backend.documents(ShirtIndex)["000000"]
    found = search.execute()
    assert found.facets[ShirtIndex.variants.color].buckets[0] == Bucket("red", 2, True)
    assert found.facets[ShirtIndex.variants.size].buckets[0] == Bucket("M", 2, True)


def test_boosts_do_not_change_which_nearest_product_counts():
    nearest = ShirtIndex.embedding.nearest((1, 0), k=1)
    search = shirts(3).query(nearest).boost(ShirtIndex.popularity)
    colors = search.execute().facets[ShirtIndex.variants.color].buckets
    assert colors == (Bucket("red", 1, True), Bucket("green", 0, True))


def test_a_short_nearest_page_is_not_assumed_to_be_the_end(monkeypatch):
    backend = backends["default"]
    execute = backend._execute

    def candidates(index, spec):
        found = execute(index, spec)
        return replace(found, total=found.total + 1)

    monkeypatch.setattr(backend, "_execute", candidates)
    search = shirts(3).query(ShirtIndex.embedding.nearest((1, 0), k=1))
    with pytest.raises(UnsupportedFeature, match=r"pick_within.*nearest.*text-only"):
        search.execute()


@pytest.mark.parametrize("with_size", [False, True])
def test_hybrid_facet_lookup_includes_vector_only_candidates(with_size):
    variants = ShirtIndex.variants
    search = shirts(3).hybrid("shirt", ShirtIndex.embedding.nearest((1, 0), k=10))
    if not with_size:
        search = search.facet(variants.size.terms(multi=True))
    shown = search.execute().facets[variants.color].buckets
    expected = 4 if with_size else 5
    assert Bucket("red", expected, True) in shown
    assert search.facet_values(variants.color, "r") == [Bucket("red", expected)]


def test_hybrid_counts_include_candidates_beyond_the_first_page(monkeypatch):
    monkeypatch.setattr(picking, "FACET_SCAN", 2)
    search = shirts(3).hybrid("shirt", ShirtIndex.embedding.nearest((1, 0), k=3))
    colors = search.execute().facets[ShirtIndex.variants.color].buckets
    assert colors[:2] == (Bucket("red", 3, True), Bucket("blue", 1))


@pytest.mark.parametrize("hybrid", [False, True])
def test_inexact_vector_counts_explain_how_to_get_exact_counts(monkeypatch, hybrid):
    backend = backends["default"]
    execute = backend.execute
    vector = ShirtIndex.embedding.nearest((1, 0), k=2)
    search = shirts(3)
    search = search.hybrid("shirt", vector) if hybrid else search.query(vector)

    def estimated(index, spec):
        found = execute(index, spec)
        if spec.fields == ("variants",) and spec.query == search.spec.query:
            return replace(found, total_is_exact=False)
        return found

    monkeypatch.setattr(backend, "execute", estimated)
    kind = "hybrid" if hybrid else "nearest"
    with pytest.raises(UnsupportedFeature, match=rf"pick_within.*{kind}.*text-only"):
        search.execute()


@pytest.mark.parametrize("problem", ["inexact", "short", "duplicate", "changed"])
def test_incomplete_count_pages_are_refused(monkeypatch, problem):
    backend = backends["default"]
    backend.features = replace(backend.features, limits=Limits(max_page_size=2))
    execute = backend._execute

    def incomplete(index, spec):
        found = execute(index, spec)
        if spec.fields != ("variants",) or spec.after is None:
            return found
        if problem == "inexact":
            return replace(found, total_is_exact=False)
        if problem == "short":
            return replace(found, hits=())
        if problem == "duplicate":
            return execute(index, replace(spec, after=None))
        return replace(found, total=found.total + 1)

    monkeypatch.setattr(backend, "_execute", incomplete)
    with pytest.raises(UnsupportedFeature, match="pick_within"):
        shirts(3).execute()


def test_emulated_snapshots_keep_the_counts_and_their_facet_choices():
    search = shirts(3)
    first = search.snapshot().execute()
    assert first.next_cursor is not None
    indexing.delete(ShirtIndex, ["000003"])
    assert search.execute().facets != first.facets
    following = asyncio.run(search.after(first.next_cursor).aexecute())
    assert [hit.id for hit in following] == ["000001"]
    assert following.facets == first.facets
    changed = ShirtIndex.variants.size.terms(size=1, multi=True).select("M")
    with pytest.raises(InvalidCursor, match="another search"):
        search.facet(changed).after(first.next_cursor).execute()
    assert first.spec.snapshot is not None
    backends["default"].close_snapshot(first.spec.snapshot)


@pytest.fixture
def snapshot_ids(monkeypatch):
    backend = backends["default"]
    backend.features = replace(
        backend.features,
        supported=backend.features.supported | {Feature.PAGINATION_SNAPSHOT},
        limits=Limits(max_total_hits=2),
    )
    execute = backend._execute
    used = []

    def rotated(index, spec):
        assert spec.snapshot is not None
        used.append(spec.snapshot.id)
        found = execute(index, spec)
        page = replace(spec, snapshot=Snapshot(id=f"pit-{len(used)}"))
        return replace(found, spec=page)

    monkeypatch.setattr(backend, "_execute", rotated)
    return used


def test_native_snapshot_id_passes_through_all_count_pages(snapshot_ids):
    used = snapshot_ids
    search = shirts(3).snapshot()
    first = asyncio.run(search.aexecute())
    assert used == [None, "pit-1", "pit-2", "pit-3", "pit-4"]
    assert first.spec.snapshot == Snapshot(id="pit-5")
    following = search.after(first.next_cursor).execute()
    assert used[5] == "pit-5"
    assert following.facets == first.facets


def test_count_retries_use_the_latest_snapshot_id(monkeypatch, snapshot_ids):
    backend = backends["default"]
    execute = backend._execute

    def mismatch(index, spec):
        found = execute(index, spec)
        return replace(found, hits=()) if len(snapshot_ids) == 3 else found

    monkeypatch.setattr(backend, "_execute", mismatch)
    first = shirts(3).snapshot().execute()
    assert snapshot_ids == [None, *(f"pit-{n}" for n in range(1, 7))]
    assert first.spec.snapshot == Snapshot(id="pit-7")


@pytest.mark.parametrize("resume", [False, True])
def test_failed_counts_close_only_the_snapshot_they_opened(
    monkeypatch, snapshot_ids, resume
):
    backend = backends["default"]
    search = shirts(3).snapshot()
    if resume:
        search = search.after(search.execute().next_cursor)
    execute = backend._execute
    closed = []

    def incomplete(index, spec):
        found = execute(index, spec)
        if spec.after is not None and spec.fields == ("variants",):
            return replace(found, total_is_exact=False)
        return found

    monkeypatch.setattr(backend, "_execute", incomplete)
    monkeypatch.setattr(backend, "close_snapshot", closed.append)
    with pytest.raises(UnsupportedFeature, match="inexact total"):
        asyncio.run(search.aexecute())
    assert closed == ([] if resume else [Snapshot(id="pit-3")])
