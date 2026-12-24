"""The query-building API: expressions, validation, lookups, compilers, registry.

Backend behaviour lives in the shared conformance suite (see test_memory.py).
"""

import asyncio
import datetime as dt
from dataclasses import dataclass
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.features import Feature
from python_sift.exceptions import DocumentError
from python_sift.query.evaluate import PredicateCompiler
from python_sift.query.lookups import lookups
from python_sift.query.nodes import (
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
from python_sift.registry import Registry
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


@pytest.mark.parametrize("weight", [0, -1, True, float("nan"), float("inf"), 1001])
def test_number_boost_requires_a_bounded_positive_weight(weight):
    with pytest.raises(ValueError, match="weight"):
        PlaceIndex.search().boost(PlaceIndex.price, weight=weight)


@pytest.mark.parametrize("seconds", [0, -1])
def test_date_boost_requires_a_positive_half_life(seconds):
    with pytest.raises(ValueError, match="half_life"):
        PlaceIndex.search().boost(
            PlaceIndex.listed, half_life=dt.timedelta(seconds=seconds)
        )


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

    def test_registered_lookups_build_filters(self):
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

    def test_boosted_names_a_field_and_its_weight(self):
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
    def test_filtering_an_unknown_field_is_refused(self):
        with pytest.raises(sift.FieldError, match="has no field 'colour'"):
            PlaceIndex.search().filter(colour="red")

    def test_fields_are_used_only_as_declared(self):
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
        with pytest.raises(TypeError, match="only apply to plain text"):
            PlaceIndex.search(sift.Phrase("sea view"), fields=[PlaceIndex.title])
        with pytest.raises(TypeError, match="only apply to plain text"):
            PlaceIndex.search().query(sift.Match("sea"), prefix_last=True)

    def test_prefix_last_reaches_the_match_of_text_and_profiles(self):
        typed = PlaceIndex.search().query("sea vi", prefix_last=True).spec.query
        assert typed == sift.Match("sea vi", prefix_last=True)
        whole = PlaceIndex.search().query("sea vi").spec.query
        assert isinstance(whole, sift.Match) and not whole.prefix_last

    def test_words_needed_reads_a_count_a_share_or_all_but(self):
        assert sift.Match("a b c").words_needed(3) == 1
        assert sift.Match("a b c", operator=sift.Operator.AND).words_needed(3) == 3
        assert sift.Match("a b c", at_least=2).words_needed(3) == 2
        assert sift.Match("a b c", at_least=9).words_needed(3) == 3
        assert sift.Match("a b c d", at_least=0.5).words_needed(4) == 2
        assert sift.Match("a b c", at_least=0.1).words_needed(3) == 1
        assert sift.Match("a b c", at_least=-1).words_needed(3) == 2
        assert sift.Match("a b c", at_least=-5).words_needed(3) == 1

    def test_profiles_say_how_many_words_a_result_needs(self):
        def node(**options):
            profile = sift.Profile(PlaceIndex.title, **options)
            found = profile.node("sea view")
            assert isinstance(found, sift.Match)
            return found

        assert node().operator is sift.Operator.OR and node().at_least is None
        assert node(words=sift.Words.ALL).operator is sift.Operator.AND
        assert node(words="all_but_one").at_least == -1
        assert node(words=sift.Words.MOST).at_least == 0.75
        assert node(relax=True).relax
        # Only fields matched by their words: as-you-type ones need them all.
        typing = sift.Profile(
            sift.Searched(PlaceIndex.title, match=sift.Matching.PREFIX),
            words=sift.Words.MOST,
        )
        assert isinstance(typing.node("sea vi"), sift.Autocomplete)

    def test_typo_rules_count_letters_digits_and_exact_words(self):
        rules = sift.Typos(one_from=4, two_from=8, exact={"IKEA"})
        assert [rules.edits(w) for w in ("lmp", "lmap", "lampshde", "ikea")] == [
            0,
            1,
            2,
            0,
        ]
        assert rules.edits("v8x4") == 0, "words with digits stay as typed"
        assert sift.Typos(numbers=True).edits("v8x4") == 1
        assert sift.Typos(two_from=None).edits("lampshades") == 1
        assert rules.per_word("Lmap shde") == [("lmap", 1), ("shde", 1)]
        with pytest.raises(ValueError):
            sift.Typos(one_from=0)
        with pytest.raises(ValueError):
            sift.Typos(one_from=5, two_from=5)

    def test_typo_rules_for_one_search_are_asked_for_as_features(self):
        assert sift.Fuzzy("lmap").features() == (Feature.TEXT_FUZZY,)
        own = sift.Fuzzy("lmap", typos=sift.Typos(exact={"ikea"})).features()
        assert Feature.TEXT_TYPO_PER_SEARCH in own
        assert Feature.TEXT_TYPO_EXACT_WORDS in own

    def test_at_least_refuses_values_that_mean_nothing(self):
        with pytest.raises(ValueError):
            sift.Match("a b", at_least=0)
        with pytest.raises(ValueError):
            sift.Match("a b", at_least=1.5)
        with pytest.raises(ValueError):
            sift.Match("a b", at_least=2, operator=sift.Operator.AND)

    def test_engine_nodes_are_refused_by_other_backends(self):
        from python_sift.backends.esfamily import query as es

        with pytest.raises(sift.UnsupportedFeature, match="only works on esfamily"):
            PlaceIndex.search(es.RawQuery({"match_all": {}})).execute()

    def test_ranges_and_stats_on_one_field_both_come_back(self):
        indexing.update(PlaceIndex, PLACES)
        bands = [(None, 100), (100, None)]
        for facets in (
            (PlaceIndex.price.ranges(bands), PlaceIndex.price.stats()),
            (PlaceIndex.price.stats(), PlaceIndex.price.ranges(bands)),
        ):
            search = PlaceIndex.search().facet(*facets)
            assert search.spec.facets == (PlaceIndex.price.ranges(bands, stats=True),)
            price = search.execute().facets[PlaceIndex.price]
            assert len(price.buckets) == 2
            assert price.stats is not None and price.stats.min is not None

    def test_the_same_kind_of_facet_again_replaces_it(self):
        search = PlaceIndex.search().facet(PlaceIndex.kind.terms(size=5))
        again = search.facet(PlaceIndex.kind.terms(size=20))
        assert again.spec.facets == (PlaceIndex.kind.terms(size=20),)

    def test_other_kinds_of_facet_on_one_field_are_refused(self):
        with pytest.raises(sift.InvalidSearch, match="already has a terms facet"):
            PlaceIndex.search().facet(
                PlaceIndex.price.terms(), PlaceIndex.price.histogram(interval=50)
            )

    def test_an_unknown_backend_alias_is_refused(self):
        with pytest.raises(sift.InvalidBackend, match="not configured"):
            PlaceIndex.search().using("nope").execute()


class TestPrepare:
    def test_null_values_need_null_true(self):
        with pytest.raises(DocumentError, match="kind is None .* null=True"):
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

    def test_page_takes_its_size_by_keyword_only(self):
        with pytest.raises(TypeError):
            PlaceIndex.search().page(1, 10)  # ty: ignore[too-many-positional-arguments]


class TestCompiler:
    def test_third_party_nodes_register_without_subclassing(self):
        @dataclass(frozen=True)
        class IsEven(FieldNode):
            pass

        @PredicateCompiler.register(IsEven)
        def is_even(compiler, node):
            return lambda data: data.get(node.field, 1) % 2 == 0

        try:
            predicate = PredicateCompiler().compile(
                IsEven("price") & Range("price", lte=150)
            )
            assert predicate({"price": 120}) and not predicate({"price": 121})
        finally:
            del PredicateCompiler._handlers[IsEven]

    def test_unknown_nodes_fail_clearly(self):
        @dataclass(frozen=True)
        class Mystery(FieldNode):
            pass

        with pytest.raises(TypeError, match="can't compile .*Mystery"):
            PredicateCompiler().compile(Mystery("price"))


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

    def test_listeners_hear_of_indexes_registered_before_and_after(self):
        registry = Registry()
        registry.register(PlaceIndex)
        heard = []
        registry.subscribe(heard.append)
        registry.subscribe(heard.append)  # once is enough

        class OtherPlaceIndex(sift.Index):
            title = sift.TextField()

            class Meta:
                name = "other_places"

        registry.register(OtherPlaceIndex)
        registry.register(OtherPlaceIndex)  # again: nothing new
        assert heard == [PlaceIndex, OtherPlaceIndex]


def test_hybrid_pages_use_both_ranks_and_keep_facet_selections():
    indexing.update(PlaceIndex, PLACES)
    mixed = PlaceIndex.search().hybrid(
        "sea", PlaceIndex.embedding.nearest([0, 1, 0], k=4)
    )
    whole = mixed.execute()
    pages = [mixed.page(i, size=1).execute() for i in range(1, 5)]
    assert [page.hits[0].id for page in pages] == [hit.id for hit in whole]
    assert all(page.total_is_exact and page.total == 4 for page in pages)
    selected = mixed.facet(PlaceIndex.kind.terms().select("apartment"))
    assert sorted(hit.id for hit in asyncio.run(selected.aexecute())) == ["2", "4"]
    grouped = mixed.collapse(PlaceIndex.kind).only(PlaceIndex.title).execute()
    assert grouped.total == 3
    winners = {}
    for hit in whole:
        winners.setdefault(hit.doc.kind, hit.id)
    assert [hit.id for hit in grouped] == list(winners.values())


def test_hybrid_pages_are_exact_past_the_fused_window(monkeypatch):
    rows = [
        {**PLACES[0], "id": f"{i:03}", "embedding": (1.0, i / 1000, 0.0)}
        for i in range(400)
    ]
    indexing.update(PlaceIndex, rows)
    near = PlaceIndex.embedding.nearest([0, 1, 0], k=3)
    mixed = PlaceIndex.search().hybrid("cottage", near)
    backend = PlaceIndex.search().get_backend()
    execute = backend.execute
    asked: list[Any] = []

    def recorded(index, spec):
        asked.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(backend, "execute", recorded)
    seen: list[str] = []
    for number in range(1, 11):
        asked.clear()
        page = execute(PlaceIndex, mixed.page(number, size=41).spec)
        assert page.total == 400 and page.total_is_exact
        assert len(asked) <= 4
        seen += [hit.id for hit in page]
    assert sorted(seen) == [row["id"] for row in rows]
    # The nearest are last in the text's order, below what is fused.
    assert {"397", "398", "399"} <= set(seen[:6])


def test_hybrid_searches_refuse_sorts_and_cursors_as_they_are_built():
    near = PlaceIndex.embedding.nearest([1.0, 0.0, 0.0], k=4)
    hybrid = PlaceIndex.search().hybrid("sea", near)
    with pytest.raises(sift.InvalidSearch, match="drop order_by"):
        hybrid.order_by(PlaceIndex.price.asc())
    with pytest.raises(sift.InvalidSearch, match="drop order_by"):
        PlaceIndex.search().order_by(PlaceIndex.price.asc()).hybrid("sea", near)
    indexing.update(PlaceIndex, PLACES)
    by_price = PlaceIndex.search().order_by(PlaceIndex.price.asc()).page(1, size=2)
    following = by_price.execute().next_cursor
    with pytest.raises(sift.InvalidSearch, match="instead of after"):
        PlaceIndex.search().after(following).hybrid("sea", near)


def test_searches_side_by_side_share_their_rounds_and_keep_their_errors():
    from python_sift.backends.base.steps import Call, Round, arun, lockstep, run

    sent: list[list[Any]] = []

    def send(requests):
        sent.append(requests)
        return [request * 10 for request in requests]

    async def asend(requests):
        return send(requests)

    engine = object()

    def search(*rounds, fails=False):
        found = []
        for requests in rounds:
            found += yield Round(engine, list(requests), send, asend)
        if fails:
            try:
                yield Call(lambda: 1 / 0, lambda: asyncio.sleep(1 / 0))
            except ZeroDivisionError:
                found.append("failed")
        return found

    def both():
        inner = lockstep([search([1], [2]), search([3, 4])])
        return lockstep([inner, search([5], fails=True)])

    expected = [[[10, 20], [30, 40]], [50, "failed"]]
    assert run(both()) == expected
    assert sent == [[1, 3, 4, 5], [2]]
    assert asyncio.run(arun(both())) == expected
    with pytest.raises(TypeError):
        run(lockstep([search([1]), search([None])]))


def rugs(count: int, **changes: Any) -> list[dict[str, Any]]:
    return [
        {
            **PLACES[0],
            "id": f"{i:04}",
            "title": "red rug",
            "body": "",
            "kind": f"kind{i % 90}",
            "embedding": (1.0, i / count, 0.0),
            **changes,
        }
        for i in range(count)
    ]


def walked(search: sift.Search[Any], size: int = 50) -> tuple[list[str], int]:
    seen: list[str] = []
    number = 1
    while True:
        page = search.page(number, size=size).execute()
        seen += [hit.id for hit in page]
        if len(page) < size:
            return seen, page.total
        number += 1


def test_hybrid_groups_stay_unique_past_the_fused_window():
    indexing.update(PlaceIndex, rugs(700))
    near = PlaceIndex.embedding.nearest([0, 1, 0], k=5)
    mixed = PlaceIndex.search().hybrid("rug", near).collapse(PlaceIndex.kind)
    seen: list[str] = []
    for number in range(1, 12):
        page = mixed.page(number, size=10).execute()
        assert page.total == 90
        seen += [hit.doc.kind for hit in page]
    assert len(seen) == len(set(seen)) == 90


def test_hybrid_keeps_to_the_words_it_settled_on():
    hats = [{**row, "id": f"hat{row['id']}", "title": "red hat"} for row in rugs(30)]
    indexing.update(PlaceIndex, [*rugs(251), *hats])
    relaxed = sift.Match("red rug", operator=sift.Operator.AND, relax=True)
    near = PlaceIndex.embedding.nearest([0, 1, 0], k=1)
    seen, total = walked(PlaceIndex.search().hybrid(relaxed, near))
    assert total == len(seen) == 251
    assert not any(key.startswith("hat") for key in seen)


def test_every_pin_leads_a_hybrid_search():
    others = [{**row, "id": f"x{row['id']}", "title": "blue"} for row in rugs(300)]
    indexing.update(PlaceIndex, [*rugs(400), *others])
    near = PlaceIndex.embedding.nearest([0, 1, 0], k=5)
    mixed = PlaceIndex.search().hybrid("rug", near).filter(PlaceIndex.price > 0)
    assert mixed.spec.query is not None
    pins = tuple(row["id"] for row in others)
    seen, total = walked(mixed.query(sift.Pinned(pins, mixed.spec.query)))
    assert tuple(seen[:300]) == pins
    assert total == len(seen) == len(set(seen)) == 700
