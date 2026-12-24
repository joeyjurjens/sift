"""Ranking rules: which searches they apply to, what they add to them, and
that one that can't work never breaks a search."""

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.explain import explain
from python_sift.query import curation, ranking_rules
from python_sift.query.curation import Curation, MatchType
from python_sift.query.nodes import AnyOf, Node, Pinned
from python_sift.query.ranking import ConditionalBoost
from python_sift.query.ranking_rules import RankingRule

type Use = Callable[..., None]


class Lamp(sift.Index):
    name = sift.TextField()
    brand = sift.KeywordField(
        filterable=True, facetable=True, normalizer=sift.Normalizer("lowercase")
    )
    kind = sift.KeywordField(
        filterable=True, facetable=True, translate=sift.Translate(("en", "nl"))
    )
    in_stock = sift.BooleanField(filterable=True)
    price = sift.IntegerField(filterable=True, sortable=True)
    shelf = sift.KeywordField()

    class Meta:
        name = "ranking_rules_lamps"


LAMPS = [
    {
        "id": number,
        "name": f"Lamp {'desk ' * (number == 1)}",
        "brand": brand,
        "kind_en": "desk",
        "kind_nl": "bureau",
        "in_stock": in_stock,
        "price": number,
        "shelf": "a",
    }
    for number, brand, in_stock in [
        (1, "Other", False),
        (2, "Acme", False),
        (3, "Other", True),
        (4, "Acme", True),
    ]
]
STOCK = RankingRule(Lamp.in_stock == True, 5)  # noqa: E712 - builds a filter
OWN = RankingRule(Lamp.brand == "ACME", 2)


@pytest.fixture
def use() -> Iterator[Use]:
    def used(*rules: RankingRule) -> None:
        ranking_rules.rules.use(lambda index, language: rules)

    yield used
    ranking_rules.rules.source = None


@pytest.fixture(autouse=True)
def lamps() -> Iterator[None]:
    ranking_rules._logged.clear()
    indexing.update(Lamp, LAMPS)
    yield
    indexing.clear(Lamp)


def ids(search: Any) -> list[str]:
    return [hit.id for hit in search.execute()]


def boosted(search: Any) -> int:
    return len(search.rewritten().boosts)


def test_every_rule_that_applies_counts_and_their_factors_multiply(use):
    use(STOCK, OWN)
    assert ids(Lamp.search()) == ["4", "3", "2", "1"], "pages without text too"
    assert ids(Lamp.search("lamp")) == ["4", "3", "2", "1"]
    found = asyncio.run(Lamp.search("lamp").aexecute())
    assert [hit.id for hit in found] == ["4", "3", "2", "1"]


def test_a_rule_adds_to_the_boosts_a_search_has(use):
    use(replace(STOCK, factor=0.5))
    search = Lamp.search().boost_if(Lamp.price == 3, factor=10)
    assert ids(search) == ["3", "1", "2", "4"]


def test_a_rule_is_for_its_words_as_typed(use):
    use(replace(STOCK, query="desk lamp"))
    assert boosted(Lamp.search("Desk lamp!")) == 1
    assert boosted(Lamp.search("cheap desk lamp")) == 0
    assert boosted(Lamp.search()) == 0
    use(replace(STOCK, query="lamp", match=MatchType.CONTAINS))
    assert boosted(Lamp.search("cheap desk lamp")) == 1
    complex_query = sift.Match("lamp") | sift.Phrase("desk")
    assert boosted(Lamp.search(complex_query)) == 0
    use(STOCK)
    assert boosted(Lamp.search(complex_query)) == 1, "every search is every search"


def test_a_rule_can_be_for_a_values_pages(use):
    use(replace(STOCK, when=("kind", "desk")))
    search = Lamp.search().language("en")
    assert boosted(search) == 0
    assert boosted(search.filter(Lamp.kind == "desk")) == 1
    ticked = search.facet(Lamp.kind.terms(multi=True).select("desk"))
    assert boosted(ticked) == 1


def test_curations_and_ranking_rules_see_the_same_words(use):
    use(replace(STOCK, query="lamp"))
    curation.rules.use(lambda index, language: [Curation("lamp", pinned=("1",))])
    try:
        search = Lamp.search("lamp")
        assert isinstance(search.rewritten().query, Pinned)
        assert ids(search) == ["1", "3", "4", "2"], "pins stay on top"
    finally:
        curation.rules.source = None


def test_searches_sorted_by_a_field_and_without_rewrites_are_left_alone(use):
    use(STOCK)
    assert boosted(Lamp.search().order_by(Lamp.price.desc())) == 0
    assert boosted(Lamp.search().order_by(Lamp.price.asc(), sift.score.desc())) == 0
    assert boosted(Lamp.search("lamp").order_by(sift.score.desc())) == 1
    assert boosted(Lamp.search("lamp").without_rewrites()) == 0


