"""Moving results up or down: rules made in the console, compared before
saving, and applied to visitors' searches."""

import datetime as dt
import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.test import Client
from django.utils import timezone

import pytest

import python_sift as sift
from django_sift import configuration
from django_sift.configuration import drift, ranking_rules, rewrites
from django_sift.console import capabilities
from django_sift.models import AppliedSchema, FieldConfig, RankingRule
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.query.nodes import Within
from tests.helpers import added_field
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

INDEX = "/admin/django_sift/searchindex/testapp.article/"
BASE = INDEX + "ranking-rules/"
FOOD = {"field": "category", "op": "is", "values": ["food"]}


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    for title, category, views in (
        ("Search engines", "dev", 10),
        ("Search basics", "dev", 20),
        ("Search for food", "food", 30),
    ):
        Article.objects.create(title=title, category=category, views=views)
    indexing.update(ArticleIndex)


def rule(*conditions: dict[str, Any], **values: Any) -> RankingRule:
    found = RankingRule(
        index_name="testapp.article",
        conditions=list(conditions or [FOOD]),
        **{"factor": 5.0, **values},
    )
    found.full_clean()
    found.save()
    return found


def titles(search: Any = None) -> list[str]:
    search = ArticleIndex.search("search") if search is None else search
    return [hit.doc.title for hit in search.execute()]


def form(*conditions: tuple[str, str, str], **values: str) -> dict[str, str]:
    rows = conditions or (("category", "is", "food"),)
    data = {
        "conditions-TOTAL_FORMS": str(len(rows)),
        "conditions-INITIAL_FORMS": "0",
        "effect": "much_higher",
        "exact": "",
        "query": "",
        "match_type": "contains",
        "when_field": "",
        "when_value": "",
        "enabled": "yes",
        "active_from": "",
        "active_until": "",
        "note": "",
        "pk": "",
        **values,
    }
    for number, (field, op, value) in enumerate(rows):
        data |= {
            f"conditions-{number}-field": field,
            f"conditions-{number}-op": op,
            f"conditions-{number}-values": value,
        }
    return data


def test_a_rule_moves_items_in_visitors_searches_and_pages(client):
    assert titles()[0] != "Search for food"
    saved = rule()
    assert titles()[0] == "Search for food"
    assert titles(ArticleIndex.search())[0] == "Search for food", "without text too"
    answered = client.get("/managed.json", {"q": "search"}).json()["hits"]
    assert answered[0]["id"] == str(Article.objects.get(category="food").pk)
    assert titles(ArticleIndex.search("search").without_rewrites())[0] != (
        "Search for food"
    )
    saved.enabled = False
    saved.save()
    assert titles()[0] != "Search for food"


def test_a_rule_moves_items_down():
    rule({"field": "category", "op": "is_not", "values": ["food"]}, factor=0.5)
    assert titles()[0] == "Search for food"


def test_a_rule_counts_only_while_its_scheduled_and_for_its_searches():
    now = timezone.now()
    scheduled = rule(active_from=now + dt.timedelta(days=1))
    assert titles()[0] != "Search for food"
    scheduled.active_from = now - dt.timedelta(days=1)
    scheduled.query = "engines"
    scheduled.save()
    assert not ArticleIndex.search("search").rewritten().boosts
    assert ArticleIndex.search("search engines").rewritten().boosts
    scheduled.query, scheduled.when_field, scheduled.when_value = "", "category", "food"
    scheduled.save()
    assert not ArticleIndex.search("search").rewritten().boosts
    narrowed = ArticleIndex.search("search").filter(ArticleIndex.category == "food")
    assert narrowed.rewritten().boosts


class Offer(sift.Index):
    """A field of every kind a rule can look at."""

    class Variant(sift.Object):
        color = sift.KeywordField(filterable=True)
        size = sift.KeywordField(filterable=True)

    title = sift.TextField()
    brand = sift.KeywordField(null=True, filterable=True)
    on_sale = sift.BooleanField(filterable=True)
    price = sift.DecimalField(filterable=True)
    rating = sift.FloatField(filterable=True)
    released = sift.DateField(filterable=True)
    updated = sift.DateTimeField(filterable=True)
    variants = sift.NestedField(Variant)
    secret = sift.KeywordField(null=True)

    class Meta:
        name = "ranking_rules_offers"


