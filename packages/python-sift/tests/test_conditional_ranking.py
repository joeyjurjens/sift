"""``boost_if()``: the same order from the backend's own scores, from sift
ranking the matches itself, and from SQL; and the requests engines get."""

import datetime as dt
import json
import struct
from collections.abc import Iterator
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.pool import StaticPool

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.esfamily import query as es
from python_sift.backends.meilisearch import MeilisearchBackend
from python_sift.backends.meilisearch.planning import plan
from python_sift.backends.opensearch import OpenSearchBackend
from python_sift.backends.postgres import PostgresBackend
from python_sift.backends.solr import SolrBackend
from python_sift.backends.typesense import TypesenseBackend
from python_sift.exceptions import FieldError, UnsupportedFeature
from python_sift.query import rerank
from python_sift.query.nodes import Everything, Match, Node, Pinned
from python_sift.query.ranking import MAX_MULTIPLIER
from python_sift.query.search import Search
from python_sift.query.sorting import score

NOW = dt.datetime(2026, 6, 1, 12, tzinfo=dt.UTC)


class Offer(sift.Object):
    shop = sift.KeywordField(filterable=True)
    stock = sift.IntegerField(filterable=True)


class LampIndex(sift.Index):
    title = sift.TextField()
    brand = sift.KeywordField(null=True, filterable=True, facetable=True)
    code = sift.KeywordField(filterable=True, normalizer=sift.Normalizer("lowercase"))
    room = sift.KeywordField(
        filterable=True, translate=sift.Translate(languages=("en", "nl"))
    )
    tags = sift.ListField(sift.KeywordField(), filterable=True)
    price = sift.DecimalField(filterable=True, sortable=True, facetable=True)
    in_stock = sift.BooleanField(filterable=True)
    released = sift.DateTimeField(null=True, filterable=True)
    place = sift.GeoPointField(null=True, filterable=True)
    look = sift.VectorField(dims=2)
    offers = sift.NestedField(Offer)

    class Meta:
        name = "conditional_lamps"


def lamp(number: int) -> dict[str, Any]:
    return {
        "id": f"{number:02}",
        "title": "desk lamp lamp" if number % 4 == 0 else "desk lamp",
        "brand": (None, "Acme", "acme", "Zed")[number % 4],
        "code": f"AB{number}",
        "room_en": "kitchen" if number % 5 == 0 else "office",
        "room_nl": "keuken" if number % 5 == 0 else "kantoor",
        "tags": ["sale"] * (number % 3 == 0) + ["new"] * (number % 2),
        "price": Decimal(f"{number}.10"),
        "in_stock": number % 6 != 0,
        "released": None if number % 7 == 0 else NOW - dt.timedelta(days=number),
        "place": None if number % 3 else sift.GeoPoint(52 + number / 100, 5),
        "look": (1.0, number / 10),
        "offers": [
            {"shop": "north", "stock": number % 3},
            {"shop": "south", "stock": number % 2},
        ],
    }


@pytest.fixture(params=["memory", "sift", "sqlite"])
def alias(
    request: Any, search_backends: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> Iterator[str]:
    engine = sa.create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"engine": engine},
    }
    search_backends["memory"] = search_backends["sift"] = search_backends["secondary"]
    backends.close_all()
    if request.param == "sift":
        emulate(backends["sift"])
        monkeypatch.setattr(rerank, "BATCH", 7)
    indexing.update(LampIndex, map(lamp, range(1, 25)), using=(request.param,))
    yield request.param
    engine.dispose()


def emulate(backend: BaseBackend) -> None:
    """Leave the boosts to sift, as on the hosted engines."""
    found = backend.features
    left = {Feature.RANKING_BOOST, Feature.PAGINATION_CURSOR_BY_RELEVANCE}
    backend.features = replace(
        found,
        supported=found.supported - left,
        emulated=found.emulated | left,
    )


@pytest.fixture
def search(alias: str) -> Search[LampIndex]:
    return LampIndex.search().using(alias).page(1, size=100)


def ids(search: Search[LampIndex]) -> list[str]:
    return [hit.id for hit in search.execute()]


