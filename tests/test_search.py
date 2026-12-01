import asyncio
import datetime as dt

import pytest

import django_sift as sift
from django_sift.core import indexing
from django_sift.core.backends.memory import FilterCompiler
from django_sift.core.query import (
    And,
    AnyOf,
    Compare,
    Comparison,
    Exists,
    FieldBoost,
    FieldNode,
    Not,
    Range,
    StartsWith,
    lookups,
)
from django_sift.core.registry import Registry

PLACES = [
    {
        "id": 1,
        "title": "Seaside cottage",
        "body": "A quiet cottage by the sea with a garden",
        "kind": "cottage",
        "amenities": ["wifi", "garden"],
        "price": 120,
        "listed": dt.date(2026, 1, 5),
        "location": sift.GeoPoint(52.37, 4.89),
    },
    {
        "id": 2,
        "title": "City loft",
        "body": "Modern loft in the city centre, close to the sea",
        "kind": "apartment",
        "amenities": ["wifi"],
        "price": 200,
        "listed": dt.date(2026, 2, 10),
        "location": sift.GeoPoint(51.92, 4.48),
    },
    {
        "id": 3,
        "title": "Forest cabin",
        "body": "Remote cabin in the forest",
        "kind": "cabin",
        "amenities": ["fireplace", "garden"],
        "price": 90,
        "listed": dt.date(2026, 2, 20),
        "location": sift.GeoPoint(52.09, 5.12),
    },
    {
        "id": 4,
        "title": "Sea view apartment",
        "body": "Apartment with sea view",
        "kind": "apartment",
        "amenities": [],
        "price": 150,
        "listed": dt.date(2026, 3, 1),
        "location": None,
    },
]


class PlaceIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    kind = sift.KeywordField(filterable=True, facetable=True, sortable=True)
    amenities = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    listed = sift.DateField(filterable=True, facetable=True, sortable=True)
    location = sift.GeoPointField(filterable=True)
    internal_note = sift.KeywordField()

    class Meta:
        name = "places"

    @classmethod
    def get_documents(cls):
        return PLACES


@pytest.fixture
def indexed():
    indexing.update(PlaceIndex)


def ids(results):
    return [hit.id for hit in results]


class TestExpressions:
    def test_typed_comparisons_build_nodes(self):
        assert (PlaceIndex.kind == "cabin") == Compare("kind", Comparison.EQ, "cabin")
        assert (PlaceIndex.price >= 100) == Compare("price", Comparison.GTE, 100)
        assert PlaceIndex.kind.startswith("ca") == StartsWith("kind", "ca")
        assert PlaceIndex.amenities.any_of(["wifi"]) == AnyOf("amenities", ("wifi",))

    def test_operators_compose_and_flatten(self):
        node = (
            (PlaceIndex.kind == "a") & (PlaceIndex.price > 1) & (PlaceIndex.price < 9)
        )
        assert isinstance(node, And)
        assert len(node.children) == 3
        assert ~~(PlaceIndex.kind == "a") == (PlaceIndex.kind == "a")
        assert isinstance(~(PlaceIndex.kind == "a"), Not)

    def test_keyword_lookups_match_typed_expressions(self):
        assert sift.Q(price__gte=100) == (PlaceIndex.price >= 100)
        assert sift.Q(kind="cabin") == (PlaceIndex.kind == "cabin")
        assert sift.Q(kind__startswith="ca") == PlaceIndex.kind.startswith("ca")
        assert sift.Q(price__range=(1, 9)) == PlaceIndex.price.range(1, 9)
        assert sift.Q(kind__isnull=True) == Not(Exists("kind"))

    def test_unknown_lookup_lists_available_ones(self):
        with pytest.raises(sift.FieldError, match="Available: .*gte.*startswith"):
            sift.Q(price__around=100)

    def test_custom_lookup(self):
        @sift.register_lookup("between_exclusive")
        def between_exclusive(field, value):
            lower, upper = value
            return Compare(field, Comparison.GT, lower) & Compare(
                field, Comparison.LT, upper
            )

        try:
            node = sift.Q(price__between_exclusive=(1, 9))
            assert node == (PlaceIndex.price > 1) & (PlaceIndex.price < 9)
        finally:
            del lookups["between_exclusive"]

    def test_boosted_fields(self):
        assert PlaceIndex.title.boosted(3) == FieldBoost("title", 3)

    def test_fields_still_hash_for_use_as_keys(self):
        weights = {PlaceIndex.title: 2.0}
        assert weights[PlaceIndex.title] == 2.0