TODAY = dt.date(2026, 5, 20)


def offer(**values: Any) -> dict[str, Any]:
    return {
        "id": "1",
        "title": "Kettle",
        "brand": "Acme, Inc",
        "on_sale": True,
        "price": Decimal("19.95"),
        "rating": 4.5,
        "released": TODAY - dt.timedelta(days=7),
        "updated": dt.datetime(2026, 5, 20, 9, tzinfo=dt.UTC),
        "variants": [{"color": "red", "size": "S"}, {"color": "blue", "size": "M"}],
        **values,
    }


@pytest.mark.parametrize(
    ("field", "op", "values", "matches"),
    [
        ("brand", "is", ["Acme, Inc"], True),
        ("brand", "is", ["Other", "Acme, Inc"], True),
        ("brand", "is_not", ["Other", "Acme, Inc"], False),
        ("brand", "exists", [], True),
        ("on_sale", "is", ["yes"], True),
        ("on_sale", "is", ["no"], False),
        ("price", "at_least", ["19,95"], True),
        ("price", "at_most", ["19.94"], False),
        ("rating", "between", ["4.5", "4.5"], True),
        ("released", "last_days", ["7"], True),
        ("released", "last_days", ["6"], False),
        ("released", "before", ["2026-05-13"], False),
        ("released", "after", ["2026-05-13"], False),
        ("released", "after", ["2026-05-12"], True),
        ("updated", "last_days", ["1"], True),
        ("updated", "after", ["2026-05-20"], False),
        ("updated", "before", ["2026-05-21"], True),
    ],
)
def test_every_way_of_comparing_a_field(field, op, values, matches):
    indexing.update(Offer, [offer()])
    try:
        condition = ranking_rules.parse(
            Offer, {"field": field, "op": op, "values": values}
        )
        stored = json.loads(json.dumps(ranking_rules.as_json(Offer, condition)))
        assert ranking_rules.parse(Offer, stored) == condition, "kept as JSON"
        node = ranking_rules.as_node(Offer, [condition], TODAY)
        assert bool(Offer.search().filter(node).execute().total) is matches
    finally:
        indexing.clear(Offer)


def test_conditions_on_a_nested_field_hold_for_one_element():
    conditions = [
        ranking_rules.parse(Offer, {"field": field, "op": "is", "values": [value]})
        for field, value in (("variants.color", "red"), ("variants.size", "M"))
    ]
    node = ranking_rules.as_node(Offer, conditions, TODAY)
    assert isinstance(node, Within)
    indexing.update(Offer, [offer()])
    try:
        assert Offer.search().filter(node).execute().total == 0, "red S, blue M"
    finally:
        indexing.clear(Offer)


@pytest.mark.parametrize(
    ("raw", "says"),
    [
        ({}, "Pick a field"),
        ({"field": "gone", "op": "is", "values": ["x"]}, "no field"),
        ({"field": "secret", "op": "is", "values": ["x"]}, "can't narrow"),
        ({"field": "price", "op": "is", "values": ["1"]}, "Say how to compare"),
        ({"field": "price", "op": "at_least", "values": ["cheap"]}, "isn't a number"),
        ({"field": "price", "op": "between", "values": ["5"]}, "both"),
        ({"field": "price", "op": "between", "values": ["5", "1"]}, "comes first"),
        ({"field": "brand", "op": "is", "values": []}, "Give a value"),
        ({"field": "released", "op": "last_days", "values": ["0"]}, "number of days"),
        ({"field": "released", "op": "before", "values": ["May"]}, "isn't a date"),
    ],
)
def test_a_condition_that_doesnt_fit_says_whats_wrong(raw, says):
    with pytest.raises(ranking_rules.ConditionError, match=says):
        ranking_rules.parse(Offer, raw)


def test_a_model_checks_itself():
    for values, field in (
        ({"factor": 1}, "factor"),
        ({"query": "!"}, "query"),
        ({"when_field": "category"}, "when_value"),
        ({"index_name": "nope"}, "index_name"),
        ({"conditions": []}, "conditions"),
    ):
        row = RankingRule(
            **{"index_name": "testapp.article", "conditions": [FOOD], **values}
        )
        with pytest.raises(ValidationError) as caught:
            row.full_clean()
        assert field in caught.value.message_dict


