"""Popularity: what visitors click and buy, as a score per document that
lifts it in searches."""

import datetime as dt
from io import StringIO
from typing import Any

from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import Client, RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

import pytest

import django_sift as sift
from django_sift import clock
from django_sift.configuration import rewrites
from django_sift.contrib.analytics import conversions, popularity, recording
from django_sift.contrib.analytics.models import (
    DocumentPopularity,
    SearchQueryDay,
    SearchResultDay,
)
from django_sift.signals import result_clicked
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.exceptions import ConfigurationError
from python_sift.registry import registry
from python_sift.schema import popularity as measured
from python_sift.schema.embedders import FunctionEmbedder
from tests.testapp.models import Article

pytestmark = pytest.mark.django_db

BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"
NAME = "popularity.article"


class Popular(sift.ModelIndex):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    views = sift.IntegerField(sortable=True)
    popularity = sift.PopularityField()

    class Meta:
        model = Article
        name = NAME


class Catalogs(sift.ModelIndex):
    """The same articles in an index per customer."""

    title = sift.TextField()
    popularity = sift.PopularityField()

    class Meta:
        model = Article
        name = "popularity.catalogs"
        partitions = sift.Partitions(("acme", "globex"))


class Rated(sift.ModelIndex):
    """One the admin's ranking rules can look into."""

    title = sift.TextField()
    views = sift.IntegerField(filterable=True)
    popularity = sift.PopularityField()

    class Meta:
        model = Article
        name = "popularity.rated"


embedded: list[str] = []


def embed(texts: list[str]) -> list[list[float]]:
    embedded.extend(texts)
    return [[float(len(text)), 1.0] for text in texts]


class Embedded(sift.ModelIndex):
    title = sift.TextField()
    body = sift.TextField()
    meaning = sift.VectorField(
        embedder=FunctionEmbedder(embed, dims=2), embed_from=["title", "body"]
    )
    popularity = sift.PopularityField()

    class Meta:
        model = Article
        name = "popularity.embedded"


