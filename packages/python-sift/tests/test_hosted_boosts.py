"""Boosts as Meilisearch and Typesense take them, and boosted searches that
are several of theirs, one after the other."""

import asyncio
import math
from dataclasses import replace
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

import python_sift as sift
from python_sift.backends.base import lifts
from python_sift.backends.base.features import Feature, Limits
from python_sift.backends.base.handler import backends
from python_sift.backends.base.lifts import Unfinished
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.hosted.boosts import MAX_CONDITIONS
from python_sift.backends.meilisearch import MeilisearchBackend
from python_sift.backends.sqlite import SQLiteBackend
from python_sift.backends.typesense import TypesenseBackend
from python_sift.checks import check_search
from python_sift.exceptions import BackendError, UnsupportedFeature
from python_sift.explain import explain
from python_sift.query.ranking import Boost, ConditionalBoost
from python_sift.testing.base import aids, ids


class Parts(sift.Index):
    title = sift.TextField()
    code = sift.KeywordField(searchable=True, filterable=True)
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True, facetable=True)
    made = sift.DateField(filterable=True, null=True)
    place = sift.GeoPointField(filterable=True, null=True)

    class Meta:
        name = "hosted_parts"


KIND, PRICE = Parts.kind, Parts.price
CHEAP, BOLT = PRICE < 5, KIND == "bolt"


def meili(search: sift.Search[Parts], **options: Any) -> Any:
    return MeilisearchBackend("meili", {"OPTIONS": options}).request(Parts, search.spec)


def order(search: sift.Search[Parts]) -> str:
    request = TypesenseBackend("ts", {}).request(Parts, search.spec)
    return request["searches"][0].get("sort_by", "")


def test_meilisearch_gets_a_query_for_every_factor():
    search = Parts.search("bolt").boost_if(CHEAP, factor=2).boost_if(BOLT, factor=3)
    found = meili(search.filter(KIND != "nut").facet(KIND.terms()).page(2, size=10))
    assert found["federation"] == {
        "page": 2,
        "hitsPerPage": 10,
        "facetsByIndex": {"hosted_parts": ["sift_all", "kind"]},
    }
    weights = {
        query["federationOptions"]["weight"]: query["filter"]
        for query in found["queries"]
    }
    assert set(weights) == {6, 3, 2, 1}
    cheap, bolt = "price < 5", 'kind = "bolt"'
    assert f"(NOT ({cheap})) AND (NOT ({bolt}))" in weights[1]
    assert f"({cheap}) AND (NOT ({bolt}))" in weights[2]
    assert all('NOT kind = "nut"' in clause for clause in weights.values())
    assert all(query["q"] == "bolt " for query in found["queries"])
    assert not any({"page", "facets"} & set(query) for query in found["queries"])


def test_equal_factors_share_a_query_and_no_factor_needs_none():
    alike = Parts.search().boost_if(CHEAP, factor=2).boost_if(BOLT, factor=2)
    assert sorted(
        query["federationOptions"]["weight"] for query in meili(alike)["queries"]
    ) == [1, 2, 4]
    twice = Parts.search().boost_if(CHEAP, factor=2).boost_if(CHEAP, factor=0.5)
    for search in (twice, alike.order_by(PRICE.asc())):
        assert "federation" not in meili(search)
        assert "_eval" not in order(search)


def test_meilisearch_counts_groups_and_selections_beside_the_hits():
    boosted = Parts.search("bolt").boost_if(CHEAP, factor=2)
    grouped = meili(boosted.collapse(KIND).facet(KIND.terms()))
    assert grouped["federation"]["distinct"] == "kind"
    total, kinds = grouped["counting"]["queries"]
    assert total["distinct"] == "kind" and total["hitsPerPage"] == 0
    assert kinds["facets"] == ["kind"] and "distinct" not in kinds


def test_meilisearch_lists_factors_in_turn_when_the_index_ranks_by_a_field():
    ranked = Parts.search().boost_if(CHEAP, factor=2).boost_if(BOLT, factor=0.5)
    own = {"rankingRules": ["words", "price:desc"]}
    first = meili(ranked.page(1, size=4), index_settings=own)["queries"]
    assert [(query["offset"], query["limit"]) for query in first[:3]] == [(0, 4)] * 3
    assert "NOT" in first[0]["filter"], "the highest factor comes first"
    assert "federation" in meili(ranked.query("bolt"), index_settings=own)
    assert "federation" in meili(ranked, index_settings={"rankingRules": ["words"]})