def test_relative_days_keep_a_searchs_place_in_the_cache_all_day(monkeypatch):
    condition = {"field": "updated", "op": "last_days", "values": ["7"]}
    row = ranking_rules.ScheduledRankingRule(({**condition},), 2.0)
    first = row.rule(Offer)
    assert first == row.rule(Offer)
    monkeypatch.setattr(timezone, "localdate", lambda: TODAY)
    assert first != row.rule(Offer), "a new day, a new window"


def test_a_field_that_disappears_leaves_searches_working_and_is_said(
    admin_client, caplog
):
    saved = rule()
    broken = [{**FOOD, "field": "gone"}]
    RankingRule.objects.filter(pk=saved.pk).update(conditions=broken)
    rewrites.loader.invalidate()
    assert len(titles()) == 3
    assert "leave a ranking rule out" in caplog.text
    page = admin_client.get(BASE).content.decode()
    assert "Does nothing now." in page
    assert page.count("no field “gone” any more") == 1, "said on the rule itself"
    assert "no field “gone” any more" in admin_client.get(INDEX).content.decode()
    editor = admin_client.get(f"{BASE}{saved.pk}/").content.decode()
    assert "This rule does nothing now." in editor
    (notice,) = drift.notices(ArticleIndex)
    assert notice.kind == "rule" and "no field “gone”" in notice.message


def test_a_field_waits_for_the_rebuild_that_stores_it(admin_client):
    drift.record_applied(ArticleIndex, "default")
    added_field(index_name="testapp.article", name="size", source="meta", key="size")
    configuration.loader.invalidate()
    waiting = rule({"field": "size", "op": "is", "values": ["short"]})
    assert not ArticleIndex.search("search").rewritten().boosts
    assert "once the search index is rebuilt" in ranking_rules.problem(
        ArticleIndex, waiting
    )
    indexing.rebuild(ArticleIndex)
    drift.record_applied(ArticleIndex, "default")
    assert ArticleIndex.search("search").rewritten().boosts
    FieldConfig.objects.get(name="size").delete()
    assert len(titles()) == 3
    assert AppliedSchema.objects.exists()


def test_a_rule_is_made_changed_and_deleted(admin_client):
    response = admin_client.post(BASE + "new/", form(note="Spring"))
    saved = RankingRule.objects.get()
    assert response["Location"] == f"{BASE}{saved.pk}/"
    assert (saved.conditions, saved.factor, saved.note) == ([FOOD], 5.0, "Spring")
    page = admin_client.get(f"{BASE}{saved.pk}/").content.decode()
    assert "Category is food" in page
    changed = form(("views", "between", "10\n20"), effect="", exact="0,3", query="tea")
    admin_client.post(f"{BASE}{saved.pk}/", changed)
    saved.refresh_from_db()
    assert saved.conditions == [{"field": "views", "op": "between", "values": [10, 20]}]
    assert (saved.factor, saved.query) == (0.3, "tea")
    listed = admin_client.get(BASE).content.decode()
    assert "Views is between 10 and 20" in listed and "Lower (×0.3)" in listed
    assert "When a search contains “tea”" in listed
    admin_client.post(f"{BASE}{saved.pk}/", {"action": "delete"})
    assert not RankingRule.objects.exists()


def test_mistakes_are_said_where_they_are(admin_client):
    for data, says in (
        (form(("", "", "")), "Say which items it moves"),
        (form(("views", "at_least", "many")), "isn’t a number"),
        (form(effect=""), "Say which way"),
        (form(effect="", exact="1"), "changes nothing"),
        (form(effect="", exact="5000"), "less than or equal to"),
        (form(when_field="category"), "Give both the field"),
    ):
        page = admin_client.post(BASE + "new/", data).content.decode()
        assert says.replace("’", "&#x27;") in page or says in page, says
    assert not RankingRule.objects.exists()


def test_a_removed_condition_is_dropped(admin_client):
    data = form(("category", "is", "food"), ("views", "exists", ""))
    admin_client.post(BASE + "new/", {**data, "conditions-0-DELETE": "on"})
    assert RankingRule.objects.get().conditions == [
        {"field": "views", "op": "exists", "values": []}
    ]


