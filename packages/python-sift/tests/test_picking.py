import asyncio
from dataclasses import replace

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.exceptions import InvalidCursor, UnsupportedFeature
from python_sift.query.cursor import Snapshot
from python_sift.query.search import Search
from python_sift.results import Bucket


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    size = sift.KeywordField(filterable=True, facetable=True)


class ShirtIndex(sift.Index):
    title = sift.TextField()
    brand = sift.KeywordField(filterable=True, facetable=True)
    available = sift.BooleanField(filterable=True)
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


def test_native_snapshot_id_passes_through_all_count_pages(monkeypatch):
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
    search = shirts(3).snapshot()
    first = asyncio.run(search.aexecute())
    assert used == [None, "pit-1", "pit-2", "pit-3", "pit-4"]
    assert first.spec.snapshot == Snapshot(id="pit-5")
    following = search.after(first.next_cursor).execute()
    assert used[5] == "pit-5"
    assert following.facets == first.facets