_OFFERS = LampIndex.offers
CONDITIONS: dict[str, Node] = {
    "equal": LampIndex.brand == "acme",
    "not equal": LampIndex.brand != "acme",
    "negated": ~(LampIndex.brand == "acme"),
    "missing": sift.Q(brand__isnull=True),
    "any of": sift.Q(brand__in=["acme", "Zed"]),
    "prefix": LampIndex.brand.startswith("A"),
    "normalized": LampIndex.code == "Ab12",
    "translated": LampIndex.room == "kitchen",
    "list": LampIndex.tags == "sale",
    "decimal": LampIndex.price >= Decimal("7.10"),
    "boolean": LampIndex.in_stock == False,  # noqa: E712 - a query expression
    "moment": LampIndex.released >= NOW - dt.timedelta(days=5),
    "distance": LampIndex.place.within(sift.GeoPoint(52, 5), km=15),
    "one element": _OFFERS.match((_OFFERS.shop == "north") & (_OFFERS.stock > 1)),
    "any element": _OFFERS.stock > 1,
    "ids": sift.DocumentIds(("03", "11", "missing")),
    "combined": (LampIndex.tags == "new")
    & ((LampIndex.brand == "Zed") | (LampIndex.in_stock == False)),  # noqa: E712
}


@pytest.mark.parametrize("name", CONDITIONS)
@pytest.mark.parametrize("text", [None, "lamp"])
def test_a_condition_boosts_exactly_what_it_filters(
    search: Search[LampIndex], name: str, text: str | None
):
    condition = CONDITIONS[name]
    search = search.query(text).language("en")
    matching = set(ids(search.filter(condition)))
    assert 0 < len(matching) < 24
    before = {hit.id: hit.score or 1.0 for hit in search.execute()}
    # Fewer fields than the condition reads must not change the order.
    for boosted in (search, search.only(LampIndex.title)):
        for factor in (100, 0.01):
            results = boosted.boost_if(condition, factor=factor).execute()
            assert results.total == len(results) == 24, "no document is left out"
            first = [hit.id for hit in results][: len(matching)]
            last = [hit.id for hit in results][-len(matching) :]
            assert set(first if factor > 1 else last) == matching
            for hit in results:
                expected = before[hit.id] * (factor if hit.id in matching else 1)
                assert hit.score == pytest.approx(expected)


def test_fields_read_for_a_condition_are_left_out_again(search: Search[LampIndex]):
    condition = CONDITIONS["one element"] & (LampIndex.brand == "acme")
    ranked = search.only(LampIndex.title).boost_if(condition, factor=2)
    hit = ranked.execute().hits[0]
    assert hit.doc.title
    assert hit.doc.brand is None
    assert hit.doc.offers == []


def test_the_language_picks_the_field_a_condition_reads(search: Search[LampIndex]):
    condition = LampIndex.room == "keuken"
    dutch = search.language("nl").boost_if(condition, factor=2)
    assert set(ids(dutch)[:4]) == {"05", "10", "15", "20"}
    english = search.language("en").boost_if(condition, factor=2)
    assert {hit.score for hit in english.execute()} == {1.0}


def test_pages_facets_and_groups_follow_the_boosted_order(search: Search[LampIndex]):
    ranked = search.query("lamp").boost_if(CONDITIONS["list"], factor=3)
    ranked = ranked.boost(LampIndex.price, weight=0.1)
    everything = ids(ranked)
    pages = [ids(ranked.page(number, size=5)) for number in range(1, 6)]
    assert [doc_id for page in pages for doc_id in page] == everything
    walked, page = [], ranked.page(1, size=5).execute()
    while page.next_cursor is not None:
        walked += [hit.id for hit in page]
        page = ranked.page(1, size=5).after(page.next_cursor).execute()
    assert walked + [hit.id for hit in page] == everything

    facet = LampIndex.brand.terms()
    assert ranked.facet(facet).execute().facets == search.facet(facet).execute().facets

    brands = {number: lamp(number)["brand"] for number in range(1, 25)}
    best: dict[Any, str] = {}
    for doc_id in everything:
        brand = brands[int(doc_id)]
        best.setdefault(doc_id if brand is None else brand, doc_id)
    assert ids(ranked.collapse(LampIndex.brand)) == list(best.values())


@pytest.mark.parametrize("query", [Everything(), Match("lamp")])
def test_pins_keep_their_order_whatever_is_boosted(
    search: Search[LampIndex], query: Node
):
    pinned = search.query(Pinned(("02", "24", "01"), query))
    for condition in (sift.DocumentIds(("24",)), sift.DocumentIds(("02",))):
        for factor in (1000, 0.001):
            ranked = pinned.boost_if(condition, factor=factor)
            assert ids(ranked)[:3] == ["02", "24", "01"]
    assert ids(pinned.boost(LampIndex.price))[:3] == ["02", "24", "01"]
    assert ids(pinned.boost_if(sift.DocumentIds(("17",)), factor=3))[3] == "17"