def test_the_list_turns_a_rule_off_at_once(admin_client):
    saved = rule()
    admin_client.post(BASE, {"pk": saved.pk, "action": "toggle"})
    assert titles()[0] != "Search for food"
    saved.refresh_from_db()
    assert not saved.enabled
    admin_client.post(BASE, {"pk": saved.pk, "action": "delete"})
    gone = admin_client.post(BASE, {"pk": saved.pk, "action": "toggle"}, follow=True)
    assert "isn&#x27;t there any more" in gone.content.decode()


def test_the_preview_compares_results_without_and_with_an_unsaved_rule(admin_client):
    page = admin_client.post(BASE + "preview/", form() | {"try": "search"})
    text = page.content.decode()
    without, with_it = text.split("With the rule")
    assert without.index("Search engines") < without.index("Search for food")
    assert with_it.index("Search for food") < with_it.index("Search engines")
    assert "Up 2 places" in with_it and "1 item matches." in text
    assert titles()[0] != "Search for food", "a preview saves nothing"


def test_the_preview_replaces_the_saved_rule_and_says_when_nothing_moves(admin_client):
    saved = rule()
    unsaved = form(("category", "is", "dev"), pk=str(saved.pk))
    text = admin_client.post(BASE + "preview/", unsaved | {"try": "search"})
    assert "stay as they are" in text.content.decode(), "dev already leads without it"

    def shown(data: dict[str, str]) -> str:
        return admin_client.post(BASE + "preview/", data).content.decode()

    other = shown(form(query="gift") | {"try": "search"})
    assert "it's for “gift”" in other
    assert "No item matches" in shown(form(("category", "is", "x")))
    assert "Give a value" in shown(form(("category", "is", "")))
    assert "Tried where Category: food" in shown(
        form(when_field="category", when_value="food")
    )


def test_the_editor_offers_a_fields_real_values(admin_client):
    def offered(**query: str) -> Any:
        return admin_client.get(BASE + "values/", query)

    facet = offered(field="category").json()
    assert facet == {
        "values": [{"value": "dev", "count": 2}, {"value": "food", "count": 1}],
        "complete": True,
    }
    assert offered(field="category", q="fo").json()["values"] == [
        {"value": "food", "count": 1}
    ]
    assert offered(field="author_name").json()["values"] == []
    assert offered(field="views").status_code == 400


def test_trying_a_search_shows_the_rules_that_move_its_results(admin_client):
    rule()
    rule(query="gift")
    page = admin_client.get(INDEX + "search/", {"q": "search"}).content.decode()
    assert "Your rules changed this search:" in page
    assert "Category is food</a>: much higher" in page
    assert page.count("Moved up: Category is food.") == 1, "on the one it moved"
    sorted_ = {"q": "search", "sort": "views"}
    if "views" in page:
        assert admin_client.get(INDEX + "search/", sorted_).status_code == 200
    tried = admin_client.get(INDEX + "relevance/", {"try": "search"}).content.decode()
    assert "Category is food: much higher" in tried


def test_viewing_and_editing_need_their_permissions(client):
    saved = rule()
    user = User.objects.create_user("viewer", is_staff=True)
    user.user_permissions.set(
        Permission.objects.filter(codename__in=["view_indexjob", "view_rankingrule"])
    )
    client.force_login(user)
    listed = client.get(BASE).content.decode()
    assert "Category is food" in listed and "New rule" not in listed
    assert client.get(f"{BASE}{saved.pk}/").status_code == 200
    assert client.post(BASE + "preview/", form()).status_code == 200
    assert client.post(BASE + "new/", form()).status_code == 403
    assert client.post(BASE, {"pk": saved.pk, "action": "toggle"}).status_code == 403
    outsider = User.objects.create_user("outsider", is_staff=True)
    outsider.user_permissions.set(Permission.objects.filter(codename="view_indexjob"))
    client.force_login(outsider)
    for path in ("", "new/", f"{saved.pk}/", "values/?field=category"):
        assert client.get(BASE + path).status_code == 403


