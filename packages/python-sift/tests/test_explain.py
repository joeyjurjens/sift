import asyncio
import datetime as dt
import json
import math
from dataclasses import asdict, replace
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.backends.esfamily.query import RawQuery
from python_sift.explain import aexplain, explain, explain_results
from python_sift.query import stopwords, synonyms
from python_sift.schema import dimensions
from python_sift.testing import (
    PLACES,
    TRANSLATED,
    ConformancePlaceIndex,
    ConformancePricedIndex,
    ConformanceTranslatedIndex,
)
from python_sift.testing.languages import _GroupPrices


class Story(sift.Index):
    title = sift.TextField(boost=3)
    section = sift.KeywordField(filterable=True, facetable=True)
    views = sift.IntegerField(sortable=True)
    published = sift.DateField(sortable=True)
    internal_notes = sift.TextField()

    class Meta:
        name = "explained_stories"


STORIES = [
    {
        "id": "secret-id",
        "title": "River path",
        "section": "travel",
        "views": 9,
        "published": dt.date(2025, 1, 1),
        "internal_notes": "secret meeting by the river",
    },
    {
        "id": "second",
        "title": "River crossing",
        "section": "news",
        "views": 0,
        "published": dt.date(2025, 1, 2),
        "internal_notes": "unpublished",
    },
]


def test_planning_runs_real_rules_once_without_a_search(monkeypatch):
    search = (
        Story.search("the river")
        .exclude(Story.section == "sports")
        .facet(Story.section.terms(multi=True).select("travel"))
        .order_by(Story.views.desc())
    )
    backend = search.get_backend()
    monkeypatch.setattr(backend, "execute", lambda *args: pytest.fail("executed"))
    monkeypatch.setattr(backend, "aexecute", lambda *args: pytest.fail("executed"))
    calls = []

    def expand(index, spec, backend):
        calls.append(spec)
        query = stopwords.remove(spec.query, frozenset({"the"}))
        return replace(
            spec, query=synonyms.expand(query, synonyms.parse(["river, stream"]))
        )

    sift.register_rewriter(expand)
    fields = [Story.title, Story.section, Story.views]
    report = explain(search, fields=fields)
    assert len(calls) == 1
    assert report.hits is None
    assert report.before.query == "or [w1 w2] in title^3, field#1^1"
    assert report.after.query == "or [w2 w3] in title^3, field#1^1"
    assert report.after.filters == ("NOT section eq", "section AnyOf")
    assert report.after.sort == ("views desc",)
    assert report.features[sift.Feature.FACET_DISJUNCTIVE] is sift.Support.NATIVE
    assert "does not use relevance" in str(report)
    assert asyncio.run(aexplain(search, fields=fields)) == report
    assert len(calls) == 2
    skipped = explain(search.without_rewrites(), fields=fields)
    assert skipped.before == skipped.after
    assert len(calls) == 2


def test_opaque_nodes_hooks_and_private_values_never_become_report_data(
    search_backends,
):
    search_backends["default"]["OPTIONS"] = {"password": "secret-password"}
    search = (
        Story.search(RawQuery({"match": {"internal_notes": "secret-input"}}))
        .filter(Story.section == "secret-section")
        .filter(sift.DocumentIds(("secret-id",)))
        .native(lambda _: pytest.fail("executed a hook"))
    )
    report = explain(search)
    assert "opaque" in report.after.query
    assert report.features[sift.Feature.REQUEST_HOOKS] is None
    for text in (str(report), repr(report), json.dumps(asdict(report))):
        assert "internal_notes" not in text
        assert "section" not in text
        assert "secret" not in text