@pytest.fixture(autouse=True)
def registered(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    registry.register(Popular)
    registry.register(Catalogs)
    registry.register(Rated)
    cache.clear()
    yield
    registry.unregister(Rated)
    registry.unregister(Popular)
    registry.unregister(Catalogs)


@pytest.fixture
def articles():
    found = [Article.objects.create(title=f"Desk lamp {n}") for n in range(4)]
    indexing.rebuild(Popular)
    indexing.rebuild(Catalogs)
    return found


def visitor(address: str = "203.0.113.7", agent: str = BROWSER) -> Client:
    return Client(HTTP_USER_AGENT=agent, REMOTE_ADDR=address)


def searched(index_name: str = NAME, query: str = "lamp") -> None:
    SearchQueryDay.objects.create(
        index_name=index_name, query=query, day=clock.today(), searches=1
    )


def click(
    document_id: Any,
    position: int = 1,
    address: str = "203.0.113.7",
    index: type[sift.Index] = Popular,
    agent: str = BROWSER,
) -> None:
    request = RequestFactory().post(
        "/search/", HTTP_USER_AGENT=agent, REMOTE_ADDR=address
    )
    result_clicked.send(
        sender=index,
        request=request,
        query="lamp",
        document_id=str(document_id),
        position=position,
    )


def counted(
    document: Any, count: float, *, back: int = 0, kind: str = "", index_name=NAME
) -> None:
    SearchResultDay.objects.create(
        index_name=index_name,
        document_id=str(getattr(document, "pk", document)),
        day=timezone.localdate() - dt.timedelta(days=back),
        kind=kind,
        count=round(count),
        weight=count,
    )


def rows() -> dict[tuple[str, str], tuple[int, float]]:
    return {
        (row.document_id, row.kind): (row.count, round(row.weight, 3))
        for row in SearchResultDay.objects.all()
    }


def indexed(index: type[sift.Index] = Popular) -> dict[str, float]:
    return {hit.id: hit.doc.popularity for hit in index.search().execute()}


# Counting


def test_a_visitor_counts_once_a_day_per_document(articles):
    searched()
    for _ in range(5):
        click(articles[0].pk)
    click(articles[0].pk, address="203.0.113.8")
    click(articles[1].pk)
    assert rows() == {
        (str(articles[0].pk), ""): (2, 2.0),
        (str(articles[1].pk), ""): (1, 1.0),
    }


def test_a_lower_result_counts_for_more_up_to_a_point(articles):
    searched()
    for article, position in zip(articles, (1, 4, 9, 1000), strict=True):
        click(article.pk, position)
    assert [weight for _, weight in rows().values()] == [1.0, 2.0, 3.0, 3.0]


@pytest.mark.parametrize(
    "document_id", ["", "999999", "x", "1' OR 1=1", "007", "9" * 40, "a" * 300]
)
def test_made_up_documents_add_no_rows(articles, document_id):
    searched()
    click(document_id)
    assert rows() == {}
    assert Article.objects.count() == 4, "the transaction still works"


def test_bots_and_made_up_searches_dont_count(articles):
    click(articles[0].pk)
    searched()
    click(articles[0].pk, agent="Googlebot/2.1")
    assert rows() == {}


def test_a_visitor_nobody_can_tell_apart_doesnt_count(articles, monkeypatch):
    def offline():
        raise ConnectionError("cache unavailable")

    searched()
    monkeypatch.setattr(recording, "coordination_cache", offline)
    click(articles[0].pk)
    assert rows() == {}


def test_counting_a_known_document_never_loads_it(articles, monkeypatch):
    searched()
    click(articles[0].pk)
    monkeypatch.setattr(Popular, "load_objects", None)
    click(articles[0].pk, address="203.0.113.8")
    assert rows() == {(str(articles[0].pk), ""): (2, 2.0)}


def test_what_the_site_records_counts_for_more_than_a_beacon(articles):
    article = articles[0]
    from tests.testapp.sift import ArticleIndex

    indexing.update(ArticleIndex)
    client = visitor()
    client.get("/search.json", {"q": "desk lamp"})
    beacon = {"sift_click": "4", "sift_hit": str(article.pk)}
    client.post("/search/?q=desk+lamp", beacon)
    client.post("/search/?q=desk+lamp", {**beacon, "sift_convert": "add_to_cart"})
    request = RequestFactory().get("/", HTTP_USER_AGENT=BROWSER)
    request.session = SessionStore(client.session.session_key)
    assert conversions.record(request, article, "purchase", index=ArticleIndex)
    key = str(article.pk)
    assert rows() == {
        (key, ""): (1, 2.0),
        (key, "add_to_cart"): (1, 0.2),
        (key, "purchase"): (1, 1.0),
    }
    (found,) = popularity.top_documents(ArticleIndex)
    assert (found.clicks, found.conversions) == (1, {"add_to_cart": 1, "purchase": 1})


def test_prune_removes_old_days(articles, settings):
    settings.SEARCH_ANALYTICS = {"retention_days": 30}
    counted(articles[0], 1, back=29)
    counted(articles[1], 1, back=30)
    recording.prune()
    assert list(rows()) == [(str(articles[0].pk), "")]


# The score


def score_of(*points: float) -> list[float]:
    scale = popularity.Scale.of(points)
    return [scale.score(value) for value in points]


def test_a_few_clicks_mean_next_to_nothing():
    assert score_of(3) == [0.0583]
    assert score_of(3, 5000, 4000, 3000)[0] < 0.03


def test_one_weight_suits_a_small_and_a_large_shop():
    small = score_of(*(400 / rank for rank in range(1, 51)))
    large = score_of(*(40_000 / rank for rank in range(1, 5001)))
    for scores in (small, large):
        assert scores[0] == 1
        assert scores == sorted(scores, reverse=True)
        assert 0.3 < scores[9] < 0.8, "the tenth most popular"


def test_one_viral_document_leaves_the_others_popular():
    usual = [1000 / rank for rank in range(1, 21)]
    before = score_of(*usual)
    after = score_of(1_000_000, *usual)[1:]
    assert after[0] > 0.95
    assert max(b - a for a, b in zip(after, before, strict=True)) < 0.05


def test_recent_days_count_for_more_and_conversions_for_most(articles, settings):
    old, new, bought, saved = articles
    counted(old, 40, back=60)
    counted(new, 40)
    counted(bought, 40, kind="purchase")
    counted(saved, 40, kind="save")
    settings.SEARCH_ANALYTICS = {"popularity_weights": {"save": 0.5}}
    points = dict(popularity._with_points(NAME).values_list("document_id", "points"))
    assert points == pytest.approx(
        {
            str(old.pk): 10,
            str(new.pk): 40,
            str(bought.pk): 400,
            str(saved.pk): 20,
        }
    )
    settings.SEARCH_ANALYTICS = {"popularity_half_life": 60}
    points = dict(popularity._with_points(NAME).values_list("document_id", "points"))
    assert points[str(old.pk)] == pytest.approx(20)


def test_a_long_retention_groups_days(articles, settings):
    settings.SEARCH_ANALYTICS = {"retention_days": 1000, "popularity_half_life": 100}
    counted(articles[0], 100, back=0)
    counted(articles[1], 100, back=100)
    points = dict(popularity._with_points(NAME).values_list("document_id", "points"))
    assert list(points.values()) == pytest.approx([100, 50])


def test_top_documents_tell_what_they_got(articles):
    counted(articles[0], 30)
    counted(articles[0], 10, back=1)
    counted(articles[1], 30, kind="purchase")
    counted(articles[2], 1)
    with CaptureQueriesContext(
        connection,
    ) as queries:
        top = popularity.top_documents(Popular, limit=2)
    assert len(queries) == 2
    assert [(d.document_id, d.clicks, d.conversions) for d in top] == [
        (str(articles[1].pk), 0, {"purchase": 30}),
        (str(articles[0].pk), 40, {}),
    ]
    popularity.refresh(Popular)
    assert top[0].score == indexed()[str(articles[1].pk)]


# In the index


def test_refresh_writes_only_what_changed(articles, monkeypatch):
    counted(articles[0], 200)
    counted(articles[1], 50)
    counted(articles[2], 0.5)
    written: list[list[str]] = []
    refresh = indexing.refresh

    def recorded(index, ids, **kwargs):
        written.append(list(ids))
        return refresh(index, ids, **kwargs)

    monkeypatch.setattr(indexing, "refresh", recorded)
    first, second, third, fourth = (str(article.pk) for article in articles)
    assert popularity.refresh(Popular) == 2, "half a click isn't worth a write"
    assert indexed() == {
        first: 1.0,
        second: pytest.approx(0.522, abs=0.001),
        third: 0.0,
        fourth: 0.0,
    }
    assert popularity.refresh(Popular) == 0
    counted(articles[3], 100)
    assert popularity.refresh(Popular) == 1
    assert written == [[first, second], [fourth]]


def test_popularity_fades_once_nobody_clicks(articles):
    counted(articles[0], 100)
    popularity.refresh(Popular)
    key = str(articles[0].pk)
    fresh = indexed()[key]
    SearchResultDay.objects.update(day=timezone.localdate() - dt.timedelta(days=45))
    assert popularity.refresh(Popular) == 1
    assert 0 < indexed()[key] < fresh
    SearchResultDay.objects.all().delete()
    assert popularity.refresh(Popular) == 1
    assert indexed()[key] == 0
    assert not DocumentPopularity.objects.exists()


def test_a_failed_refresh_is_made_up_for(articles, monkeypatch):
    counted(articles[0], 300)
    with monkeypatch.context() as patch:

        def down(*args, **kwargs):
            raise ConnectionError("engine down")

        patch.setattr(indexing, "refresh", down)
        assert popularity.refresh_all([Popular]).errors == {
            NAME: "ConnectionError: engine down"
        }
    assert indexed()[str(articles[0].pk)] == 0
    assert popularity.refresh(Popular) == 1
    assert indexed()[str(articles[0].pk)] == 1
    assert popularity.refresh(Popular) == 0


def test_deleted_articles_leave_the_index(articles):
    counted(articles[0], 300)
    key = str(articles[0].pk)
    articles[0].delete()
    popularity.refresh(Popular)
    assert key not in indexed()


def test_updates_and_rebuilds_keep_the_score_with_one_query_a_batch(articles):
    counted(articles[0], 300)
    popularity.refresh(Popular)
    counts = []
    for number in (4, 40):
        while Article.objects.count() < number:
            Article.objects.create(title="Desk lamp")
        with CaptureQueriesContext(connection) as queries:
            indexing.rebuild(Popular)
        counts.append(len(queries))
        assert indexed()[str(articles[0].pk)] == 1
    assert counts == [2, 2], "the articles, and their popularity"


def test_every_partition_gets_the_score(articles):
    acme = Catalogs.in_partition("acme")
    searched(acme._meta.name)
    click(articles[0].pk, index=acme)
    row = SearchResultDay.objects.get()
    assert row.index_name == Catalogs._meta.name, "one count for every partition"
    SearchResultDay.objects.update(weight=300)
    assert popularity.refresh(Catalogs) == 1
    key = str(articles[0].pk)
    for partition in ("acme", "globex"):
        assert indexed(Catalogs.in_partition(partition))[key] == 1
    assert popularity.scores(acme, [key]) == {key: 1.0}


def test_a_field_can_prepare_its_own_value(articles):
    class Own(sift.ModelIndex):
        popularity = sift.PopularityField()

        def prepare_popularity(self, obj):
            return 0.25

        class Meta:
            model = Article
            name = "popularity.own"

    with CaptureQueriesContext(connection) as queries:
        assert Own.prepare(articles[0]).data == {"popularity": 0.25}
    assert not queries.captured_queries


# Commands and checks


def sift_command(*args: str) -> str:
    out = StringIO()
    call_command("sift", "popularity", *args, stdout=out)
    return out.getvalue()


def test_the_command_refreshes_popularity(articles):
    counted(articles[0], 300)
    output = sift_command()
    assert f"Updated the popularity of 1 {NAME} documents." in output
    assert f"Updated the popularity of 0 {Catalogs._meta.name} documents." in output
    assert f"of 0 {NAME}" in sift_command("--index", NAME)
    with pytest.raises(CommandError, match="No PopularityField on testapp.article"):
        sift_command("--index", "testapp.article")


def test_the_daily_prune_refreshes_popularity_too(articles, monkeypatch, capsys):
    counted(articles[0], 300)
    call_command("prune_search_analytics")
    assert f"Updated the popularity of 1 {NAME}" in capsys.readouterr().out
    assert indexed()[str(articles[0].pk)] == 1

    def down(index):
        raise ConnectionError("engine down")

    monkeypatch.setattr(popularity, "refresh", down)
    with pytest.raises(CommandError, match="every index"):
        call_command("prune_search_analytics")


def test_the_prune_task_refreshes_popularity_and_fails_out_loud(articles, monkeypatch):
    pytest.importorskip("django.tasks")
    from django_sift.contrib.analytics.tasks import prune_search_analytics

    counted(articles[0], 300)
    prune_search_analytics.call()
    assert indexed()[str(articles[0].pk)] == 1

    def down(index):
        raise ConnectionError("engine down")

    monkeypatch.setattr(popularity, "refresh", down)
    with pytest.raises(RuntimeError, match="engine down"):
        prune_search_analytics.call()


def test_a_field_without_analytics_is_a_clear_error(articles, monkeypatch):
    from django_sift.checks import check_searches

    assert not [m for m in check_searches() if m.id == "django_sift.E105"]
    monkeypatch.setattr(measured, "source", None)
    found = [m for m in check_searches() if m.id == "django_sift.E105"]
    assert [m.msg.partition(" ")[0] for m in found] == [
        f"{NAME}.popularity",
        "popularity.catalogs.popularity",
        "popularity.rated.popularity",
    ]
    assert "INSTALLED_APPS" in str(found[0].hint)
    with pytest.raises(ConfigurationError, match="django_sift.contrib.analytics"):
        Popular.prepare(articles[0])


def test_the_command_says_what_is_missing_without_analytics(monkeypatch):
    from django.apps import apps

    monkeypatch.setattr(apps, "is_installed", lambda name: False)
    with pytest.raises(CommandError, match="INSTALLED_APPS"):
        sift_command()


def test_a_task_the_engine_fails_later_isnt_done(articles, monkeypatch):
    """Meilisearch takes a write first and says afterwards that it failed."""
    from dataclasses import replace

    counted(articles[0], 300)
    backend = backends["default"]
    upsert = backend.upsert

    def fails(timeout):
        raise ConnectionError("task failed")

    with monkeypatch.context() as patch:
        patch.setattr(
            backend, "upsert", lambda *args: replace(upsert(*args), waiter=fails)
        )
        assert "task failed" in popularity.refresh_all([Popular]).errors[NAME]
    assert DocumentPopularity.objects.get().pending
    assert popularity.refresh(Popular) == 1
    assert not DocumentPopularity.objects.get().pending


def test_searches_dont_lift_before_the_rebuild_that_stores_the_field(articles):
    from django_sift.configuration import drift
    from django_sift.models import AppliedSchema

    def lifts(search: sift.Search[Any]) -> int:
        return len(search.rewritten().boosts)

    search = Popular.search("lamp")
    assert lifts(search) == 1, "nothing recorded: as far as we know it's there"
    drift.record_applied(Popular, "default")
    assert lifts(search) == 1
    row = AppliedSchema.objects.get(index_name=NAME)
    row.signature = {k: v for k, v in row.signature.items() if k != "popularity"}
    row.save()
    assert lifts(search) == 0 and lifts(search.without_rewrites()) == 0
    assert search.execute().total == 4
    rewrites.loader._uncommitted.transaction = None  # as after the commit
    rewrites.loader.forget()
    search.rewritten()
    with CaptureQueriesContext(connection) as queries:
        search.rewritten()
    assert not queries.captured_queries, "no query per search"
    drift.record_applied(Popular, "default")
    assert lifts(search) == 1
    split = Catalogs.in_partition("acme").search("lamp")
    AppliedSchema.objects.create(
        index_name=Catalogs._meta.name, backend="default", signature={}
    )
    assert lifts(split) == 0, "a partition's index is its whole index's"


def test_everything_works_without_time_zones(articles, settings, admin_client):
    settings.USE_TZ = False
    client = visitor()
    client.get("/search.json", {"q": "desk lamp"})
    assert SearchQueryDay.objects.count() == 1
    searched()
    click(articles[0].pk)
    assert len(rows()) == 1
    SearchResultDay.objects.update(weight=300)
    call_command("prune_search_analytics")
    assert indexed()[str(articles[0].pk)] == 1
    assert "Desk lamp 0" in admin_client.get(INSIGHTS).content.decode()


# Settings


@pytest.mark.parametrize(
    "wrong",
    [
        {"popularity_half_life": 0},
        {"popularity_half_life": None},
        {"popularity_half_life": "a month"},
        {"popularity_half_life": float("nan")},
        {"popularity_half_life": True},
        {"retention_days": 0},
        {"retention_days": "x"},
        {"retention_days": 10**9},
        {"suggest_min_visitors": -1},
        {"attribution_hours": 0},
        {"attribution_hours": [24]},
        {"popularity_weights": ["purchase"]},
        {"popularity_weights": {"purchase": "much"}},
        {"popularity_weights": {"purchase": -1}},
        {"popularity_weights": {"Big Purchase!": 1}},
        "nonsense",
    ],
    ids=str,
)
def test_wrong_settings_are_said_by_the_check_and_break_nothing(
    articles, settings, admin_client, wrong
):
    from django.core import checks

    settings.SEARCH_ANALYTICS = wrong
    found = [
        m for m in checks.run_checks(tags=["search"]) if m.id == "django_sift.E040"
    ]
    assert len(found) == 1
    named = next(iter(wrong)) if isinstance(wrong, dict) else "SEARCH_ANALYTICS"
    assert named in found[0].msg
    counted(articles[0], 300)
    client = visitor()
    client.get("/search.json", {"q": "desk lamp"})
    beacon = {"sift_click": "1", "sift_hit": str(articles[0].pk)}
    assert client.post("/search/?q=desk+lamp", beacon).status_code == 204
    call_command("prune_search_analytics")
    assert indexed()[str(articles[0].pk)] == 1, "the default is used instead"
    assert admin_client.get(INSIGHTS).status_code == 200


def test_right_settings_pass_the_check(settings):
    from django.core import checks

    for right in (
        None,
        {},
        {
            "retention_days": "30",
            "suggest_min_visitors": 0,
            "attribution_hours": 0.5,
            "popularity_half_life": 7.5,
            "popularity_weights": {"purchase": 10, "save": 0},
        },
    ):
        settings.SEARCH_ANALYTICS = right
        assert not [
            m for m in checks.run_checks(tags=["search"]) if m.id == "django_sift.E040"
        ]


# In the console


INSIGHTS = f"/admin/django_sift/searchindex/{NAME}/insights/"
PREVIEW = f"/admin/django_sift/searchindex/{NAME}/search/"


def popular_section(page: str) -> str:
    return page[page.index("sift-popular-title") :]


def test_insights_list_the_most_popular_items(articles, admin_client):
    searched()
    counted(articles[1], 200)
    counted(articles[1], 30, kind="purchase")
    counted(articles[0], 20)
    counted("999", 10)
    response = admin_client.get(INSIGHTS)
    first, second, unknown = response.context["popular"]
    assert (first.title, first.clicks, first.conversions, first.score) == (
        "Desk lamp 1",
        200,
        {"purchase": 30},
        100,
    )
    assert second.title == "Desk lamp 0" and 0 < second.score < 100
    section = popular_section(response.content.decode())
    assert "Desk lamp 1" in section and "30 purchase" in section
    assert f"{PREVIEW}?q=Desk+lamp+1" in section
    assert unknown.title == "" and "Item 999" in section
    assert "come a little higher" in section
    assert "For developers: add" not in section


def test_insights_name_popular_items_without_a_query_each(articles, admin_client):
    searched()
    counts = []
    for article in articles:
        counted(article, 5)
        with CaptureQueriesContext(connection) as queries:
            assert admin_client.get(INSIGHTS).status_code == 200
        counts.append(len(queries))
    assert len(set(counts[1:])) == 1, counts


def test_insights_tell_developers_how_to_rank_by_popularity(admin_client):
    index = "/admin/django_sift/searchindex/testapp.article/insights/"
    article = Article.objects.create(title="Search tips", category="dev")
    from tests.testapp.sift import ArticleIndex

    indexing.update(ArticleIndex)
    counted(article, 5, index_name="testapp.article")
    section = popular_section(admin_client.get(index).content.decode())
    assert "Search tips" in section
    assert "popularity = sift.PopularityField()" in section
    assert "come a little higher" not in section


def test_insights_say_when_nothing_was_clicked(articles, admin_client):
    searched()
    section = popular_section(admin_client.get(INSIGHTS).content.decode())
    assert "No clicks on results recorded yet." in section
    assert "data-sift-hit" in section


def test_the_preview_says_how_popular_a_result_is(articles, admin_client):
    counted(articles[2], 300)
    counted(articles[1], 60)
    counted(articles[0], 12)
    popularity.refresh(Popular)

    def why(**params) -> dict[str, list[str]]:
        cards = admin_client.get(PREVIEW, params).context["cards"]
        return {card.title: card.why for card in cards}

    found = why(q="lamp")
    assert list(found) == [f"Desk lamp {n}" for n in (2, 1, 0, 3)]
    assert found["Desk lamp 2"][0] == (
        "One of the most popular items: visitors often click or buy it. "
        "That moves it up a little."
    )
    assert found["Desk lamp 1"][0].startswith("Popular:")
    assert found["Desk lamp 0"][0].startswith("A little popular:")
    assert found["Desk lamp 3"][0].startswith("Few visitors")
    for others in (why(), why(q="lamp", sort="-views")):
        assert not any(
            "moves it up" in line for lines in others.values() for line in lines
        )
    card = admin_client.get(PREVIEW, {"q": "lamp"}).context["cards"][0]
    assert "Popularity" not in dict(card.facts), "said in words instead"


def test_ranking_rules_and_popularity_count_together(articles, admin_client):
    """A rule for one item, popularity for another: the preview explains
    both, and each keeps its share of the score."""
    from django_sift.models import RankingRule

    articles[3].views = 500
    articles[3].save()
    counted(articles[1], 300, index_name=Rated._meta.name)
    popularity.refresh(Rated)
    indexing.update(Rated)
    try:
        before = Rated.search("lamp").execute()
        assert before.hits[0].id == str(articles[1].pk)
        rule = RankingRule.objects.create(
            index_name=Rated._meta.name,
            conditions=[{"field": "views", "op": "at_least", "values": ["100"]}],
            factor=2.0,
        )
        page = admin_client.get(
            f"/admin/django_sift/searchindex/{Rated._meta.name}/search/", {"q": "lamp"}
        )
        moved, popular, *_ = page.context["cards"]
        assert (moved.id, popular.id) == (str(articles[3].pk), str(articles[1].pk))
        assert moved.why[0].startswith("Moved up: Views is at least 100")
        assert moved.why[1].startswith("Few visitors")
        assert popular.why[0].startswith("One of the most popular items")
        scores = [hit.score or 0 for hit in Rated.search("lamp").execute()]
        assert scores[0] / scores[2] == pytest.approx(2)
        assert scores[1] / scores[2] == pytest.approx(1.3466, abs=1e-3)
        assert "Your rules changed this search" in page.content.decode()
        tried = admin_client.post(
            f"/admin/django_sift/searchindex/{Rated._meta.name}/ranking-rules/preview/",
            {
                "pk": rule.pk,
                "try": "lamp",
                "effect": "higher",
                "exact": "",
                "query": "",
                "match_type": "contains",
                "enabled": "yes",
                "conditions-TOTAL_FORMS": "1",
                "conditions-INITIAL_FORMS": "0",
                "conditions-0-field": "views",
                "conditions-0-op": "at_least",
                "conditions-0-values": "100",
            },
        )
        compared = tried.context["preview"]
        assert [compared[side]["hits"][0]["id"] for side in ("before", "after")] == [
            popular.id,
            moved.id,
        ], "popularity counts without the rule and with it"
    finally:
        indexing.clear(Rated)


# Vectors


def test_a_refresh_never_embeds_texts_again(articles):
    embedded.clear()
    registry.register(Embedded)
    try:
        indexing.rebuild(Embedded)
        assert len(embedded) == 4
        embedded.clear()
        counted(articles[0], 300, index_name=Embedded._meta.name)
        call_command("prune_search_analytics")
        assert indexed(Embedded)[str(articles[0].pk)] == 1
        SearchResultDay.objects.all().delete()
        call_command("prune_search_analytics")
        assert indexed(Embedded)[str(articles[0].pk)] == 0
        assert embedded == []
        near = Embedded.search(Embedded.meaning.nearest((11.0, 1.0), k=4))
        assert near.execute().total == 4
    finally:
        registry.unregister(Embedded)


# Ranking, on SQLite's own relevance


@pytest.fixture
def on_sqlite(settings):
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "default": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
    }
    backends.close_all()


