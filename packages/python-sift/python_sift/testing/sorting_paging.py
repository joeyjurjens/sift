"""Sorting, pages, cursors, snapshots and scans."""

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.exceptions import InvalidCursor
from python_sift.query.search import Search
from python_sift.query.sorting import score
from python_sift.testing.base import ConformanceBase, aids, ids, requires, run_async
from python_sift.testing.documents import PLACES, ConformancePlaceIndex


class SortingPagingConformance(ConformanceBase):
    def test_sorted_pages_split_the_hits_and_keep_the_total(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        ordered = search.order_by(ConformancePlaceIndex.price.desc())
        assert ids(ordered.page(1, size=2)) == ["2", "4"]
        second = ordered.page(2, size=2).execute()
        assert [hit.id for hit in second] == ["1", "3"]
        assert second.total == 4

    def test_sorting_by_score_puts_the_best_match_first(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        assert ids(search.query("sea").order_by(score.desc()))[0] == "4"

    def _walk(self, search: Search[ConformancePlaceIndex], size: int) -> list[str]:
        """All hit ids, fetched page by page with cursors."""
        seen: list[str] = []
        cursor = None
        for _ in range(10):
            results = search.page(1, size=size).after(cursor).execute()
            seen += [hit.id for hit in results]
            cursor = results.next_cursor
            if cursor is None:
                break
        return seen

    def test_cursor_pagination_walks_every_hit_once(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        for ordered in (
            search.order_by(index.price.desc()),
            search.order_by(index.kind.asc(), index.price.desc()),
            search.order_by(index.listed.asc()),
            search,
        ):
            everything = [hit.id for hit in ordered.page(1, size=10).execute()]
            assert self._walk(ordered, 1) == everything
            assert self._walk(ordered, 3) == everything

    def test_cursor_pagination_walks_every_hit_once_async_too(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        ordered = search.order_by(index.kind.asc(), index.price.desc())

        async def walk() -> list[str]:
            seen: list[str] = []
            cursor = None
            for _ in range(10):
                results = await ordered.page(1, size=1).after(cursor).aexecute()
                seen += [hit.id for hit in results]
                assert results.total == 4
                cursor = results.next_cursor
                if cursor is None:
                    break
            return seen

        assert run_async(backend, walk()) == ["2", "4", "3", "1"]

    def test_cursor_pagination_walks_the_relevance_order(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR_BY_RELEVANCE, Feature.TEXT_MATCH)
        ranked = search.query("sea")
        everything = [hit.id for hit in ranked.page(1, size=10).execute()]
        assert self._walk(ranked, 1) == everything

    def test_cursor_pagination_ordered_by_boosts_alone(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR_BY_RELEVANCE, Feature.RANKING_BOOST)
        boosted = search.boost(ConformancePlaceIndex.price)
        everything = [hit.id for hit in boosted.page(1, size=10).execute()]
        assert everything == ["2", "4", "1", "3"]
        assert self._walk(boosted, 1) == everything
        assert self._walk(boosted, 3) == everything

    def test_cursor_pages_keep_the_total_and_facet_counts(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        ordered = search.order_by(index.price.desc()).facet(index.kind.terms())
        first = ordered.page(1, size=2).execute()
        second = ordered.page(1, size=2).after(first.next_cursor).execute()
        assert [hit.id for hit in second] == ["1", "3"]
        assert second.total == first.total == 4
        counts = {b.value: b.count for b in second.facets[index.kind].buckets}
        assert counts == {"apartment": 2, "cabin": 1, "cottage": 1}

    def test_boosted_cursor_keeps_selections_across_page_sizes(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(
            backend,
            Feature.PAGINATION_CURSOR_BY_RELEVANCE,
            Feature.RANKING_BOOST,
            Feature.FACET_TERMS,
        )
        index = ConformancePlaceIndex
        chosen = search.facet(index.kind.terms().select("apartment", "cabin")).boost(
            index.price
        )
        first = chosen.page(1, size=1).execute()
        assert [hit.id for hit in first] == ["2"]
        more = chosen.page(1, size=2).after(first.next_cursor)
        assert [hit.id for hit in more.execute()] == ["4", "3"]
        assert run_async(backend, aids(more)) == ["4", "3"]

    def test_cursors_must_match_the_sort(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        cursor = (
            search.order_by(index.price.desc()).page(1, size=1).execute().next_cursor
        )
        with pytest.raises(InvalidCursor):
            search.order_by(index.price.asc()).after(cursor).page(1, size=1).execute()
        with pytest.raises(InvalidCursor):
            search.after("not a cursor")

    @pytest.mark.usefixtures("changes_places")
    def test_snapshot_pages_ignore_later_writes(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_SNAPSHOT)
        index = ConformancePlaceIndex
        ordered = search.order_by(index.price.asc()).snapshot().page(1, size=2)
        first = ordered.execute()
        assert [hit.id for hit in first] == ["3", "1"]
        cursor = first.next_cursor
        assert cursor is not None
        # Between pages: a new place that would sort next, and a deleted one.
        added = {**PLACES[0], "id": 99, "price": 130}
        backend.upsert(index, [index.prepare(added)]).wait()
        backend.delete(index, ["2"]).wait()
        second = ordered.after(cursor).execute()
        assert [hit.id for hit in second] == ["4", "2"]
        assert second.spec.snapshot is not None
        backend.close_snapshot(second.spec.snapshot)
        # Without a snapshot, the same walk sees the writes.
        live = search.order_by(index.price.asc()).page(1, size=2)
        assert [hit.id for hit in live.after(live.execute().next_cursor).execute()] == [
            "99",
            "4",
        ]

    def test_scan_returns_every_hit(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR)
        index = ConformancePlaceIndex
        scanned = [hit.id for hit in search.order_by(index.price.asc()).scan(size=3)]
        assert scanned == ["3", "1", "4", "2"]
        assert sorted(hit.id for hit in search.scan(size=3)) == ["1", "2", "3", "4"]
        filtered = search.filter(index.kind == "apartment").order_by(index.price.desc())
        assert [hit.id for hit in filtered.scan(size=1)] == ["2", "4"]

        async def collect() -> list[str]:
            return [
                hit.id async for hit in search.order_by(index.price.asc()).ascan(size=2)
            ]

        assert run_async(backend, collect()) == ["3", "1", "4", "2"]

    def test_scan_keeps_ticked_facet_values(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.PAGINATION_CURSOR, Feature.FACET_TERMS)
        index = ConformancePlaceIndex
        apartments = search.facet(index.kind.terms().select("apartment")).order_by(
            index.price.asc()
        )
        assert [hit.id for hit in apartments.scan(size=1)] == ["4", "2"]
        if backend.features.has(Feature.FACET_RANGES):
            cheap = search.facet(
                index.price.ranges([(None, 130), (130, None)]).select((None, 130))
            )
            assert sorted(
                hit.id for hit in cheap.order_by(index.price.asc()).scan(size=1)
            ) == ["1", "3"]

        async def collect() -> list[str]:
            return [hit.id async for hit in apartments.ascan(size=1)]

        assert run_async(backend, collect()) == ["4", "2"]