class TestValidation:
    def test_unknown_field(self):
        with pytest.raises(sift.FieldError, match="has no field 'colour'"):
            PlaceIndex.search().filter(colour="red")

    def test_undeclared_role(self):
        with pytest.raises(sift.FieldError, match="not filterable"):
            PlaceIndex.search().filter(PlaceIndex.internal_note == "x")
        with pytest.raises(sift.FieldError, match="not facetable"):
            PlaceIndex.search().facet(PlaceIndex.internal_note.terms())
        with pytest.raises(sift.FieldError, match="not sortable"):
            PlaceIndex.search().order_by(PlaceIndex.amenities.asc())

    def test_comparing_text_fields_is_rejected(self):
        with pytest.raises(TypeError, match="Text fields can't be compared"):
            PlaceIndex.search().filter(PlaceIndex.title == "x")  # ty: ignore[invalid-argument-type]

    def test_fields_with_a_query_node_is_rejected(self):
        with pytest.raises(TypeError, match="only applies to plain text"):
            PlaceIndex.search(sift.Phrase("sea view"), fields=[PlaceIndex.title])

    def test_unsupported_feature_fails_before_executing(self):
        with pytest.raises(sift.UnsupportedFeature, match="text.fuzzy"):
            PlaceIndex.search(sift.Fuzzy("cotage")).execute()