def test_typesense_scores_combinations_of_conditions_before_their_parts():
    search = Parts.search("bolt").boost_if(CHEAP, factor=2).boost_if(BOLT, factor=0.5)
    ln2 = round(math.log(2) * 1_000_000)
    cheap, bolt = "(price:<5)", "(kind:=`bolt`)"
    assert order(search) == (
        f"_text_match:desc,_eval([({cheap} && {bolt}):0, ({cheap}):{ln2}, "
        f"({bolt}):-{ln2}]):desc"
    )


def test_typesense_orders_by_one_value_after_the_conditions():
    search = Parts.search()
    price = "price(missing_values: last):desc"
    assert order(search.boost(PRICE, weight=3)) == price
    assert order(search.query("bolt").boost(PRICE)) == f"_text_match:desc,{price}"
    near = search.boost_distance(Parts.place, sift.GeoPoint(52, 5), half_life_km=2)
    assert order(near) == "sift_geo_place(52.0, 5.0):asc"
    both = search.boost(PRICE).boost_if(BOLT, factor=2)
    assert order(both).endswith(f"]):desc,{price}")
    upward = both.query("bolt").order_by(sift.score.asc())
    assert order(upward).startswith("_text_match:asc,_eval(")
    assert order(upward).endswith("]):asc,price(missing_values: first):asc")


def test_checks_find_boosts_an_engine_cant_do():
    search = Parts.search("bolt")
    crowded = search
    for price in range(MAX_CONDITIONS + 1):
        crowded = crowded.boost_if(PRICE == price, factor=2)
    started = search.boost_if(KIND.startswith("b"), factor=2)
    engines = {
        "meili": MeilisearchBackend("meili", {}),
        "ts": TypesenseBackend("ts", {}),
    }
    for name, backend in engines.items():
        for boosted, works in (
            (search.boost_if(CHEAP, factor=2), True),
            (search.boost_exact(KIND), True),
            (started, name == "meili"),
            (search.boost(PRICE), name == "ts"),
            (search.boost(PRICE).boost(PRICE, weight=2), False),
            (crowded, False),
        ):
            issues = check_search(boosted, backend, what="a list")
            assert (not issues) is works, (name, boosted.spec.boosts)
            spec = boosted.rewritten()
            assert backend.can_boost(Parts, spec) is works


def test_a_backend_that_behaves_like_an_engine_takes_as_many_boosts():
    backend = backends["default"]
    backend.behave_like(TypesenseBackend("ts", {}))
    limits = backend.features.limits
    assert (limits.max_boost_conditions, limits.max_boost_values) == (MAX_CONDITIONS, 1)
    assert not backend.features.has(Feature.RANKING_BOOST_SCORE)
    twice = Parts.search().boost(PRICE).boost(PRICE)
    with pytest.raises(UnsupportedFeature, match="2 values"):
        twice.execute()
    backend.features = backend._own_features
    backend.behave_like(MeilisearchBackend("meili", {}))
    with pytest.raises(UnsupportedFeature, match="rankingRules"):
        Parts.search().boost(PRICE).execute()


def test_explain_names_the_kind_of_boost():
    condition = explain(Parts.search("bolt").boost_if(CHEAP, factor=2)).features
    value = explain(Parts.search("bolt").boost(PRICE)).features
    exact = explain(Parts.search("bolt").boost_exact(KIND)).features
    for found, both in ((condition, False), (exact, False), (value, True)):
        assert (Feature.RANKING_BOOST in found) is both
        assert (Feature.RANKING_BOOST_IF in found) is not both


ROWS = [
    # Found by its code, and twice by its words.
    ("1", "bolt", "M8", "steel", 9),
    ("2", "bolt bolt", "M9", "steel", 2),
    ("3", "bolt", "M10", "brass", 3),
    ("4", "washer", "bolt", "brass", 4),
    ("5", "nut", "bolt", "steel", 1),
]


@pytest.fixture
def tiered():
    """A backend whose keyword fields are searched beside the words."""
    backend = backends["default"]
    beside = {Feature.TEXT_KEYWORD_VALUES, Feature.TEXT_ANALYZERS}
    features = backend.features
    backend.features = replace(
        features,
        supported=features.supported - beside - {Feature.TEXT_MINIMUM_MATCH},
        emulated=features.emulated | beside,
        limits=Limits(max_page_size=250),
    )
    keys = ("id", "title", "code", "kind", "price")
    rows = [dict(zip(keys, row, strict=True)) for row in ROWS]
    backend.upsert(Parts, Parts.prepare_many(rows)).wait()
    return backend


