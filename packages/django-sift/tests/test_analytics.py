import datetime as dt

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

import pytest

from django_sift import analytics
from django_sift.models import SearchQuery, SearchQueryDay
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    for n in range(3):
        Article.objects.create(title=f"Search tips {n}", category="dev")
    indexing.update(ArticleIndex)


@pytest.fixture
def enabled(settings):
    settings.SEARCH_ANALYTICS = {"enabled": True, "retention_days": 30}


def test_off_until_enabled():
    Client().get("/search.json", {"q": "search"})
    assert not SearchQuery.objects.exists()


@pytest.mark.parametrize(
    "url",
    ["/search/", "/search.json", "/async/search.json", "/api/search/"],
)
def test_searches_are_counted(enabled, url):
    client = Client()
    client.get(url, {"q": "Search!"})
    client.get(url, {"q": "search"})
    client.get(url, {"q": "nothing here"})
    rows = {row.query: row for row in SearchQuery.objects.all()}
    assert rows["search"].searches == 2 and rows["search"].zero_results == 0
    assert rows["nothing here"].zero_results == 1
    days = {row.query: row for row in SearchQueryDay.objects.all()}
    assert days["search"].searches == 2 and days["search"].day == timezone.localdate()
    assert days["nothing here"].zero_results == 1


def test_paging_and_autocomplete_arent_counted(enabled, settings):
    client = Client()
    client.get("/search.json", {"q": "search", "page": "2"})
    client.get("/autocomplete/", {"q": "sea"})
    assert not SearchQuery.objects.exists()


def test_prune_keeps_recent_queries(enabled):
    Client().get("/search.json", {"q": "search"})
    old = SearchQuery.objects.create(index_name="testapp.article", query="old")
    SearchQuery.objects.filter(pk=old.pk).update(
        last_seen=timezone.now() - dt.timedelta(days=31)
    )
    SearchQueryDay.objects.create(
        index_name="testapp.article",
        query="old",
        day=timezone.localdate() - dt.timedelta(days=31),
    )
    assert analytics.prune() == 1
    assert list(SearchQuery.objects.values_list("query", flat=True)) == ["search"]
    assert list(SearchQueryDay.objects.values_list("query", flat=True)) == ["search"]


def test_admin_links_to_synonyms_and_curations(enabled):
    Client().get("/search.json", {"q": "nothing here"})
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    page = client.get("/admin/django_sift/searchquery/?results=none").content.decode()
    assert "nothing here" in page
    assert "/admin/django_sift/curation/add/?query=nothing+here" in page


def day(query: str, back: int, searches: int, zero: int = 0) -> None:
    SearchQueryDay.objects.create(
        index_name="testapp.article",
        query=query,
        day=timezone.localdate() - dt.timedelta(days=back),
        searches=searches,
        zero_results=zero,
    )


INSIGHTS = "/admin/django_sift/searchindex/testapp.article/insights/"


def test_insights_compare_periods_and_check_what_found_nothing(enabled, admin_client):
    day("search", 1, 10)
    day("search", 40, 5)  # the period before: up 100%
    day("tips", 2, 3, zero=3)  # found nothing then, finds the articles now
    day("zzz", 3, 2, zero=2)
    day("ancient", 80, 9)  # outside both periods
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Searches that found nothing" in page
    assert "Finds 3 now" in page and "Still nothing" in page
    assert "↑ 100%" in page
    assert "ancient" not in page
    assert "15" in page and "33%" in page, "15 searches, 5 of them found nothing"
    assert "relevance/?rule=zzz" in page
    assert "merchandising/new/?q=zzz" in page
    longer = admin_client.get(INSIGHTS, {"days": 90}).content.decode()
    assert "ancient" in longer


def test_insights_read_an_odd_period_as_the_usual_one(admin_client):
    for days in ("x", "", "12"):
        response = admin_client.get(INSIGHTS, {"days": days})
        assert response.status_code == 200
        assert response.context["days"] == 30


def test_insights_say_when_nothing_is_recorded(admin_client, settings):
    settings.SEARCH_ANALYTICS = {}
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Searches aren't being recorded" in page
    assert "No searches recorded yet." in page


def test_insights_need_permission_to_see_queries(client):
    from django.contrib.auth.models import Permission

    viewer = User.objects.create_user("viewer", is_staff=True, password="x")
    viewer.user_permissions.add(Permission.objects.get(codename="view_indexjob"))
    client.force_login(viewer)
    page = client.get(INSIGHTS).content.decode()
    assert "Can view search query" in page and "zzz" not in page


@pytest.mark.parametrize(
    "url", ["/search/", "/search.json", "/async/search/", "/async/search.json"]
)
def test_clicks_on_results_are_counted(enabled, url):
    client = Client(enforce_csrf_checks=True)
    client.get("/search.json", {"q": "Search tips"})
    answer = client.post(f"{url}?q=search+tips", {"sift_click": "3"})
    assert answer.status_code == 204, "a beacon carries no CSRF token"
    client.post(f"{url}?q=search+tips", {"sift_click": "1"})
    row = SearchQuery.objects.get(query="search tips")
    assert (row.clicks, row.click_positions) == (2, 4)
    day = SearchQueryDay.objects.get(query="search tips")
    assert (day.clicks, day.click_positions) == (2, 4)


def test_clicks_only_count_for_searched_queries(enabled):
    client = Client()
    client.post("/search/?q=never+searched", {"sift_click": "1"})
    assert not SearchQuery.objects.exists(), "made-up requests add no rows"
    assert client.post("/search/?q=x", {"sift_click": "first"}).status_code == 400
    assert client.post("/search/?q=x", {}).status_code == 405