@pytest.mark.parametrize("query", [Everything(), Match("lamp")])
@pytest.mark.parametrize("times", [2, 5, 20])
def test_stacked_factors_never_pass_a_pin(
    search: Search[LampIndex], query: Node, times: int
):
    ranked = search.query(Pinned(("02", "24", "01"), query))
    for _ in range(times):
        ranked = ranked.boost_if(sift.DocumentIds(("17", "01")), factor=1000)
    assert ids(ranked)[:4] == ["02", "24", "01", "17"]
    if times > 8:
        capped = search.boost_if(sift.DocumentIds(("17",)), factor=1000)
        for _ in range(times):
            capped = capped.boost_if(sift.DocumentIds(("17",)), factor=1000)
        assert capped.execute().hits[0].score == pytest.approx(MAX_MULTIPLIER)


def test_clauses_that_only_exclude_score_one_before_boosts(search: Search[LampIndex]):
    either = ~Match("chair") | ~Match("sofa")
    ranked = search.query(either).boost_if(sift.DocumentIds(("17",)), factor=3)
    scores = {hit.id: hit.score for hit in ranked.execute()}
    assert scores.pop("17") == 3
    assert set(scores.values()) == {1}


def test_a_search_that_only_excludes_words_is_still_ranked(search: Search[LampIndex]):
    typed = search.query(sift.UserQuery("-chair"))
    assert ids(typed.boost_if(sift.DocumentIds(("17",)), factor=2))[0] == "17"


def test_conditions_order_the_nearest_without_changing_them(search: Search[LampIndex]):
    nearest = search.query(LampIndex.look.nearest((1, 0), k=3))
    ranked = nearest.boost_if(sift.DocumentIds(("03", "20")), factor=50)
    assert ids(ranked) == ["03", "01", "02"]
    assert ids(ranked.order_by(score.desc())) == ["03", "01", "02"]
    # The price rises with the distance, and still adds no document.
    assert ids(nearest.boost(LampIndex.price, weight=50)) == ["03", "02", "01"]
    both = nearest.boost(LampIndex.price, weight=50).boost_if(
        sift.DocumentIds(("01", "24")), factor=50
    )
    assert ids(both) == ["01", "03", "02"]


def test_pins_add_only_themselves_to_the_nearest(search: Search[LampIndex]):
    nearest = LampIndex.look.nearest((1, 0), k=2)
    for boosted in (False, True):
        ranked = search.query(Pinned(("missing", "20", "gone", "01"), nearest))
        if boosted:
            ranked = ranked.boost(LampIndex.price)
        assert ids(ranked) == ["20", "01", "02"]
        # A pin that the filters leave out makes no room for another one.
        found = ids(ranked.filter(LampIndex.price > Decimal(2)))
        assert found[0] == "20" and sorted(found[1:]) == ["02", "03"]


def test_the_batches_never_ask_for_relevance_by_name():
    nearest = LampIndex.search().query(LampIndex.look.nearest((1, 0), k=3))
    spec = nearest.boost_if(SALE, factor=2).order_by(score.desc()).spec
    engine = MeilisearchBackend("hosted", {})
    batch = rerank._plan(engine, LampIndex, spec).batch
    assert batch.sort == ()
    # Meilisearch refuses any sort of the nearest.
    assert plan(LampIndex, batch, "lamps", "hosted").main["limit"] == 3


def test_relevance_mixed_with_other_sorts(search: Search[LampIndex], alias: str):
    condition = sift.DocumentIds(("17",))
    ranked = search.query("lamp").boost_if(condition, factor=50)
    assert ids(ranked.order_by(score.desc()))[0] == "17"
    assert ids(ranked.order_by(LampIndex.price.asc()))[0] == "01"
    mixed = ranked.order_by(LampIndex.price.asc(), score.desc())
    if alias == "sift":
        with pytest.raises(UnsupportedFeature, match="other sorts"):
            mixed.execute()
    else:
        assert ids(mixed)[0] == "01"


