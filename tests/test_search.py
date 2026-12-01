"""The query-building API: expressions, validation, lookups, compilers, registry.

Backend behaviour lives in the shared conformance suite (see test_memory.py).
"""

from dataclasses import dataclass

import pytest

import django_sift as sift
from django_sift.backends.memory import FilterCompiler
from django_sift.core import indexing
from django_sift.core.query.lookups import lookups
from django_sift.core.query.nodes import (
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
)
from django_sift.core.registry import Registry
from django_sift.core.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


class NotedPlaceIndex(sift.Index):
    title = sift.TextField()
    internal_note = sift.KeywordField()
    tags = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        name = "noted_places"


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

    def test_field_references_stay_intact_on_other_classes(self):
        class SomeView:
            label_field = PlaceIndex.title

        assert SomeView.label_field is PlaceIndex.title
        assert SomeView().label_field is PlaceIndex.title
        assert PlaceIndex.title.name == "title"

    def test_fields_still_hash_for_use_as_keys(self):
        weights = {PlaceIndex.title: 2.0}
        assert weights[PlaceIndex.title] == 2.0


class TestValidation:
    def test_unknown_field(self):
        with pytest.raises(sift.FieldError, match="has no field 'colour'"):
            PlaceIndex.search().filter(colour="red")

    def test_undeclared_role(self):
        with pytest.raises(sift.FieldError, match="not filterable"):
            NotedPlaceIndex.search().filter(NotedPlaceIndex.internal_note == "x")
        with pytest.raises(sift.FieldError, match="not facetable"):
            NotedPlaceIndex.search().facet(NotedPlaceIndex.internal_note.terms())
        with pytest.raises(sift.FieldError, match="not sortable"):
            NotedPlaceIndex.search().order_by(NotedPlaceIndex.tags.asc())

    def test_comparing_text_fields_is_rejected(self):
        with pytest.raises(TypeError, match="Text fields can't be compared"):
            PlaceIndex.search().filter(PlaceIndex.title == "x")  # ty: ignore[invalid-argument-type]

    def test_fields_with_a_query_node_is_rejected(self):
        with pytest.raises(TypeError, match="only applies to plain text"):
            PlaceIndex.search(sift.Phrase("sea view"), fields=[PlaceIndex.title])

    def test_engine_nodes_are_refused_by_other_backends(self):
        from django_sift.backends.esfamily import query as es

        with pytest.raises(sift.UnsupportedFeature, match="only works on esfamily"):
            PlaceIndex.search(es.RawQuery({"match_all": {}})).execute()

    def test_unknown_backend_alias(self):
        with pytest.raises(sift.InvalidBackend, match="not configured"):
            PlaceIndex.search().using("nope").execute()


class TestPrepare:
    def test_null_values_need_null_true(self):
        with pytest.raises(ValueError, match="kind is None .* null=True"):
            PlaceIndex.prepare({**PLACES[0], "kind": None})

    def test_nullable_and_list_fields(self):
        document = PlaceIndex.prepare(
            {**PLACES[0], "location": None, "amenities": None}
        )
        assert document.data["location"] is None
        assert document.data["amenities"] == []


class TestLimits:
    def test_backends_refuse_pages_beyond_their_depth_limit(self):
        from dataclasses import replace

        backend = sift.search_backends["default"]
        backend.features = replace(
            backend.features, limits=sift.Limits(max_total_hits=10)
        )
        with pytest.raises(sift.UnsupportedFeature, match="results beyond 10"):
            PlaceIndex.search().page(2, size=10).execute()
        assert PlaceIndex.search().page(1, size=10).execute().total == 0


class TestCompiler:
    def test_third_party_nodes_register_without_subclassing(self):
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
        @dataclass(frozen=True)
        class Mystery(FieldNode):
            pass

        with pytest.raises(TypeError, match="can't compile .*Mystery"):
            FilterCompiler().compile(Mystery("price"))


class TestIndexing:
    def test_writes_fan_out_to_each_backend(self):
        indexing.update(PlaceIndex, PLACES, using=["default", "secondary"])
        indexing.delete(PlaceIndex, ["1"], using=["default"])
        assert PlaceIndex.search().using("default").execute().total == 3
        assert PlaceIndex.search().using("secondary").execute().total == 4


class TestRegistry:
    def test_replace_keeps_name_for_subclasses(self):
        registry = Registry()
        registry.register(PlaceIndex)

        class CustomPlaceIndex(PlaceIndex):
            rating = sift.IntegerField(filterable=True)

        with pytest.raises(sift.RegistryError, match="already registered"):
            registry.register(CustomPlaceIndex)
        registry.replace(CustomPlaceIndex)
        assert registry.get(PlaceIndex._meta.name) is CustomPlaceIndex
        assert "rating" in CustomPlaceIndex.get_fields()