def test_boosts_order_each_part_of_a_search_but_not_the_parts(tiered):
    search = Parts.search("bolt")
    brass = search.boost_if(KIND == "brass", factor=100)
    assert ids(brass) == ["4", "5", "3", "2", "1"]
    steel = search.boost_if(KIND == "steel", factor=100)
    assert ids(steel) == ["5", "4", "2", "1", "3"]
    assert asyncio.run(aids(steel)) == ids(steel)
    pages = [ids(brass.page(number, size=2)) for number in (1, 2, 3)]
    assert pages == [["4", "5"], ["3", "2"], ["1"]]
    assert [hit.id for hit in brass.scan(size=2)] == ids(brass)


def test_pins_facets_and_field_orders_ignore_boosts_in_parts(tiered):
    query: Any = Parts.search("bolt").rewritten().query
    pinned = Parts.search().query(sift.Pinned(("1", "4"), query))
    boosted = pinned.boost_if(sift.DocumentIds(("4",)), factor=1000)
    assert ids(boosted)[:2] == ["1", "4"]
    facet = KIND.terms(multi=True).select("steel")
    found = boosted.facet(facet).execute()
    assert found.facets == pinned.facet(facet).execute().facets
    assert found.total == 3
    by_price = boosted.order_by(PRICE.asc())
    assert ids(by_price) == ["1", "4", "5", "2", "3"]
    groups = Parts.search("bolt").boost_if(KIND == "brass", factor=100).collapse(KIND)
    assert groups.execute().hits[0].doc.kind == "brass"
    assert groups.execute().total == 2


class Refusing:
    """A backend's engine that takes no boosts sift added."""

    def __init__(self, backend, error) -> None:
        self.error = error
        self.asked = 0
        self.execute = backend._execute

    def __call__(self, index, spec):
        self.asked += 1
        if spec.boosts:
            raise self.error
        return self.execute(index, spec)


@pytest.fixture
def lifted(tiered):
    search = Parts.search("bolt").rewritten()
    return search.lifted(ConditionalBoost(CHEAP, 2))


def test_only_a_refusal_is_tried_again_without_rules(tiered, lifted, monkeypatch):
    engine = Refusing(tiered, BackendError("no such thing"))
    monkeypatch.setattr(tiered, "_execute", engine)
    plain = [hit.id for hit in tiered.execute(Parts, replace(lifted, boosts=()))]
    once = engine.asked
    engine.asked = 0
    assert [hit.id for hit in tiered.execute(Parts, lifted)] == plain
    assert engine.asked <= 2 * once
    for error in (Unfinished("too slow"), ConnectionError("gone"), TimeoutError()):
        engine.error = error
        tiered.lift_memory = lifts.Memory()
        engine.asked = 0
        with pytest.raises(type(error)):
            tiered.execute(Parts, lifted)
        assert engine.asked <= once, "an engine in trouble isn't asked again"
        with pytest.raises(type(error)):
            asyncio.run(tiered.aexecute(Parts, lifted))


def test_searches_with_rules_take_no_more_requests(tiered, lifted, monkeypatch):
    asked = []
    execute = tiered._execute

    def counted(index, spec):
        asked.append(spec)
        return execute(index, spec)

    monkeypatch.setattr(tiered, "_execute", counted)
    found = tiered.execute(Parts, lifted)
    ran = len(asked)
    asked.clear()
    tiered.execute(Parts, replace(lifted, lifts=()))
    assert len(asked) == ran
    assert found.spec.lifts == lifted.lifts and found.spec.boosts == lifted.boosts


def test_a_search_that_fails_either_way_says_nothing_of_rules(tiered, caplog):
    broken = Parts.search().filter(KIND == "x").spec
    broken = replace(broken, page_size=1000).lifted(ConditionalBoost(CHEAP, 2))
    with pytest.raises(UnsupportedFeature, match="page size"):
        tiered.execute(Parts, broken)
    assert not caplog.records