def titles(search: sift.Search[Any]) -> list[str]:
    return [hit.doc.title for hit in search.execute()]


@pytest.fixture
def lamps(on_sqlite):
    """Two alike, one that only mentions the words, and others."""
    texts = {
        "Copper desk lamp": "A lamp for reading.",
        "Copper wall lamp": "A lamp for reading.",
        "Oak shelf": "Goes well with a copper desk lamp, in any room you like.",
        **{f"Chair {n}": "Something to sit on, in oak." for n in range(20)},
    }
    found = {
        title: Article.objects.create(title=title, body=body, views=n)
        for n, (title, body) in enumerate(texts.items())
    }
    indexing.rebuild(Popular)
    return found


def test_popularity_decides_between_similar_matches_only(lamps):
    search = Popular.search("copper lamp")
    before = titles(search)
    assert set(before[:2]) == {"Copper desk lamp", "Copper wall lamp"}
    assert before[2] == "Oak shelf"
    counted(lamps[before[1]], 300)
    popularity.refresh(Popular)
    assert titles(search) == [before[1], before[0], "Oak shelf"]
    SearchResultDay.objects.all().delete()
    counted(lamps["Oak shelf"], 5000)
    popularity.refresh(Popular)
    assert titles(search) == before, "a mention isn't a match for its popularity"


def test_sorted_and_textless_searches_keep_their_order(lamps):
    counted(lamps["Copper wall lamp"], 300)
    popularity.refresh(Popular)
    by_views = Popular.search("copper").order_by(Popular.views.asc())
    assert titles(by_views) == ["Copper desk lamp", "Copper wall lamp", "Oak shelf"]
    assert by_views.rewritten().boosts == ()
    assert Popular.search().rewritten().boosts == ()
    assert titles(Popular.search().order_by(Popular.popularity.desc()))[0] == (
        "Copper wall lamp"
    )


def test_cursors_page_through_a_lifted_ranking(lamps):
    counted(lamps["Copper wall lamp"], 300)
    popularity.refresh(Popular)
    search = Popular.search("copper lamp").page(1, size=1)
    found, cursor = [], None
    while True:
        results = search.after(cursor).execute()
        found += [hit.doc.title for hit in results]
        cursor = results.next_cursor
        if cursor is None:
            break
    assert found == titles(Popular.search("copper lamp"))


def test_kinds_read_as_words():
    from django_sift.templatetags.sift_console import kind_label

    assert kind_label("add_to_cart") == "add to cart"
    assert kind_label("sign-up") == "sign up"