def test_what_a_backend_cannot_filter_it_refuses_as_a_condition(
    search: Search[LampIndex], alias: str
):
    raw = es.RawQuery({"match_all": {}})
    with pytest.raises(UnsupportedFeature, match="RawQuery"):
        search.boost_if(raw, factor=2).execute()
    backend = backends[alias]
    backend.features = replace(
        backend.features, supported=backend.features.supported - {Feature.FILTER_GEO}
    )
    with pytest.raises(UnsupportedFeature, match=r"filter\.geo"):
        search.boost_if(CONDITIONS["distance"], factor=2).execute()


@pytest.mark.parametrize(
    ("backend", "family"),
    [(MeilisearchBackend, "meilisearch"), (TypesenseBackend, "typesense")],
)
def test_an_engines_own_filter_cannot_be_checked_by_sift(backend, family):
    class Own(Node):
        pass

    Own.family = family
    engine = backend("hosted", {})
    with pytest.raises(UnsupportedFeature, match="own filter"):
        engine.execute(LampIndex, LampIndex.search().boost_if(Own(), factor=2).spec)


@pytest.mark.parametrize("factor", [0, -1, 0.0001, 1001, float("nan"), True])
def test_factors_out_of_bounds_are_refused(factor: float):
    with pytest.raises(ValueError, match="factor is between"):
        LampIndex.search().boost_if(LampIndex.brand == "acme", factor=factor)


def test_conditions_are_filters():
    search = LampIndex.search()
    for query in (Match("lamp"), Everything(), ~Match("lamp")):
        with pytest.raises(TypeError, match="takes a filter"):
            search.boost_if(query, factor=2)
    with pytest.raises(TypeError, match="nearest"):
        search.boost_if(LampIndex.look.nearest((1, 0)), factor=2)
    with pytest.raises(FieldError, match="not filterable"):
        search.boost_if(sift.Q(title="lamp"), factor=2)


SALE = LampIndex.tags == "sale"
ACME = LampIndex.brand == "acme"


def body(backend: Any, search: Search[LampIndex]) -> Any:
    engine = backend("engine", {})
    built = engine.build_body if hasattr(engine, "build_body") else engine.request
    return built(LampIndex, search.spec)


@pytest.mark.parametrize("backend", [ElasticsearchBackend, OpenSearchBackend])
def test_elasticsearch_family_requests(backend):
    search = LampIndex.search("lamp").filter(ACME).boost_if(SALE, factor=2)
    found = body(backend, search.boost_if(ACME, factor=0.5))
    clauses = found["query"]["bool"]
    assert clauses["filter"] == [{"term": {"brand": "acme"}}]
    (scored,) = clauses["must"]
    assert scored["function_score"].pop("query")["multi_match"]["query"] == "lamp"
    assert scored["function_score"] == {
        "functions": [
            {"weight": 1},
            {"filter": {"term": {"tags": "sale"}}, "weight": 2.0},
            {"filter": {"term": {"brand": "acme"}}, "weight": 0.5},
        ],
        "score_mode": "multiply",
        "boost_mode": "multiply",
    }

    both = LampIndex.search().boost_if(SALE, factor=2).boost(LampIndex.price)
    (outer,) = body(backend, both)["query"]["bool"]["must"]
    inner = outer["function_score"]["query"]["function_score"]
    assert outer["function_score"]["boost_mode"] == "multiply"
    assert (inner["score_mode"], inner["boost_mode"]) == ("sum", "replace")
    assert inner["query"] == {"match_all": {}}


def test_elasticsearch_family_pins_stay_outside_the_boosts():
    pinned = LampIndex.search().query(Pinned(("1", "2"), Match("lamp")))
    search = pinned.boost_if(SALE, factor=2)
    (native,) = body(ElasticsearchBackend, search)["query"]["bool"]["must"]
    assert native["pinned"]["ids"] == ["1", "2"]
    assert "function_score" in native["pinned"]["organic"]
    (scores,) = body(OpenSearchBackend, search)["query"]["bool"]["must"]
    organic, *pins = scores["bool"]["should"]
    assert len(pins) == 2
    assert "function_score" in organic["bool"]["must"][0]
    assert organic["bool"]["must_not"] == [{"ids": {"values": ["1", "2"]}}]


def float32(value: float) -> float:
    return struct.unpack("f", struct.pack("f", value))[0]