def test_a_condition_reads_the_searchs_language_and_normalized_values(use):
    use(RankingRule(Lamp.kind.any_of(["bureau"]), 2), OWN)
    kind, brand = Lamp.search().language("nl").rewritten().boosts
    assert kind == ConditionalBoost(AnyOf("kind_nl", ("bureau",)), 2.0)
    assert brand == ConditionalBoost(Lamp.brand == "acme", 2.0)


def test_each_part_of_a_multi_search_follows_its_own_indexs_rules(use):
    class Bulb(sift.Index):
        name = sift.TextField()

        class Meta:
            name = "ranking_rules_bulbs"

    indexing.update(Bulb, [{"id": "b", "name": "Lamp bulb"}])
    ranking_rules.rules.use(
        lambda index, language: [STOCK, OWN] if index is Lamp else []
    )
    found = sift.MultiSearch((Lamp.search("lamp"), Bulb.search("lamp"))).execute()
    lamps, bulbs = found.parts
    assert [hit.id for hit in lamps] == ["4", "3", "2", "1"]
    assert not bulbs.spec.boosts
    assert [hit.id for hit in found][:2] == ["4", "b"]


@pytest.mark.parametrize(
    ("condition", "reason"),
    [
        (sift.Q(gone="x"), "gone"),
        (sift.Q(shelf="a"), "not filterable"),
    ],
)
def test_a_rule_that_no_longer_fits_is_left_out_and_logged_once(
    use, caplog, condition, reason
):
    use(RankingRule(condition, 2), STOCK)
    for _ in range(3):
        assert boosted(Lamp.search("lamp")) == 1
    (record,) = caplog.records
    assert "leave a ranking rule out" in record.getMessage()
    backend = Lamp.search().get_backend()
    assert ranking_rules.problem(Lamp, backend, RankingRule(condition, 2))
    assert ranking_rules.problem(Lamp, backend, STOCK) == ""
    assert "Ranking rules left out" in str(explain(Lamp.search("lamp")))


def test_an_engine_without_conditional_boosts_searches_without_rules(
    use, monkeypatch, caplog
):
    use(STOCK)
    backend = Lamp.search().get_backend()
    features = backend.features
    monkeypatch.setattr(
        backend,
        "features",
        replace(
            features, supported=features.supported - {sift.Feature.RANKING_BOOST_IF}
        ),
    )
    assert len(ids(Lamp.search("lamp"))) == 4
    assert "ranking.boost_if" in caplog.text


def test_a_value_the_engine_cant_filter_by_leaves_the_rule_out(use, monkeypatch):
    use(STOCK)
    backend = Lamp.search().get_backend()
    monkeypatch.setattr(backend, "can_filter", lambda index, node: False)
    assert boosted(Lamp.search("lamp")) == 0


def test_an_engine_with_a_limit_gets_the_first_rules(use, monkeypatch, caplog):
    use(STOCK, OWN, RankingRule(Lamp.price > 2, 3))
    backend = Lamp.search().get_backend()
    features = backend.features
    limits = replace(features.limits, max_boost_conditions=2)
    monkeypatch.setattr(backend, "features", replace(features, limits=limits))
    assert boosted(Lamp.search("lamp")) == 2
    assert ids(Lamp.search("lamp")) == ["4", "3", "2", "1"]
    assert "another ranking rule" in caplog.text
    own_boost = Lamp.search("lamp").boost_if(Lamp.price == 1, factor=9)
    assert boosted(own_boost) == 2, "the search's own boosts come first"
    assert ids(own_boost)[0] == "1"


def test_explain_shows_what_rules_add(use):
    use(STOCK)
    report = explain(Lamp.search("lamp"), fields=[Lamp.in_stock], hits=True)
    assert report.before.boosts == ()
    assert report.after.boosts == ("multiply by 5 if in_stock eq",)
    assert report.hits is not None
    assert [hit.contributions for hit in report.hits] == [(5,), (5,), (1,), (1,)]


def test_a_walk_through_every_hit_isnt_ranked(use):
    use(STOCK)
    assert [hit.id for hit in Lamp.search().scan(size=2)] == ["1", "2", "3", "4"]
    assert [hit.id for hit in Lamp.search("lamp").scan(size=2)][0] == "3"


def test_pages_begun_before_a_rule_go_on_without_it(use):
    first = Lamp.search().page(1, size=2).execute()
    use(STOCK)
    second = Lamp.search().page(1, size=2).after(first.next_cursor).execute()
    assert [hit.id for hit in (*first, *second)] == ["1", "2", "3", "4"]
    ranked = Lamp.search().page(1, size=3).execute()
    rest = Lamp.search().page(1, size=3).after(ranked.next_cursor).execute()
    assert [hit.id for hit in (*ranked, *rest)] == ["3", "4", "1", "2"]