def test_an_engine_that_cant_move_results_has_no_page_for_it(
    admin_client: Client, monkeypatch
):
    saved = rule()
    feature = capabilities.SECTIONS["ranking_rules"]
    backend = backends["default"]
    features = backend.features
    monkeypatch.setattr(
        backend, "features", replace(features, supported=features.supported - {feature})
    )
    assert len(titles()) == 3
    assert "can't move" in ranking_rules.problem(ArticleIndex, saved)
    answer = admin_client.get(BASE, follow=True)
    assert answer.redirect_chain == [(INDEX, 302)]


def test_an_engine_that_counts_a_few_rules_takes_the_first_and_says_so(
    admin_client, monkeypatch
):
    first = rule({"field": "views", "op": "exists", "values": []})
    second = rule()
    backend = backends["default"]
    limits = replace(backend.features.limits, max_boost_conditions=1)
    monkeypatch.setattr(backend, "features", replace(backend.features, limits=limits))
    assert len(ArticleIndex.search("search").rewritten().boosts) == 1
    assert "counts 1 rule in one search" in admin_client.get(BASE).content.decode()
    page = admin_client.get(INDEX + "search/", {"q": "search"}).content.decode()
    assert "Views has a value" in page and "Category is food" not in page
    shown = admin_client.post(BASE + "preview/", form(pk=str(second.pk)))
    assert "counts 1 rule in one search" in shown.content.decode()
    shown = admin_client.post(BASE + "preview/", form(pk=str(first.pk)))
    assert "counts 1 rule" not in shown.content.decode(), "it keeps its place"


def test_rules_belong_to_an_index_not_to_its_partitions():
    from tests.test_partitioned import Catalog

    parsed = RankingRule(index_name="partitioned_catalog", conditions=[FOOD])
    parsed.save()
    rewrites.loader.invalidate()
    partition = Catalog.in_partition("acme")
    assert rewrites.rules_name(partition) == "partitioned_catalog"
    assert rewrites.loader.get().ranking["partitioned_catalog"]
    assert rewrites.index_ranking_rules(partition) == [], "its field isn't there"


def saved_as(conditions: Any, **values: Any) -> RankingRule:
    """A rule written past the checks: by older code, a script or a shell."""
    row = rule()
    RankingRule.objects.filter(pk=row.pk).update(conditions=conditions, **values)
    rewrites.loader.invalidate()
    row.refresh_from_db()
    return row


BROKEN: dict[str, tuple[Any, dict[str, Any]]] = {
    "a date past the calendar": (
        [{"field": "published_on", "op": "after", "values": ["9999-12-31"]}],
        {},
    ),
    "a date before it": (
        [{"field": "seen_at", "op": "before", "values": ["0001-01-01"]}],
        {},
    ),
    "a number of thousands of digits": (
        [{"field": "seen_at", "op": "last_days", "values": ["9" * 5000]}],
        {},
    ),
    "a condition that is text": (["views"], {}),
    "conditions that are a number": (5, {}),
    "values that are a number": (
        [{"field": "category", "op": "is", "values": 5}],
        {},
    ),
    "a comparison that is a list": (
        [{"field": "category", "op": ["is"], "values": [["a"]]}],
        {},
    ),
    "a match type nobody knows": ([FOOD], {"match_type": "nope"}),
    "a factor of nothing": ([FOOD], {"factor": 0}),
}


DISTANT = dt.datetime(9999, 12, 31, 23, 30, tzinfo=dt.UTC)
"""A moment that has no local time east of UTC."""


@pytest.fixture
def dated(settings):
    """The article index with a day and a moment to compare."""
    settings.TIME_ZONE = "Europe/Amsterdam"
    for name, kind in (("published_on", "date"), ("seen_at", "datetime")):
        added_field(
            index_name="testapp.article", name=name, type=kind, source="meta", key="x"
        )
    configuration.loader.invalidate()
    indexing.update(ArticleIndex)