def test_pins_keep_their_order_in_lucenes_scores():
    """Lucene adds up the scores of matching clauses, as 32-bit floats."""
    pinned = LampIndex.search().query(
        Pinned(tuple(str(n) for n in range(150)), Match("lamp"))
    )
    for backend in (ElasticsearchBackend, OpenSearchBackend):
        (found,) = body(backend, pinned)["query"]["bool"]["must"]
        organic, *pins = found["bool"]["should"]
        assert len(organic["bool"]["must_not"][0]["ids"]["values"]) == 150
        scores = [float32(pin["constant_score"]["boost"]) for pin in pins]
        assert scores == sorted(set(scores), reverse=True)
        assert scores[-1] > MAX_MULTIPLIER * 1e9
    organic, *pins = body(SolrBackend, pinned)["query"]["bool"]["should"]
    assert organic["bool"]["must_not"][0]["terms"]["f"] == "id"
    written = [pin["lucene"]["query"].partition("^=")[2] for pin in pins]
    assert all(text.isdigit() for text in written), "its syntax has no exponents"
    assert [float32(float(text)) for text in written] == scores


def test_stacked_factors_are_capped_in_requests():
    search = LampIndex.search("lamp").boost(LampIndex.price)
    for _ in range(9):
        search = search.boost_if(SALE, factor=1000)
    for backend in (ElasticsearchBackend, OpenSearchBackend):
        (scored,) = body(backend, search)["query"]["bool"]["must"]
        assert scored["function_score"]["max_boost"] == MAX_MULTIPLIER
        assert "max_boost" not in scored["function_score"]["query"]["function_score"]
    factor = body(SolrBackend, search)["query"]["boost"]["b"]
    assert factor.startswith("product(sum(1,")
    most = factor.removesuffix("))").rpartition(",")[2]
    assert "min(product(if(" in factor and float(most) == MAX_MULTIPLIER
    assert "e" not in most


def test_solr_scores_clauses_that_only_exclude_as_one():
    either = LampIndex.search().query(~Match("chair") | ~Match("sofa"))
    found = body(SolrBackend, either.boost_if(SALE, factor=2))["query"]["boost"]
    assert found["query"]["bool"]["must"] == [{"lucene": {"query": "*:*"}}]
    assert len(found["query"]["bool"]["filter"]) == 1


def test_solr_requests():
    search = LampIndex.search("lamp").boost_if(SALE, factor=2)
    found = body(SolrBackend, search.boost_if(ACME, factor=0.5))
    sale, acme = found["queries"].values()
    assert found["query"]["boost"]["query"]["edismax"]["query"] == "lamp"
    assert found["query"]["boost"]["b"] == (
        "product(if(exists(query($sift_condition_0)),2.0,1),"
        "if(exists(query($sift_condition_1)),0.5,1))"
    )
    assert (sale["term"]["query"], acme["term"]["query"]) == ("sale", "acme")
    assert "queries" not in body(SolrBackend, LampIndex.search("lamp"))

    pinned = LampIndex.search().query(Pinned(("1", "2"), Match("lamp")))
    organic, *pins = body(SolrBackend, pinned.boost_if(SALE, factor=2))["query"][
        "bool"
    ]["should"]
    assert len(pins) == 2
    assert "boost" in organic["bool"]["must"][0]
    assert organic["bool"]["must_not"][0]["terms"]["f"] == "id"


def test_solr_picks_the_boosted_nearest_among_the_filtered():
    nearest = LampIndex.search().query(LampIndex.look.nearest((1, 0), k=3))
    search = nearest.filter(ACME).facet(LampIndex.brand.terms().select("acme"))
    found = body(SolrBackend, search.boost_if(SALE, factor=2))
    assert "topK=3 preFilter=$sift_prefilter}" in found["query"]["boost"]["query"]
    must = found["queries"]["sift_prefilter"]["bool"]["must"]
    assert "acme" in json.dumps(must[0]) and "acme" in json.dumps(must[-1])
    assert "preFilter" not in str(body(SolrBackend, search))


def test_postgres_sql_binds_the_condition():
    index = LampIndex
    backend = PostgresBackend("engine", {"OPTIONS": {"url": "postgresql+psycopg://"}})
    search = index.search().query(Pinned(("1",), Match("lamp")))
    spec = search.boost_if(index.brand == "it's", factor=2).rewritten()
    statement, *_ = backend._statements(index, spec)
    compiled = statement.compile(dialect=postgresql.psycopg.dialect())
    assert "CASE WHEN" in str(compiled)
    assert "it's" not in str(compiled)
    assert 2.0 in compiled.params.values()