def test_hit_evidence_comes_from_one_execution_and_preserves_returned_scores():
    indexing.update(Story, STORIES)
    calls = []
    boosts = Story.search().boost_if(Story.section == "travel", factor=2).spec.boosts

    def promote(index, spec, backend):
        calls.append(spec)
        return replace(spec, boosts=boosts + spec.boosts)

    sift.register_rewriter(promote)
    search = (
        Story.search("river")
        .highlight(Story.title, Story.internal_notes)
        .boost(Story.views)
    )
    fields = [Story.title, Story.views, Story.section]
    report = explain(search, fields=fields, hits=True)
    assert len(calls) == 1
    assert report.hits is not None
    first, second = report.hits
    assert first.highlighted == ("title",)
    assert first.contributions == (2, math.log1p(9))
    assert second.contributions == (1, 0)
    assert first.score == 4 * (1 + math.log1p(9)) * 2
    assert second.score == 3
    assert report.after.sort == ("score desc",)
    assert "internal_notes" not in repr(report)
    assert "river" not in repr(report)
    assert "secret" not in repr(report)
    assert asyncio.run(aexplain(search, fields=fields, hits=True)) == report
    assert len(calls) == 2


def test_results_are_explained_without_rewriting_or_searching_again(monkeypatch):
    indexing.update(Story, STORIES)
    calls = []

    def expand(index, spec, backend):
        calls.append(spec)
        rules = synonyms.parse(["brook => river"])
        return replace(spec, query=synonyms.expand(spec.query, rules))

    sift.register_rewriter(expand)
    search = (
        Story.search("brook").boost(Story.views).highlight(Story.title).cache(False)
    )
    fields = [Story.title, Story.views]
    expected = explain(search, fields=fields, hits=True)
    results = search.execute()
    calls.clear()
    monkeypatch.setattr(
        search.get_backend(), "execute", lambda *args: pytest.fail("executed")
    )
    report = explain_results(search, results, fields=fields)
    assert report == expected
    assert report.before.query != report.after.query
    assert report.hits and report.hits[0].highlighted == ("title",)
    assert calls == []


def test_explaining_results_leaves_their_snapshot_open():
    indexing.update(Story, STORIES)
    search = Story.search().page(1, size=1).snapshot()
    results = search.execute()
    assert explain_results(search, results).hits
    following = Story.search().page(1, size=1).snapshot().after(results.next_cursor)
    assert len(following.execute()) == 1


def test_hidden_missing_and_time_dependent_boosts_are_not_estimated():
    indexing.update(Story, STORIES)
    search = (
        Story.search("river")
        .boost(Story.views)
        .boost_if(Story.section == "travel", factor=2)
        .boost(Story.published, half_life=dt.timedelta(days=365))
        .only(Story.title, Story.section, Story.published)
    )
    report = explain(search, fields=[Story.views, Story.published], hits=True)
    assert report.hits
    assert report.hits[0].contributions == (None, None, None)
    assert "section" not in repr(report)


def test_pins_bypass_boosts_and_exact_boosts_use_the_resolved_comparison():
    indexing.update(Story, STORIES)
    search = Story.search(sift.Pinned(("second",), sift.Match("river"))).boost_exact(
        Story.section
    )
    report = explain(search, hits=True, fields=[Story.section])
    assert report.before.boosts == ("multiply by 2 if exact in section",)
    assert report.after.boosts == ("multiply by 2 if section eq",)
    assert report.hits
    first, second = report.hits
    assert first.pinned and first.contributions == (None,)
    assert not second.pinned and second.contributions == (1,)


def test_native_scores_are_reported_but_their_components_are_not_guessed(
    search_backends: dict[str, Any],
):
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": "sqlite://"},
    }
    indexing.update(Story, STORIES, using=("sqlite",))
    search = Story.search("river").using("sqlite").boost(Story.views)
    report = explain(search, fields=[Story.views], hits=True)
    assert report.hits
    assert [hit.score for hit in report.hits] == [hit.score for hit in search.execute()]
    assert report.hits[0].contributions == (None,)
    assert "opaque" in str(report)