def test_what_was_refused_is_left_out_at_once_for_a_while(
    tiered, lifted, monkeypatch, caplog
):
    engine = Refusing(tiered, BackendError("too many operations"))
    monkeypatch.setattr(tiered, "_execute", engine)
    now = [1000.0]
    monkeypatch.setattr(lifts.time, "monotonic", lambda: now[0])

    def asked(spec) -> int:
        engine.asked = 0
        assert tiered.execute(Parts, spec).spec.boosts == ()
        return engine.asked

    plain = asked(replace(lifted, boosts=(), lifts=()))
    assert asked(lifted) > plain
    # Another text, another page and async: all searches of this kind.
    assert asked(lifted) == plain
    assert asked(replace(lifted, page=2)) == plain
    other = Parts.search("washer").rewritten()
    assert asked(replace(other, boosts=lifted.boosts, lifts=lifted.lifts)) == plain
    # A rule that was changed is tried at once.
    changed = other.lifted(ConditionalBoost(CHEAP, 3))
    assert asked(changed) > plain
    assert asked(lifted) == plain
    now[0] += lifts.REMEMBERED + 1
    assert asked(lifted) > plain
    assert len(caplog.records) == 2, "once for the rule before and after"
    assert "without ranking rules" in caplog.text and "operations" in caplog.text
    for number in range(2 * lifts.MOST_REMEMBERED):
        tiered.lift_memory.remember(number, ())
    assert len(tiered.lift_memory.kept) <= lifts.MOST_REMEMBERED


def test_refusals_are_logged_once_without_what_visitors_typed(
    tiered, monkeypatch, caplog
):
    execute = tiered._execute

    def engine(index, spec):
        if spec.boosts:
            raise BackendError(f"Error parsing `{typed}` near kind:=`x`\n{typed}")
        return execute(index, spec)

    monkeypatch.setattr(tiered, "_execute", engine)
    for factor in (2, 3):
        for typed in ("jane@example.com", "my secret"):
            spec = Parts.search(typed).rewritten()
            tiered.execute(Parts, spec.lifted(ConditionalBoost(CHEAP, factor)))
            tiered.lift_memory.kept.clear()
    assert len(caplog.records) == 2, "once for each rule"
    assert "BackendError: Error parsing" in caplog.text
    assert "jane" not in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("broken", ["ranking rules", "popularity", "both"])
def test_only_the_kind_of_boost_that_is_refused_is_left_out(
    tiered, monkeypatch, caplog, broken
):
    rule, popular = ConditionalBoost(CHEAP, 2), Boost(PRICE.name, 0.5)
    refused = {"ranking rules": {rule}, "popularity": {popular}}.get(
        broken, {rule, popular}
    )
    execute = tiered._execute

    def engine(index, spec):
        if refused & set(spec.boosts):
            raise BackendError("no")
        return execute(index, spec)

    monkeypatch.setattr(tiered, "_execute", engine)
    spec = Parts.search("bolt").rewritten().lifted(rule, popular)
    found = tiered.execute(Parts, spec)
    kept = tuple(boost for boost in (rule, popular) if boost not in refused)
    assert found.spec.boosts == found.spec.lifts == kept
    said = "ranking rules and popularity" if broken == "both" else broken
    assert f"ranked without {said}, which" in caplog.text


def test_a_busy_engine_isnt_taken_for_one_that_refuses():
    from python_sift.backends.meilisearch.backend import _refused
    from python_sift.backends.solr import SolrBackend
    from python_sift.backends.typesense.results import checked

    solr = SolrBackend("solr", {})
    for status in (400, 404, 408, 429, 500, 503):
        busy = status not in (400, 404)
        assert isinstance(_refused("no", status), Unfinished) is busy
        with pytest.raises(BackendError) as error:
            solr._checked(httpx.Response(status, json={"error": {"msg": "no"}}))
        assert isinstance(error.value, Unfinished) is busy
        with pytest.raises(BackendError) as error:
            checked({"results": [{"error": "no", "code": status}]})
        assert isinstance(error.value, Unfinished) is busy
        assert tiered_refuses(error.value) is not busy
    elastic = ElasticsearchBackend("es", {})
    with pytest.raises(Unfinished, match="shards"):
        elastic._check_search({"_shards": {"failed": 1}})


def tiered_refuses(error: Exception) -> bool:
    return backends["default"].refused(error)


def test_a_locked_database_isnt_taken_for_a_refused_statement(tmp_path):
    path = tmp_path / "search.db"
    engine = sa.create_engine(f"sqlite:///{path}", connect_args={"timeout": 0})
    backend = SQLiteBackend("sqlite", {"OPTIONS": {"engine": engine}})
    raised = []
    with engine.connect() as one, engine.connect() as other:
        one.exec_driver_sql("CREATE TABLE no_such (a)")
        one.commit()
        one.exec_driver_sql("BEGIN EXCLUSIVE")
        for connection, statement in (
            (other, "SELECT 'no such', a FROM no_such"),
            (one, " UNION ALL ".join(["SELECT 1"] * 60_000)),
            (one, "SELECT missing FROM no_such"),
        ):
            with pytest.raises(OperationalError) as error:
                connection.exec_driver_sql(statement)
            raised.append(backend.refused(error.value))
    engine.dispose()
    assert raised == [False, True, True]
