import asyncio
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.query import picking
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


def test_boosts_do_not_change_which_nearest_product_counts():
    nearest = ShirtIndex.embedding.nearest((1, 0), k=1)
    search = shirts(3).query(nearest).boost(ShirtIndex.popularity)
    colors = search.execute().facets[ShirtIndex.variants.color].buckets
    assert colors == (Bucket("red", 1, True), Bucket("green", 0, True))


def test_ranking_rules_only_reach_the_search_for_the_hits():
    plan = picking.plan(shirts(3))
    assert plan is not None
    assert plan.main.spec.ranked
    assert not plan.counting.spec.ranked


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


@pytest.mark.parametrize("red", [3, 1500])
def test_counting_takes_as_many_searches_for_any_number_of_matches(monkeypatch, red):
    backend = backends["default"]
    execute = backend._execute
    asked: list[Any] = []

    def recorded(index, spec):
        asked.append(spec)
        return execute(index, spec)

    search = shirts(red)
    monkeypatch.setattr(backend, "_execute", recorded)
    found = search.execute()
    assert found.facets[ShirtIndex.variants.color].buckets[0].count == red
    # The hits, and each of the two facets' values and then their counts.
    assert len(asked) == 5
    assert all(spec.page_size == 1 for spec in asked)


def test_hybrid_counts_are_of_the_text_side():
    near = ShirtIndex.embedding.nearest((1, 0), k=10)
    colors = shirts(3).hybrid("shirt", near).execute()
    buckets = colors.facets[ShirtIndex.variants.color].buckets
    assert buckets[:2] == (Bucket("red", 3, True), Bucket("blue", 1))


def test_a_snapshot_id_passes_through_all_counts(monkeypatch, snapshot_ids):
    search = shirts(3).snapshot()
    first = asyncio.run(search.aexecute())
    assert snapshot_ids == [None, *(f"pit-{n}" for n in range(1, 5))]
    assert first.spec.snapshot == Snapshot(id="pit-5")
    following = search.after(first.next_cursor).execute()
    assert snapshot_ids[5] == "pit-5"
    assert following.facets == first.facets


@pytest.mark.parametrize("resume", [False, True])
def test_failed_counts_close_only_the_snapshot_they_opened(
    monkeypatch, snapshot_ids, resume
):
    backend = backends["default"]
    search = shirts(3).snapshot()
    if resume:
        search = search.after(search.execute().next_cursor)
    snapshot_ids.clear()
    execute = backend._execute
    closed: list[Any] = []

    def failing(index, spec):
        if len(snapshot_ids) == 2:
            raise ConnectionError("down")
        return execute(index, spec)

    monkeypatch.setattr(backend, "_execute", failing)
    monkeypatch.setattr(backend, "close_snapshot", closed.append)
    with pytest.raises(ConnectionError, match="down"):
        asyncio.run(search.aexecute())
    assert closed == ([] if resume else [Snapshot(id="pit-2")])


def test_a_calendar_with_too_many_buckets_is_refused_not_cut_off():
    import datetime as dt

    class Slot(sift.Object):
        kind = sift.KeywordField(filterable=True, facetable=True)
        day = sift.DateField(filterable=True, facetable=True)

    class Venue(sift.Index):
        slots = sift.NestedField(Slot)

        class Meta:
            name = "picked_venues"

    first = dt.date(2026, 1, 1)
    days = [first + dt.timedelta(days=n) for n in range(150)]
    rows = [{"id": n, "slots": [{"kind": "a", "day": d}]} for n, d in enumerate(days)]
    indexing.update(Venue, rows)
    slots = Venue.slots
    search = Venue.search().pick_within(slots)
    kind = slots.kind.terms(multi=True).select("a")
    daily = search.facet(kind, slots.day.histogram(interval=sift.CalendarInterval.DAY))
    with pytest.raises(sift.UnsupportedFeature, match="more than 100 buckets"):
        daily.execute()
    monthly = search.facet(
        kind, slots.day.histogram(interval=sift.CalendarInterval.MONTH)
    ).execute()
    assert sum(b.count for b in monthly.facets[slots.day].buckets) == 150