def test_emulated_ranking_and_paging_limits_are_visible_before_execution():
    search = (
        Story.search(sift.UserQuery("river -canal")).boost(Story.views).page(5, size=6)
    )
    backend = search.get_backend()
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {sift.Feature.RANKING_BOOST},
        emulated=backend.features.emulated | {sift.Feature.RANKING_BOOST},
        limits=sift.Limits(max_total_hits=20, max_page_size=5),
    )
    report = explain(search)
    assert report.features[sift.Feature.TEXT_USER_SYNTAX] is sift.Support.EMULATED
    assert report.features[sift.Feature.RANKING_BOOST] is sift.Support.EMULATED
    assert "NOT" in report.after.query
    assert "up to 20" in str(report)
    assert "page size exceeds" in str(report)
    assert "beyond the backend result window" in str(report)


def test_a_snapshot_opened_for_evidence_is_released():
    indexing.update(Story, STORIES)
    search = Story.search().page(1, size=1).snapshot()
    report = asyncio.run(aexplain(search, hits=True))
    assert report.hits and report.hits[0].score is None
    assert report.features[sift.Feature.PAGINATION_SNAPSHOT] is sift.Support.EMULATED
    assert not search.get_backend()._snapshots._entries


def test_selected_nested_facets_explain_the_filter_and_count_matching_elements():
    class Room(sift.Object):
        kind = sift.KeywordField(filterable=True, facetable=True)

    class Hotel(sift.Index):
        rooms = sift.NestedField(Room)

        class Meta:
            name = "explained_hotels"

    indexing.update(
        Hotel, [{"id": "1", "rooms": [{"kind": "single"}, {"kind": "double"}]}]
    )
    rooms = Hotel.rooms
    search = (
        Hotel.search().pick_within(rooms).facet(rooms.kind.terms().select("double"))
    )
    plan = explain(search, fields=[rooms, rooms.kind])
    assert plan.after.filters == ("within rooms: rooms.kind AnyOf",)
    assert plan.features[sift.Feature.FILTER_NESTED] is sift.Support.NATIVE
    report = explain(search, hits=True, fields=[rooms])
    assert report.hits and report.hits[0].matched_elements == {"rooms": 1}
    assert "double" not in repr(report)


def test_hybrid_fallback_overrides_native_capability_without_revealing_the_vector():
    query = ConformancePlaceIndex.embedding.nearest([0.123456, 0, 1], k=4)
    search = ConformancePlaceIndex.search().hybrid("sea", query, semantic_ratio=0.3)
    backend = search.get_backend()
    backend.features = replace(
        backend.features,
        supported=backend.features.supported | {sift.Feature.VECTOR_HYBRID},
    )
    report = explain(search)
    assert report.features[sift.Feature.VECTOR_HYBRID] is sift.Support.EMULATED
    assert "semantic_ratio=0.3" in report.after.query
    assert "reciprocal rank" in str(report)
    assert "0.123456" not in repr(report)


def test_translated_fields_show_their_declared_names_and_real_boosts():
    indexing.update(ConformanceTranslatedIndex, TRANSLATED)
    title = ConformanceTranslatedIndex.title
    category = ConformanceTranslatedIndex.category
    search = (
        ConformanceTranslatedIndex.search("ketel", fields=[title])
        .language("nl")
        .highlight(title)
        .filter(category == "Keuken")
        .boost_if(category == "Keuken", factor=2)
    )
    report = explain(search, fields=[title, category], hits=True)
    assert report.after.query == "or [w1] in title^1, title^0.5"
    assert report.after.filters == ("category eq",)
    assert report.after.boosts == ("multiply by 2 if category eq",)
    assert report.hits and report.hits[0].highlighted == ("title",)
    assert report.hits[0].contributions == (2,)
    assert "_nl" not in repr(report) and "_en" not in repr(report)
    hidden = explain(
        search, fields=[ConformanceTranslatedIndex.field("category_nl")], hits=True
    )
    assert "category" not in repr(hidden)
    assert hidden.hits and hidden.hits[0].contributions == (None,)


def test_a_fallback_in_a_trimmed_document_cannot_explain_a_condition():
    row = {**TRANSLATED[1], "category_nl": None}
    indexing.update(ConformanceTranslatedIndex, [row])
    category = ConformanceTranslatedIndex.category
    search = (
        ConformanceTranslatedIndex.search()
        .language("nl")
        .boost_if(category == "Garden", factor=2)
    )
    complete = explain(search, fields=[category], hits=True)
    assert complete.hits and complete.hits[0].contributions == (1,)
    trimmed = explain(search.only(category), fields=[category], hits=True)
    assert trimmed.hits and trimmed.hits[0].contributions == (None,)


