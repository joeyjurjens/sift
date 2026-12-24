"""Geo filters and sorting by distance."""

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Support
from python_sift.query.nodes import Match
from python_sift.query.search import Search
from python_sift.schema.fields import GeoPoint
from python_sift.testing.base import ConformanceBase, Loaded, ids, requires, run_async
from python_sift.testing.documents import PLACES, ConformancePlaceIndex


class GeoConformance(ConformanceBase):
    @pytest.mark.usefixtures("changes_places")
    def test_combined_distance_order_is_stable_inside_one_metre(
        self, backend: BaseBackend, loaded: Loaded, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from python_sift.query import minimum

        if backend.family != "meilisearch":
            return
        index = ConformancePlaceIndex
        rows = [
            {**place, "location": GeoPoint(0.0, lon)}
            for place, lon in zip(
                PLACES, (0.001006, 0.001003, 0.001000, 0.001003), strict=True
            )
        ]
        loaded.changed(index)
        search = loaded.ensure(backend, index, rows).query(
            Match("sea forest", at_least=1)
        )
        distance = index.location.by_distance(GeoPoint(0.0, 0.0))
        ranked = search.only(index.title).order_by(distance, index.price.asc())
        for size in (2, 3, 1000):
            monkeypatch.setattr(minimum, "MAX_IDS", size)
            assert ids(ranked) == ["3", "4", "2", "1"]
            assert ids(ranked.page(2, size=2)) == ["2", "1"]

    def test_combined_matches_follow_engine_text_and_distance_order_across_batches(
        self,
        backend: BaseBackend,
        search: Search[ConformancePlaceIndex],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from python_sift.query import minimum

        requires(backend, Feature.SORT_GEO_DISTANCE, Feature.TEXT_MINIMUM_MATCH)
        if backend.features.support(Feature.TEXT_MINIMUM_MATCH) is not Support.EMULATED:
            return
        index = ConformancePlaceIndex
        monkeypatch.setattr(minimum, "MAX_IDS", 2)
        for order in (
            index.location.by_distance(GeoPoint(52.09, 5.12)),
            index.kind.desc(),
        ):
            expected = ids(search.order_by(order))
            ranked = (
                search.query(Match("sea forest", at_least=1))
                .order_by(order)
                .only(index.title)
            )
            first = ranked.page(1, size=2).execute()
            assert first.next_cursor
            second = run_async(
                backend, ranked.page(1, size=2).after(first.next_cursor).aexecute()
            )
            assert [hit.id for hit in (*first.hits, *second.hits)] == expected

    def test_geo_distance_finds_places_within_a_radius(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FILTER_GEO)
        index = ConformancePlaceIndex
        amsterdam = GeoPoint(52.37, 4.90)
        assert ids(search.filter(index.location.within(amsterdam, km=5))) == ["1"]

    def test_geo_bounding_box_finds_places_inside_even_across_the_antimeridian(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FILTER_GEO)
        index = ConformancePlaceIndex
        box = index.location.within_box(GeoPoint(52.5, 4.8), GeoPoint(52.0, 5.2))
        assert sorted(ids(search.filter(box))) == ["1", "3"]
        assert ids(search.filter(box, index.kind == "cabin")) == ["3"]
        # From 170 east across the antimeridian to 10 east: the Netherlands too.
        wrapping = index.location.within_box(GeoPoint(53, 170), GeoPoint(51, 10))
        assert sorted(ids(search.filter(wrapping))) == ["1", "2", "3"]

    def test_geo_polygon_finds_places_inside_open_or_closed_shapes(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FILTER_GEO_POLYGON)
        index = ConformancePlaceIndex
        # An L shape around Amsterdam (1) and Rotterdam (2), not Utrecht (3).
        corners = [
            (52.6, 4.3),
            (52.6, 5.0),
            (52.2, 5.0),
            (52.2, 4.7),
            (51.8, 4.7),
            (51.8, 4.3),
        ]
        shape = index.location.within_polygon([GeoPoint(*c) for c in corners])
        assert sorted(ids(search.filter(shape))) == ["1", "2"]
        around = [
            GeoPoint(52.6, 4.7),
            GeoPoint(52.6, 5.3),
            GeoPoint(52.0, 5.3),
            GeoPoint(52.2, 4.8),
        ]
        closed = index.location.within_polygon([*around, around[0]])
        assert sorted(ids(search.filter(closed))) == ["1", "3"]
        assert ids(search.filter(closed, index.kind == "cabin")) == ["3"]

    def test_sorting_by_distance_puts_places_without_one_last(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.SORT_GEO_DISTANCE)
        index = ConformancePlaceIndex
        utrecht = GeoPoint(52.09, 5.12)
        nearest = search.order_by(index.location.by_distance(utrecht))
        assert ids(nearest) == ["3", "1", "2", "4"], "no location sorts last"
        located = search.filter(index.location.exists())
        farthest = located.order_by(
            index.location.by_distance(utrecht, descending=True)
        )
        assert ids(farthest) == ["2", "1", "3"]
        assert ids(nearest.query("sea")) == ["1", "2", "4"]