def test_insights_chart_searches_per_day_and_clicks(enabled, admin_client):
    day("search", 1, 10, zero=2)
    SearchQueryDay.objects.filter(query="search").update(clicks=5, click_positions=10)
    day("tips", 2, 4)
    page = admin_client.get(INSIGHTS, {"days": 7}).content.decode()
    assert page.count('class="sift-chart-column"') == 7, "every day, empty ones too"
    assert page.count('class="sift-series-2"') == 1, "one day found nothing"
    assert ": 10 searches, 2 found nothing" in page
    assert "Show as a table" in page
    assert "50%" in page and "#2.0" in page, "click-through and position"


def test_chart_columns_stack_to_the_days_searches():
    from django_sift.console import charts

    today = timezone.localdate()
    chart = charts.searches_per_day(
        [charts.Day(today, 10, 4), charts.Day(today, 0, 0)],
        {"searches": "searches", "nothing": "found nothing"},
    )
    assert charts.nice_max(7) == 10 and charts.nice_max(130) == 200
    full, empty = chart.columns
    assert [segment.series for segment in full.segments] == [1, 2]
    assert empty.segments == ()
    assert [tick.label for tick in chart.ticks] == ["0", "5", "10"]


def query(text: str, searches: int, zero: int = 0) -> None:
    SearchQuery.objects.create(
        index_name="testapp.article", query=text, searches=searches, zero_results=zero
    )


def test_the_autocomplete_suggests_searches_people_made(enabled):
    from django_sift.models import SuggestedSearch

    query("search tips", 9)
    query("search engines", 6)
    query("search for my email address", 1)  # made once: never suggested
    query("searching nothing", 8, zero=8)  # found nothing: not suggested
    query("deep search", 5)  # a word starts with it
    data = Client().get("/autocomplete/", {"q": "sea"}).json()
    assert [s["query"] for s in data["searches"]] == [
        "search tips",
        "search engines",
        "deep search",
    ]
    assert data["searches"][0]["highlighted"] == "<mark>sea</mark>rch tips"
    assert data["searches"][2]["highlighted"] == "deep <mark>sea</mark>rch"
    SuggestedSearch.objects.create(
        index_name="testapp.article", query="search engines", hidden=True
    )
    SuggestedSearch.objects.create(index_name="testapp.article", query="seasonal")
    cached = Client().get("/async/autocomplete/", {"q": "sea"}).json()
    assert cached["searches"] == data["searches"], "kept briefly, for every keystroke"
    cache.clear()
    data = Client().get("/async/autocomplete/", {"q": "sea"}).json()
    assert [s["query"] for s in data["searches"]] == [
        "seasonal",
        "search tips",
        "deep search",
    ], "the admin's own first; hidden ones never"


def test_searches_made_while_typing_count_once_they_settle(enabled):
    client = Client()
    client.get("/search/", {"q": "searc", "sift_typing": "1"})
    assert not SearchQuery.objects.exists(), "a keystroke's search"
    client.post("/search/?q=search+tips", {"sift_settled": "1"})
    assert SearchQuery.objects.get().query == "search tips"


def test_what_people_search_next_is_counted(enabled):
    from django_sift.models import SearchReformulation

    client = Client()
    client.get("/search/", {"q": "lamp", "sift_previous": "lantern"})
    client.get("/search.json", {"q": "lamp", "sift_previous": "lantern"})
    client.get("/search/", {"q": "lantern oil", "sift_previous": "lantern"})
    pair = SearchReformulation.objects.get()
    assert (pair.from_query, pair.to_query, pair.count) == ("lantern", "lamp", 2)


def test_counting_a_reformulation_again_keeps_it_from_being_pruned(enabled):
    from django_sift.models import SearchReformulation

    analytics.record_reformulation("testapp.article", "lantern", "lamp")
    long_ago = timezone.now() - dt.timedelta(days=200)
    SearchReformulation.objects.update(last_seen=long_ago)
    analytics.record_reformulation("testapp.article", "lantern", "lamp")
    analytics.prune()
    assert SearchReformulation.objects.get().count == 2


def test_insights_offer_fixes_for_searches_that_found_nothing(enabled, admin_client):
    from django_sift.models import SearchReformulation

    day("serch", 1, 4, zero=4)
    day("tipz", 1, 3, zero=3)
    SearchReformulation.objects.create(
        index_name="testapp.article", from_query="tipz", to_query="search tips", count=3
    )
    query("tipz", 3, zero=3)
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Did you mean “search”? Finds 3." in page
    assert "relevance/?rule=serch+%3D%3E+search" in page, "a one-way synonym"
    assert "People then searched “search tips”." in page
    assert "What people search next" in page and "Make a synonym" in page


def test_admins_hide_and_add_suggestions(enabled, admin_client):
    from django_sift.models import SuggestedSearch

    query("search tips", 9)
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Suggested as people type" in page and "search tips" in page
    admin_client.post(INSIGHTS, {"query": "Search tips", "action": "hide"})
    assert SuggestedSearch.objects.get().hidden, "normalised, then hidden"
    admin_client.post(INSIGHTS, {"query": "summer sale", "action": "add"})
    assert SuggestedSearch.objects.filter(query="summer sale", hidden=False).exists()
    admin_client.post(INSIGHTS, {"query": "search tips", "action": "reset"})
    assert not SuggestedSearch.objects.filter(query="search tips").exists()