def test_only_the_selected_dimensions_price_can_explain_its_boost():
    dimensions.register("customer_group", _GroupPrices())
    try:
        indexing.update(
            ConformancePricedIndex,
            [{"id": "1", "name": "Lamp", "prices": {"wholesale": 3, "retail": 9}}],
        )
        price = ConformancePricedIndex.price
        retail = ConformancePricedIndex.field("price_retail")
        search = (
            ConformancePricedIndex.search()
            .for_keys(customer_group="wholesale")
            .order_by(price.asc())
            .boost(price)
            .boost(retail)
        )
        for page in (search, search.only(price)):
            report = explain(page, fields=[price, retail], hits=True)
            assert report.after.sort == ("price asc",)
            assert report.hits and report.hits[0].contributions == (math.log1p(3), None)
            assert "wholesale" not in repr(report) and "retail" not in repr(report)
    finally:
        dimensions.register("customer_group", None)


def test_counting_words_emulates_relaxation_and_spacing_even_with_native_support():
    search = Story.search(
        sift.Match("river bank", at_least=2, relax=True, split_join=True)
    )
    backend = search.get_backend()
    counting = sift.Feature.TEXT_MINIMUM_MATCH
    native = {sift.Feature.TEXT_RELAX, sift.Feature.TEXT_SPLIT_JOIN}
    backend.features = replace(
        backend.features,
        supported=(backend.features.supported | native) - {counting},
        emulated=backend.features.emulated | {counting},
    )
    report = explain(search)
    assert all(report.features[key] is sift.Support.EMULATED for key in native)


def test_position_cursors_still_explain_reranking_and_its_contributions(
    search_backends,
):
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": "sqlite://"},
    }
    indexing.update(Story, STORIES, using=("sqlite",))
    search = Story.search().using("sqlite").boost(Story.views).page(1, size=1)
    backend = search.get_backend()
    emulated = {sift.Feature.RANKING_BOOST, sift.Feature.PAGINATION_CURSOR_BY_RELEVANCE}
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - emulated,
        emulated=backend.features.emulated | emulated,
    )
    cursor = search.execute().next_cursor
    assert cursor
    page = search.after(cursor)
    assert "reranks all matches" in str(explain(page))
    report = explain(page, fields=[Story.views], hits=True)
    assert report.hits and report.hits[0].contributions == (0,)
    assert cursor not in repr(report)


def test_proximity_reports_a_local_lift_without_query_words():
    indexing.update(ConformancePlaceIndex, PLACES)
    body = ConformancePlaceIndex.body
    search = ConformancePlaceIndex.search("quiet sea").boost_proximity(body, weight=8)
    report = explain(search, fields=[body], hits=True)
    assert report.after.boosts == ("proximity(body) weight=8",)
    assert report.features[sift.Feature.RANKING_BOOST] is sift.Support.EMULATED
    assert report.hits and report.hits[0].contributions == (2,)
    assert "quiet" not in repr(report)
    assert "reranks all matches" in str(report)


def test_distance_lift_is_reported_without_either_coordinate():
    indexing.update(ConformancePlaceIndex, PLACES)
    location = ConformancePlaceIndex.location
    origin = sift.GeoPoint(52.123456, 4.654321)
    search = ConformancePlaceIndex.search().boost_distance(
        location, origin, half_life_km=5
    )
    report = explain(search, fields=[location], hits=True)
    assert report.after.boosts == ("distance(location) weight=1 half_life=5km",)
    assert report.hits
    (lift,) = report.hits[0].contributions
    assert lift is not None and lift > 0 and report.hits[0].score == 1 + lift
    assert "52.123456" not in repr(report) and "4.654321" not in repr(report)
    hidden = explain(search, hits=True)
    assert hidden.hits and hidden.hits[0].contributions == (None,)