@pytest.mark.parametrize("broken", BROKEN)
def test_a_broken_rule_never_breaks_searches_or_the_page_to_fix_it(
    dated, admin_client, client, broken
):
    conditions, values = BROKEN[broken]
    bad = saved_as(conditions, **values)
    good = rule()
    assert titles()[0] == "Search for food", "the other rule still counts"
    assert client.get("/managed.json", {"q": "search"}).status_code == 200
    assert ranking_rules.problem(ArticleIndex, bad)
    for path in (
        INDEX,
        BASE,
        f"{BASE}{bad.pk}/",
        INDEX + "search/?q=search",
        INDEX + "relevance/?try=search",
        "/admin/django_sift/searchindex/",
        "/admin/django_sift/rankingrule/",
        f"/admin/django_sift/rankingrule/{bad.pk}/change/",
    ):
        assert admin_client.get(path).status_code == 200, path
    assert admin_client.get(BASE).content.decode().count("Does nothing now.") == 1
    admin_client.post(BASE, {"pk": bad.pk, "action": "toggle"})
    bad.refresh_from_db()
    assert not bad.enabled
    admin_client.post(f"{BASE}{bad.pk}/", form())
    bad.refresh_from_db()
    assert bad.conditions == [FOOD], "and it can be fixed there"
    assert good.pk != bad.pk


def test_a_rule_that_fails_in_a_way_nobody_foresaw_is_left_out(
    admin_client, monkeypatch
):
    bad = rule({"field": "views", "op": "at_least", "values": ["1"]})
    rule()
    as_node = ranking_rules.as_node

    def failing(index, conditions, today):
        conditions = list(conditions)
        if conditions[0].field == "views":
            raise RuntimeError("surprise")
        return as_node(index, conditions, today)

    monkeypatch.setattr(ranking_rules, "as_node", failing)
    assert titles()[0] == "Search for food"
    for path in (INDEX, BASE, f"{BASE}{bad.pk}/", INDEX + "search/?q=search"):
        assert admin_client.get(path).status_code == 200, path
    shown = admin_client.post(BASE + "preview/", form(("views", "at_least", "1")))
    assert shown.status_code == 200


@pytest.mark.parametrize("day", ["1899-12-31", "2201-01-01", "9999-12-31"])
def test_days_no_calendar_needs_are_refused(dated, admin_client, day):
    page = admin_client.post(BASE + "new/", form(("published_on", "after", day)))
    assert "Give a date between 1900 and 2200." in page.content.decode()
    scheduled = form(active_until=f"{day}T23:59")
    page = admin_client.post(BASE + "new/", scheduled).content.decode()
    assert "Give a date between 1900 and 2200." in page
    assert not RankingRule.objects.exists()


def test_a_rule_for_a_value_of_a_field_thats_gone_can_be_previewed(admin_client):
    bad = saved_as([FOOD], when_field="gone", when_value="x")
    data = form(when_field="gone", when_value="x", pk=str(bad.pk))
    assert admin_client.post(BASE + "preview/", data).status_code == 200


def test_rules_work_without_time_zones(dated, settings, admin_client):
    settings.USE_TZ = False
    Article.objects.update(tags="")
    for conditions in (
        [FOOD],
        [{"field": "seen_at", "op": "last_days", "values": ["7"]}],
        [{"field": "seen_at", "op": "before", "values": ["2026-01-01"]}],
        [{"field": "published_on", "op": "after", "values": ["2026-01-01"]}],
    ):
        saved = rule(*conditions, active_until=dt.datetime(2100, 1, 1))
        assert ranking_rules.problem(ArticleIndex, saved) == ""
        assert len(ArticleIndex.search("search").rewritten().boosts) == 1
        assert admin_client.get(BASE).status_code == 200
        saved.delete()


def test_a_naive_day_starts_when_the_site_says(settings):
    settings.USE_TZ = False
    condition = ranking_rules.parse(
        Offer, {"field": "updated", "op": "before", "values": ["2026-05-21"]}
    )
    node: Any = ranking_rules.as_node(Offer, [condition], TODAY)
    assert node.value == dt.datetime(2026, 5, 21)


def test_pages_take_as_many_queries_for_many_rules_as_for_two(admin_client):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    paths = (INDEX, BASE, INDEX + "search/?q=search", "/admin/django_sift/searchindex/")
    counts = []
    for number in (2, 20):
        while RankingRule.objects.count() < number:
            rule()
        counts.append([])
        for path in paths:
            admin_client.get(path)
            with CaptureQueriesContext(connection) as queries:
                assert admin_client.get(path).status_code == 200
            counts[-1].append(len(queries))
    assert counts[0] == counts[1]


