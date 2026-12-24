"""Filters: ids, comparisons, lists, composition and lookups."""

import datetime as dt
from decimal import Decimal

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.exceptions import UnsupportedFeature
from python_sift.params import Range, SearchParams
from python_sift.query.nodes import DocumentIds, Node
from python_sift.query.search import Search
from python_sift.schema.fields import (
    BooleanField,
    DateField,
    DecimalField,
    GeoPoint,
    GeoPointField,
    IntegerField,
    KeywordField,
    ListField,
    TextField,
)
from python_sift.schema.index import Index
from python_sift.schema.objects import NestedField, Object
from python_sift.testing.base import ConformanceBase, Loaded, ids, requires
from python_sift.testing.documents import ConformanceEventIndex, ConformancePlaceIndex


class FilterConformance(ConformanceBase):
    def test_documents_are_filtered_and_excluded_by_id(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        assert sorted(ids(search.filter(DocumentIds(("1", "3"))))) == ["1", "3"]
        assert sorted(ids(search.exclude(DocumentIds(("1", "3"))))) == ["2", "4"]

    def test_comparisons_and_ranges_filter_numbers_dates_and_keywords(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        assert sorted(ids(search.filter(index.price >= 150))) == ["2", "4"]
        assert sorted(ids(search.filter(index.price.range(100, 160)))) == ["1", "4"]
        assert sorted(ids(search.filter(index.listed < dt.date(2026, 2, 15)))) == [
            "1",
            "2",
        ]
        assert sorted(ids(search.filter(index.kind != "apartment"))) == ["1", "3"]

    def test_datetimes_compare_as_moments_and_naive_ones_are_utc(
        self, events: Search[ConformanceEventIndex]
    ) -> None:
        index = ConformanceEventIndex
        nine_utc = dt.datetime(2026, 3, 1, 9)
        assert sorted(ids(events.filter(index.starts >= nine_utc))) == ["party", "talk"]
        assert ids(events.filter(index.starts.range(None, nine_utc))) == ["opening"]
        eight_utc = dt.datetime(
            2026, 3, 1, 9, tzinfo=dt.timezone(dt.timedelta(hours=1))
        )
        assert len(ids(events.filter(index.starts >= eight_utc))) == 3
        assert ids(events.order_by(index.starts.asc())) == ["opening", "talk", "party"]

        class EventParams(SearchParams):
            starts = Range(index.starts)

            class Meta:
                index = ConformanceEventIndex

        parsed = EventParams.parse({"starts_min": "2026-03-02"})
        assert ids(parsed.search(events)) == ["party"]

    def test_multi_valued_fields_match_any_of_their_values(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        assert sorted(ids(search.filter(index.amenities == "garden"))) == ["1", "3"]
        assert sorted(
            ids(search.filter(index.amenities.any_of(["fireplace", "wifi"])))
        ) == ["1", "2", "3"]

    def test_filters_combine_with_or_and_exclude(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        either = (index.kind == "cabin") | (index.price > 180)
        assert sorted(ids(search.filter(either))) == ["2", "3"]
        assert sorted(ids(search.exclude(index.kind == "apartment"))) == ["1", "3"]

    def test_exists_finds_documents_with_a_value(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        assert ids(search.exclude(index.location.exists())) == ["4"]

    def test_keyword_lookups_filter_like_expressions(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        assert sorted(ids(search.filter(kind__in=["cabin", "cottage"]))) == ["1", "3"]
        assert ids(search.filter(location__isnull=True)) == ["4"]

    def test_startswith_matches_keyword_prefixes(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.FILTER_STARTSWITH)
        index = ConformancePlaceIndex
        assert sorted(ids(search.filter(index.kind.startswith("ca")))) == ["3"]

    def test_filters_take_values_of_every_type(
        self, search: Search[ConformancePlaceIndex]
    ) -> None:
        index = ConformancePlaceIndex
        assert ids(search.filter(index.listed == dt.date(2026, 2, 20))) == ["3"]
        assert ids(search.filter(index.price.any_of([90, 200]))) in (
            ["2", "3"],
            ["3", "2"],
        )
        assert sorted(ids(search.filter(index.amenities != "wifi"))) == ["3", "4"]

    def test_a_negation_finds_exactly_the_other_documents(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        search = loaded.ensure(backend, Rooms, ROOMS)
        everything = {str(row["id"]) for row in ROOMS}
        dear, small = Rooms.price >= 100, Rooms.beds < 2
        cases: dict[str, tuple[Node, set[str]]] = {
            "at least": (dear, {"suite"}),
            "less": (Rooms.price < 100, {"single"}),
            "decimal": (Rooms.rating > Decimal("8.5"), {"suite"}),
            "day": (Rooms.opened <= dt.date(2026, 1, 1), {"single"}),
            "range": (Rooms.price.range(50, 150), {"single", "suite"}),
            "equal": (Rooms.kind == "suite", {"suite"}),
            "not equal": (Rooms.kind != "suite", {"single", "bare", "unpriced"}),
            "any of": (Rooms.kind.any_of(["suite", "single"]), {"suite", "single"}),
            "exists": (Rooms.price.exists(), {"suite", "single"}),
            "list": (Rooms.tags == "sea", {"suite", "unpriced"}),
            "flag": (Rooms.free == True, {"single"}),  # noqa: E712 - a query expression
            "and": (dear & (Rooms.kind == "suite"), {"suite"}),
            "and, one missing": ((Rooms.kind == "attic") & dear, set()),
            "or": (dear | small, {"suite", "single"}),
            "negated part": (~dear & (Rooms.tags == "sea"), {"unpriced"}),
            "negated either": (~(dear | small), {"bare", "unpriced"}),
            "negated both": (~(dear & small), everything),
            "deep": (~(~dear | (Rooms.kind == "attic")), {"suite"}),
        }
        if backend.features.has(Feature.FILTER_STARTSWITH):
            cases["starts with"] = (Rooms.kind.startswith("s"), {"suite", "single"})
        for name, (condition, matching) in cases.items():
            others = everything - matching
            assert set(ids(search.filter(condition))) == matching, name
            assert set(ids(search.filter(~condition))) == others, name
            assert set(ids(search.exclude(condition))) == others, name
            assert set(ids(search.filter(~~condition))) == matching, name

    def test_negated_places_and_elements_keep_documents_without_any(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        search = loaded.ensure(backend, Rooms, ROOMS)
        everything = {str(row["id"]) for row in ROOMS}
        beds = Rooms.furniture
        corners = [
            GeoPoint(lat, lon) for lat, lon in ((52, 4), (52, 6), (53, 6), (53, 4))
        ]
        cases: list[tuple[Feature, Node, set[str]]] = [
            (
                Feature.FILTER_GEO,
                Rooms.place.within(GeoPoint(52.37, 4.89), km=20),
                {"suite"},
            ),
            (
                Feature.FILTER_GEO_POLYGON,
                Rooms.place.within_polygon(corners),
                {"suite"},
            ),
            (
                Feature.FILTER_NESTED,
                beds.match((beds.kind == "bed") & (beds.width >= 160)),
                {"suite"},
            ),
            # The single's bed has no width, so it isn't at least 160 wide.
            (
                Feature.FILTER_NESTED,
                beds.match((beds.kind == "bed") & ~(beds.width >= 160)),
                {"single"},
            ),
            (
                Feature.FILTER_NESTED,
                beds.match(~((beds.kind == "bed") & (beds.width >= 160))),
                {"suite", "single"},
            ),
        ]
        for feature, condition, matching in cases:
            if not backend.features.has(feature):
                continue
            for one, expected in (
                (condition, matching),
                (~condition, everything - matching),
                (~(condition & (Rooms.price >= 1)), everything - matching),
            ):
                try:
                    found = ids(search.filter(one))
                except UnsupportedFeature:
                    # Typesense filters have no NOT for these.
                    assert backend.family == "typesense"
                    continue
                assert set(found) == expected, one


class Furniture(Object):
    kind = KeywordField(filterable=True)
    width = IntegerField(filterable=True, null=True)


class Rooms(Index):
    """Rooms that each lack other values."""

    title = TextField()
    kind = KeywordField(filterable=True, null=True)
    price = IntegerField(filterable=True, sortable=True, null=True)
    beds = IntegerField(filterable=True, null=True)
    rating = DecimalField(filterable=True, null=True)
    opened = DateField(filterable=True, null=True)
    free = BooleanField(filterable=True, null=True)
    tags = ListField(KeywordField(), filterable=True)
    place = GeoPointField(filterable=True, null=True)
    furniture = NestedField(Furniture)

    class Meta:
        name = "sift_rooms"


ROOMS: list[dict[str, object]] = [
    {
        "id": "suite",
        "title": "Suite",
        "kind": "suite",
        "price": 150,
        "beds": 2,
        "rating": Decimal("9.1"),
        "opened": dt.date(2026, 3, 1),
        "free": False,
        "tags": ["sea", "bath"],
        "place": GeoPoint(52.37, 4.89),
        "furniture": [{"kind": "bed", "width": 180}, {"kind": "desk", "width": 90}],
    },
    {
        "id": "single",
        "title": "Single",
        "kind": "single",
        "price": 60,
        "beds": 1,
        "rating": Decimal("7.5"),
        "opened": dt.date(2025, 3, 1),
        "free": True,
        "tags": [],
        "place": GeoPoint(48.85, 2.35),
        "furniture": [{"kind": "bed", "width": None}],
    },
    {"id": "bare", "title": "Bare", "tags": [], "furniture": []},
    {
        "id": "unpriced",
        "title": "Unpriced",
        "kind": "attic",
        "tags": ["sea"],
        "furniture": [],
    },
]