@pytest.mark.usefixtures("indexed")
class TestMemoryBackend:
    def test_text_relevance_uses_field_boosts(self):
        results = PlaceIndex.search("sea").execute()
        # A title match (boost 3) outranks body-only matches.
        assert ids(results)[0] == "4"
        assert set(ids(results)) == {"1", "2", "4"}

    def test_explicit_fields_and_boosts(self):
        results = PlaceIndex.search("sea", fields=[PlaceIndex.body]).execute()
        assert set(ids(results)) == {"1", "2", "4"}
        title_only = PlaceIndex.search("sea", fields=[PlaceIndex.title]).execute()
        assert ids(title_only) == ["4"]
        boosted = PlaceIndex.search(
            "sea", fields=[PlaceIndex.title, PlaceIndex.body.boosted(10)]
        ).execute()
        assert {hit.id: hit.score for hit in boosted} == {
            "4": 11.0,
            "1": 10.0,
            "2": 10.0,
        }

    def test_phrase(self):
        assert ids(PlaceIndex.search(sift.Phrase("sea view")).execute()) == ["4"]

    def test_filters_and_exclude(self):
        results = (
            PlaceIndex.search()
            .filter(PlaceIndex.price.range(100, 200), PlaceIndex.amenities == "wifi")
            .exclude(PlaceIndex.kind == "apartment")
            .execute()
        )
        assert ids(results) == ["1"]

    def test_geo_filter(self):
        amsterdam = sift.GeoPoint(52.37, 4.90)
        assert ids(
            PlaceIndex.search()
            .filter(PlaceIndex.location.within(amsterdam, km=5))
            .execute()
        ) == ["1"]

    def test_sort_and_pagination(self):
        search = PlaceIndex.search().order_by(PlaceIndex.price.desc())
        assert ids(search.page(1, size=2).execute()) == ["2", "4"]
        page_two = search.page(2, size=2).execute()
        assert ids(page_two) == ["1", "3"]
        assert page_two.total == 4

    def test_disjunctive_terms_facet(self):
        results = (
            PlaceIndex.search()
            .facet(PlaceIndex.kind.terms(multi=True).select("cabin"))
            .execute()
        )
        assert ids(results) == ["3"]
        buckets = {
            b.value: (b.count, b.selected)
            for b in results.facets[PlaceIndex.kind].buckets
        }
        # Counts ignore the facet's own selection so other values stay pickable.
        assert buckets == {
            "apartment": (2, False),
            "cabin": (1, True),
            "cottage": (1, False),
        }

    def test_conjunctive_facet_narrows_other_facets(self):
        results = (
            PlaceIndex.search()
            .facet(
                PlaceIndex.amenities.terms().select("garden"),
                PlaceIndex.kind.terms(multi=True),
            )
            .execute()
        )
        kinds = {b.value: b.count for b in results.facets["kind"].buckets}
        assert kinds == {"cabin": 1, "cottage": 1}

    def test_histogram_facets(self):
        results = (
            PlaceIndex.search()
            .facet(PlaceIndex.listed.histogram(interval=sift.CalendarInterval.MONTH))
            .execute()
        )
        months = {b.value: b.count for b in results.facets[PlaceIndex.listed].buckets}
        assert months == {
            dt.date(2026, 1, 1): 1,
            dt.date(2026, 2, 1): 2,
            dt.date(2026, 3, 1): 1,
        }

    def test_numeric_and_weekly_histograms(self):
        results = (
            PlaceIndex.search()
            .facet(
                PlaceIndex.price.histogram(interval=100),
                PlaceIndex.listed.histogram(interval=sift.CalendarInterval.WEEK),
            )
            .execute()
        )
        prices = {b.value: b.count for b in results.facets[PlaceIndex.price].buckets}
        assert prices == {0: 1, 100: 2, 200: 1}
        weeks = [b.value for b in results.facets[PlaceIndex.listed].buckets]
        assert all(week.weekday() == 0 for week in weeks)

    def test_typed_hits_and_highlights(self):
        results = PlaceIndex.search("cabin").highlight(PlaceIndex.title).execute()
        hit = results.hits[0]
        assert hit.doc.title == "Forest cabin"
        assert hit.doc.price == 90
        assert hit.highlights == {"title": ("Forest <mark>cabin</mark>",)}

    def test_async_execute(self):
        results = asyncio.run(PlaceIndex.search("loft").aexecute())
        assert ids(results) == ["2"]

    def test_writes_fan_out_and_delete(self):
        indexing.update(PlaceIndex, using=["secondary"])
        assert PlaceIndex.search().using("secondary").execute().total == 4
        indexing.delete(PlaceIndex, ["1"])
        assert PlaceIndex.search().execute().total == 3
        assert PlaceIndex.search().using("secondary").execute().total == 4

    def test_features_as_data(self):
        features = sift.backends["default"].features.as_dict()
        assert features["text"]["fuzzy"] is None
        assert features["facets"]["disjunctive"] is sift.Support.NATIVE


class TestRegistry:
    def test_replace_keeps_name_for_subclasses(self):
        registry = Registry()
        registry.register(PlaceIndex)

        class CustomPlaceIndex(PlaceIndex):
            rating = sift.IntegerField(filterable=True)

        with pytest.raises(sift.RegistryError, match="already registered"):
            registry.register(CustomPlaceIndex)
        registry.replace(CustomPlaceIndex)
        assert registry.get("places") is CustomPlaceIndex
        assert "rating" in CustomPlaceIndex.get_fields()

    def test_unknown_backend_alias(self):
        with pytest.raises(sift.InvalidBackend, match="not configured"):
            PlaceIndex.search().using("nope").execute()


class TestCompiler:
    def test_third_party_nodes_register_without_subclassing(self):
        from dataclasses import dataclass

        @dataclass(frozen=True)
        class IsEven(FieldNode):
            pass

        @FilterCompiler.register(IsEven)
        def is_even(compiler, node):
            return lambda data: data.get(node.field, 1) % 2 == 0

        try:
            predicate = FilterCompiler().compile(
                IsEven("price") & Range("price", lte=150)
            )
            assert predicate({"price": 120}) and not predicate({"price": 121})
        finally:
            del FilterCompiler._handlers[IsEven]

    def test_unknown_nodes_fail_clearly(self):
        from dataclasses import dataclass

        @dataclass(frozen=True)
        class Mystery(FieldNode):
            pass

        with pytest.raises(TypeError, match="can't compile .*Mystery"):
            FilterCompiler().compile(Mystery("price"))