@pytest.mark.parametrize("model", ["rankingrule", "curation", "synonymrule"])
def test_the_admins_list_turns_a_broken_row_off(admin_client, model):
    from django.apps import apps

    kind: Any = apps.get_model("django_sift", model)
    if model == "rankingrule":
        row: Any = saved_as([{**FOOD, "field": "gone"}])
    elif model == "curation":
        row = kind.objects.create(index_name="testapp.article", query="empty")
    else:
        row = kind.objects.create(rule="only one term")
    data = {
        "form-TOTAL_FORMS": "1",
        "form-INITIAL_FORMS": "1",
        "form-0-id": str(row.pk),
        "_save": "Save",
    }
    answer = admin_client.post(f"/admin/django_sift/{model}/", data)
    assert answer.status_code == 302
    row.refresh_from_db()
    assert not row.enabled


@pytest.mark.parametrize(
    ("typed", "says"),
    [
        ("1,000", "Write 1000 without separators, or 1.0000 for a fraction."),
        ("1.250", "Write 1250 without separators, or 1.2500 for a fraction."),
        ("-12,500", "Write -12500 without separators, or -12.5000 for a fraction."),
        ("1,000,000", "Write 1000000 without separators."),
        ("1.000.000", "Write 1000000 without separators."),
    ],
)
def test_a_number_that_can_be_read_two_ways_is_asked_about(typed, says):
    from django_sift.console.ranking_rules import Conditions

    def errors(*values: str, field: str = "price", op: str = "at_least") -> str:
        rows = Conditions(form((field, op, "\n".join(values))), index=Offer)
        rows.is_valid()
        return str(rows.errors)

    assert says in errors(typed)
    assert says in errors("1", typed, op="between")
    assert says in errors(typed, field="rating")
    for clear in ("1000", "1,5", "0,125", "0.125", "1234,567", "1.0000", "12,50"):
        assert errors(clear) == "[{}]", clear


def test_a_saved_fraction_can_be_saved_again():
    from django_sift.console.ranking_rules import Conditions, _initial

    raw = {"field": "price", "op": "at_least", "values": ["1.2500"]}
    stored = ranking_rules.as_json(Offer, ranking_rules.parse(Offer, raw))
    for value in ("1.125", 1.125, *stored["values"]):
        (row,) = _initial([{**stored, "values": [value]}])
        rows = Conditions(form(("price", "at_least", row["values"])), index=Offer)
        assert rows.is_valid(), rows.errors
        (again,) = rows.conditions()
        (parsed,) = ranking_rules.parse(Offer, again).values
        assert parsed == Decimal(str(value))


@pytest.mark.parametrize("name", ["active_from", "active_until"])
def test_a_stored_moment_without_a_local_time_locks_nobody_out(
    dated, admin_client, name
):
    bad = saved_as([FOOD], **{name: DISTANT})
    assert len(titles()) == 3
    for path in (INDEX, BASE, f"{BASE}{bad.pk}/", INDEX + "search/?q=search"):
        assert admin_client.get(path).status_code == 200, path
    admin_client.post(f"{BASE}{bad.pk}/", form())
    bad.refresh_from_db()
    assert getattr(bad, name) is None


@pytest.mark.parametrize("typed", ["1,000", "1.000", "1,000,000"])
@pytest.mark.parametrize("field", ["price", "rating", "views"])
def test_an_ambiguous_number_is_refused_wherever_its_written(typed, field, monkeypatch):
    from python_sift.registry import registry

    index = ArticleIndex if field == "views" else Offer
    if index is Offer:
        monkeypatch.setitem(registry._indexes, Offer._meta.name, Offer)
    for op, values in (("at_least", [typed]), ("between", ["1", typed])):
        row = RankingRule(
            index_name=index._meta.name,
            conditions=[{"field": field, "op": op, "values": values}],
        )
        with pytest.raises(ValidationError, match="without separators"):
            row.full_clean()


def test_numbers_kept_as_json_are_never_ambiguous():
    for given in ("1.1250", 1.125, 1, "12", "0.125"):
        raw = {"field": "price", "op": "at_least", "values": [given]}
        condition = ranking_rules.parse(Offer, raw)
        assert condition.values == (Decimal(str(given)),)
        stored = json.loads(json.dumps(ranking_rules.as_json(Offer, condition)))
        assert ranking_rules.parse(Offer, stored) == condition