def test_a_rule_changes_which_cached_results_are_used(use, search_backends):
    from tests.test_result_cache import DictStore

    backend = Lamp.search().get_backend()
    backend.cache = sift.ResultCache(DictStore())
    assert ids(Lamp.search()) == ["1", "2", "3", "4"]
    use(STOCK)
    assert ids(Lamp.search()) == ["3", "4", "1", "2"]
    assert Lamp.search().execute().from_cache


def test_a_search_tells_its_own_boosts_from_those_rules_added(use):
    use(STOCK, OWN)
    own = Lamp.search("lamp").boost_if(Lamp.price == 3, factor=10)
    assert own.spec.lifts == ()
    spec = own.rewritten()
    assert len(spec.boosts) == 3 and spec.lifts == spec.boosts[1:]
    assert spec == replace(spec, lifts=())
    assert "lifts" not in repr(spec), "the result cache's key stays the same"


def test_facet_counts_are_the_same_with_a_rule(use):
    from python_sift.testing import PRODUCTS, ConformanceProductIndex

    indexing.update(ConformanceProductIndex, PRODUCTS)
    variants = ConformanceProductIndex.variants
    search = (
        ConformanceProductIndex.search()
        .pick_within(variants)
        .facet(
            variants.color.terms(multi=True).select("red"),
            variants.size.terms(multi=True).select("M"),
        )
    )
    before = search.execute()
    use(RankingRule(variants.stock > 2, 3))
    after = search.execute()
    assert dict(after.facets.items()) == dict(before.facets.items())
    assert after.total == before.total == 1


def test_mistakes_in_code_fail_where_theyre_written():
    with pytest.raises(ValueError, match="factor is between"):
        RankingRule(Lamp.price > 1, 0)
    with pytest.raises(TypeError, match="take a filter"):
        RankingRule(sift.Match("lamp"), 2)
    with pytest.raises(TypeError, match="take a filter"):
        RankingRule(Lamp.name == "lamp", 2)  # ty: ignore[invalid-argument-type]


def test_a_rule_that_raises_anything_leaves_only_itself_out(use, monkeypatch, caplog):
    class Odd(Node):
        def walk(self):
            raise OverflowError("date value out of range")

    odd = replace(STOCK)
    object.__setattr__(odd, "condition", Odd())
    use(odd, OWN)
    assert ids(Lamp.search("lamp"))[0] in ("2", "4")
    assert boosted(Lamp.search("lamp")) == 1
    assert "date value out of range" in caplog.text
    backend = Lamp.search().get_backend()
    assert ranking_rules.problem(Lamp, backend, odd)
    assert "Ranking rules left out" in str(explain(Lamp.search("lamp")))


def test_rules_that_cant_be_had_leave_searches_working(caplog):
    def source(index, language):
        raise RuntimeError("no rules today")

    ranking_rules.rules.use(source)
    try:
        assert ids(Lamp.search()) == ["1", "2", "3", "4"]
    finally:
        ranking_rules.rules.source = None
    assert "no rules today" in caplog.text


def test_an_engines_error_is_logged_once_and_without_what_visitors_typed(caplog):
    import sqlalchemy.exc

    where = "default"
    for typed in ("my private illness", 'l\'autre "secret" thing', "third"):
        for reason in (
            sqlalchemy.exc.OperationalError(
                f"SELECT * WHERE body MATCH '{typed}'",
                {"q": typed},
                Exception("no table"),
            ),
            sift.BackendError(f"Failed to parse query [{typed}] near 5"),
            ValueError(f"syntax error in tsquery: '{typed}'\nLINE 1: {typed}"),
        ):
            ranking_rules.log_left_out(Lamp, where, reason)
    said = [record.getMessage() for record in caplog.records]
    assert len(said) == 3, "once per kind of error"
    for word in ("private", "autre", "secret", "third", "SELECT", "LINE"):
        assert word not in caplog.text
    assert "no table" in said[0] and "Failed to parse query" in said[1]
    assert "tsquery" in said[2]


def test_the_fields_an_engine_names_are_kept_in_the_log(caplog):
    error = sift.BackendError("No mapping found for [price] in order to sort on")
    ranking_rules.log_left_out(Lamp, "default", error)
    assert "No mapping found for [price] in order to sort on" in caplog.text


def test_each_rule_left_out_is_logged(use, caplog):
    use(RankingRule(sift.Q(gone="x"), 2), RankingRule(sift.Q(lost="x"), 2))
    for _ in range(2):
        Lamp.search("lamp").rewritten()
    assert len(caplog.records) == 2
