import datetime as dt

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client
from django.utils import timezone

import pytest

from django_sift.contrib.analytics import recording
from django_sift.contrib.analytics.models import SearchQueryDay, SearchReformulation
from django_sift.models import SuggestedSearch
from django_sift.signals import (
    conversion_recorded,
    result_clicked,
    search_performed,
)
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

BROWSER = "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    for n in range(3):
        Article.objects.create(title=f"Search tips {n}", category="dev")
    indexing.update(ArticleIndex)
    cache.clear()


def visitor(address: str = "203.0.113.7", agent: str = BROWSER) -> Client:
    return Client(HTTP_USER_AGENT=agent, REMOTE_ADDR=address)


@pytest.mark.parametrize(
    "url",
    ["/search/", "/search.json", "/async/search.json", "/api/search/"],
)
def test_searches_are_counted_per_day(url):
    client = visitor()
    client.get(url, {"q": "Search!"})
    client.get(url, {"q": "search"})
    client.get(url, {"q": "nothing here"})
    rows = {row.query: row for row in SearchQueryDay.objects.all()}
    assert rows["search"].searches == 2 and rows["search"].zero_results == 0
    assert rows["search"].day == timezone.localdate()
    assert rows["nothing here"].zero_results == 1


@pytest.mark.parametrize("url", ["/search.json", "/async/search.json", "/api/search/"])
def test_fallback_hits_do_not_promote_a_typo_to_a_popular_search(monkeypatch, url):
    from django_sift.searching import FallbackMixin

    monkeypatch.setattr(FallbackMixin, "fallback_spelling", True)
    client = visitor()
    assert client.get(url, {"q": "serch"}).json()["corrected_query"] == "search"
    client.get("/search/", {"q": "serch", "sift_typing": "1"})
    client.post("/search/?q=serch", {"sift_settled": "1"})
    row = SearchQueryDay.objects.get()
    assert (row.query, row.searches, row.zero_results) == ("serch", 2, 2)


def test_each_visitor_counts_once_a_day_per_search():
    visitor("203.0.113.7").get("/search.json", {"q": "search"})
    visitor("203.0.113.7").get("/search.json", {"q": "search"})
    visitor("203.0.113.8").get("/search.json", {"q": "search"})
    visitor("2001:db8::1").get("/search.json", {"q": "search"})
    visitor("2001:db8::2").get("/search.json", {"q": "search"})
    row = SearchQueryDay.objects.get()
    assert (row.searches, row.visitors) == (5, 3), "an IPv6 /64 is one visitor"


def test_analytics_cache_failure_keeps_searches_without_inventing_visitors(monkeypatch):
    def offline():
        raise ConnectionError("cache unavailable")

    monkeypatch.setattr(recording, "coordination_cache", offline)
    monkeypatch.setattr("django_sift.searching.coordination_cache", offline)
    client = visitor()
    assert client.get("/search.json", {"q": "tips"}).json()["total"] == 3
    assert client.get("/search/", {"q": "tips", "sift_typing": "1"}).status_code == 200
    assert client.post("/search/?q=tips", {"sift_settled": "1"}).status_code == 204
    row = SearchQueryDay.objects.get()
    assert (row.searches, row.visitors, row.zero_results) == (2, 0, 0)


def test_bots_arent_counted():
    visitor(agent="Googlebot/2.1 (+http://www.google.com/bot.html)").get(
        "/search.json", {"q": "search"}
    )
    visitor(agent="python-requests/2.32").get("/search.json", {"q": "search"})
    visitor(agent="").get("/search.json", {"q": "search"})
    assert not SearchQueryDay.objects.exists()


def test_paging_and_autocomplete_arent_counted():
    client = visitor()
    client.get("/search.json", {"q": "search", "page": "2"})
    client.get("/autocomplete/", {"q": "sea"})
    assert not SearchQueryDay.objects.exists()


@pytest.mark.parametrize(
    ("url", "view"),
    [
        ("/search/", "tests.testapp.views.ArticleSearchView"),
        ("/async/search/", "tests.testapp.views.AsyncArticleSearchView"),
        ("/search.json", "tests.testapp.views.ArticleSearchJsonView"),
        ("/async/search.json", "tests.testapp.views.AsyncArticleSearchJsonView"),
        ("/api/search/", "tests.testapp.api.ArticleSearchAPI"),
    ],
)
def test_a_view_that_sends_no_search_signals_reports_nothing(url, view, monkeypatch):
    monkeypatch.setattr(f"{view}.send_search_signals", False)
    sent = []

    def receiver(signal, **kwargs):
        sent.append(signal)

    for signal in (search_performed, result_clicked, conversion_recorded):
        signal.connect(receiver)
    try:
        client = visitor()
        client.get(url, {"q": "search tips"})
        client.get(url, {"q": "search tips", "sift_typing": "1"})
        if not url.startswith("/api/"):
            beacons = [
                {"sift_settled": "1"},
                {"sift_click": "1", "sift_hit": "1"},
                {"sift_click": "1", "sift_hit": "1", "sift_convert": "add_to_cart"},
            ]
            for beacon in beacons:
                answer = client.post(f"{url}?q=search+tips", beacon)
                assert answer.status_code == 204
    finally:
        for signal in (search_performed, result_clicked, conversion_recorded):
            signal.disconnect(receiver)
    assert sent == []
    assert not SearchQueryDay.objects.exists()


def test_receivers_get_what_was_searched():
    sent = []

    def receiver(sender, request, query, total, previous, **kwargs):
        sent.append((sender, query, total, previous))

    search_performed.connect(receiver)
    try:
        visitor().get("/search/", {"q": "Search tips", "sift_previous": "tipz"})
    finally:
        search_performed.disconnect(receiver)
    assert sent == [(ArticleIndex, "Search tips", 3, "tipz")]


def test_prune_removes_days_past_the_retention(settings):
    settings.SEARCH_ANALYTICS = {"retention_days": 30}
    today = timezone.localdate()
    day("kept", 29, 1)
    day("old", 30, 1)
    SearchReformulation.objects.create(
        index_name="testapp.article",
        from_query="a",
        to_query="b",
        day=today - dt.timedelta(days=31),
        count=4,
    )
    assert recording.prune() == 1
    assert list(SearchQueryDay.objects.values_list("query", flat=True)) == ["kept"]
    assert not SearchReformulation.objects.exists()


def test_the_prune_command_reports_what_it_removed(capsys):
    day("old", 400, 1)
    call_command("prune_search_analytics")
    assert "Removed 1 rows" in capsys.readouterr().out


def test_the_admin_lists_recorded_searches_with_links_to_improve_them():
    visitor().get("/search.json", {"q": "nothing here"})
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    page = client.get(
        "/admin/django_sift_analytics/searchqueryday/?results=none"
    ).content.decode()
    assert "nothing here" in page
    assert "merchandising/new/?q=nothing+here" in page
    assert "relevance/?rule=nothing+here" in page


def day(query: str, back: int, searches: int, zero: int = 0, visitors: int = 1) -> None:
    SearchQueryDay.objects.create(
        index_name="testapp.article",
        query=query,
        day=timezone.localdate() - dt.timedelta(days=back),
        searches=searches,
        zero_results=zero,
        visitors=visitors,
    )


INSIGHTS = "/admin/django_sift/searchindex/testapp.article/insights/"


def test_insights_compare_periods_and_check_what_found_nothing(admin_client):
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


def test_insights_export_successful_popular_searches_as_cases(
    admin_client, tmp_path, settings
):
    from python_sift.relevance import load_relevance_cases

    settings.SEARCH_ANALYTICS = {"suggest_min_visitors": 10}
    day("café", 1, 8, visitors=6)
    day("café", 6, 8, visitors=4)
    day("private", 2, 20, visitors=1)
    day("miss", 1, 30, visitors=15)
    day("miss", 3, 1, zero=1)
    day("old", 7, 40, visitors=40)
    day("hidden", 2, 60, visitors=60)
    SuggestedSearch.objects.create(
        index_name="testapp.article", query="hidden", hidden=True
    )
    page = admin_client.get(INSIGHTS, {"days": 7})
    assert "Download 1 relevance case" in page.content.decode()
    result = admin_client.get(INSIGHTS, {"days": 7, "download": "cases"})
    assert "no-store" in result["Cache-Control"]
    assert "attachment" in result["Content-Disposition"]
    path = tmp_path / "cases.json"
    path.write_bytes(result.content)
    (case,) = load_relevance_cases(path)
    assert case.query == "café" and case.has_results and case.top == 1


def test_insights_compare_miss_rates_across_all_days(admin_client):
    day("desk", 7, 20, zero=2)
    day("desk", 6, 10, zero=4)
    day("desk", 0, 10)
    day("lamp", 13, 30)
    day("lamp", 2, 100, zero=12)
    day("new", 1, 200, zero=200)
    day("rare", 10, 19)
    day("rare", 2, 100, zero=100)
    day("popular", 8, 20, zero=4)
    day("popular", 1, 100, zero=20)
    response = admin_client.get(INSIGHTS, {"days": 7})
    assert [row.query for row in response.context["regressions"]] == ["lamp", "desk"]
    desk = next(row for row in response.context["empty"] if row.query == "desk")
    assert desk.searches == 20 and desk.zero_share == 20
    assert desk.last_day == timezone.localdate() - dt.timedelta(days=6)
    assert "2 of 20" in response.content.decode()
    assert not admin_client.get(INSIGHTS).context["regressions"]


def test_insights_read_an_odd_period_as_the_usual_one(admin_client):
    for days in ("x", "", "12"):
        response = admin_client.get(INSIGHTS, {"days": days})
        assert response.status_code == 200
        assert response.context["days"] == 30


def test_insights_say_when_nothing_is_recorded(admin_client):
    page = admin_client.get(INSIGHTS).content.decode()
    assert "No searches recorded yet." in page


def test_insights_need_permission_to_see_queries(client):
    from django.contrib.auth.models import Permission

    viewer = User.objects.create_user("viewer", is_staff=True, password="x")
    viewer.user_permissions.add(Permission.objects.get(codename="view_indexjob"))
    client.force_login(viewer)
    page = client.get(INSIGHTS).content.decode()
    assert "Can view recorded search" in page and "zzz" not in page
    day("private", 1, 50, visitors=50)
    denied = client.get(INSIGHTS, {"download": "cases"})
    assert "Content-Disposition" not in denied
    assert "private" not in denied.content.decode()


def test_insights_and_its_section_need_analytics_installed(admin_client, settings):
    page = admin_client.get(
        "/admin/django_sift/searchindex/testapp.article/"
    ).content.decode()
    assert "/insights/" in page
    from django.apps import apps

    from django_sift.console.base import index_sections
    from django_sift.console.capabilities import configured

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(apps, "is_installed", lambda name: False)
        assert "insights" not in [key for key, _, _ in index_sections(configured())]


@pytest.mark.parametrize(
    "url", ["/search/", "/search.json", "/async/search/", "/async/search.json"]
)
def test_clicks_on_results_are_counted(url):
    client = Client(enforce_csrf_checks=True, HTTP_USER_AGENT=BROWSER)
    client.get("/search.json", {"q": "Search tips"})
    answer = client.post(f"{url}?q=search+tips", {"sift_click": "3"})
    assert answer.status_code == 204, "a beacon carries no CSRF token"
    client.post(f"{url}?q=search+tips", {"sift_click": "1"})
    row = SearchQueryDay.objects.get(query="search tips")
    assert (row.clicks, row.click_positions) == (2, 4)


def test_clicks_only_count_for_searched_queries():
    client = visitor()
    client.post("/search/?q=never+searched", {"sift_click": "1"})
    assert not SearchQueryDay.objects.exists(), "made-up requests add no rows"
    assert client.post("/search/?q=x", {"sift_click": "first"}).status_code == 400
    assert client.post("/search/?q=x", {}).status_code == 405


def test_click_receivers_get_the_result_and_its_position():
    sent = []

    def receiver(sender, query, document_id, position, **kwargs):
        sent.append((query, document_id, position))

    result_clicked.connect(receiver)
    try:
        visitor().post("/search/?q=tips", {"sift_click": "2", "sift_hit": "7"})
        visitor().post("/search/?q=tips", {"sift_click": "0", "sift_hit": "7"})
    finally:
        result_clicked.disconnect(receiver)
    assert sent == [("tips", "7", 2)], "positions start at 1"


def test_insights_chart_searches_per_day_and_clicks(admin_client):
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


def test_the_autocomplete_suggests_searches_enough_visitors_made(settings):
    settings.SEARCH_ANALYTICS = {"suggest_min_visitors": 3}
    day("search tips", 1, 9, visitors=2)
    day("search tips", 2, 3, visitors=2)  # 4 visitors over the period
    day("search engines", 1, 6, visitors=3)
    day("search for my email address", 1, 20, visitors=1)  # one visitor
    day("searching nothing", 1, 8, zero=8, visitors=5)  # found nothing
    day("deep search", 1, 5, visitors=3)  # a word starts with it
    day("search old", 200, 50, visitors=50)  # before the retention period
    data = visitor().get("/autocomplete/", {"q": "sea"}).json()
    assert [s["query"] for s in data["searches"]] == [
        "search tips",
        "search engines",
        "deep search",
    ]
    assert data["searches"][0]["html"] == "<mark>sea</mark>rch tips"
    assert data["searches"][2]["html"] == "deep <mark>sea</mark>rch"
    SuggestedSearch.objects.create(
        index_name="testapp.article", query="search engines", hidden=True
    )
    SuggestedSearch.objects.create(index_name="testapp.article", query="seasonal")
    cached = visitor().get("/async/autocomplete/", {"q": "sea"}).json()
    assert cached["searches"] == data["searches"], "kept briefly, for every keystroke"
    cache.clear()
    data = visitor().get("/async/autocomplete/", {"q": "sea"}).json()
    assert [s["query"] for s in data["searches"]] == [
        "seasonal",
        "search tips",
        "deep search",
    ], "the admin's own first; hidden ones never"


def test_a_phrase_from_one_visitor_never_becomes_a_suggestion(settings):
    settings.SEARCH_ANALYTICS = {"suggest_min_visitors": 2}
    client = visitor()
    for _ in range(20):
        client.get("/search.json", {"q": "search tips"})
        client.post("/search/?q=search+tips", {"sift_settled": "1"})
    assert SearchQueryDay.objects.get().visitors == 1
    assert visitor().get("/autocomplete/", {"q": "sea"}).json()["searches"] == []


def test_searches_made_while_typing_count_once_they_settle(monkeypatch):
    client = visitor()
    client.get("/search/", {"q": "search tips", "sift_typing": "1"})
    assert not SearchQueryDay.objects.exists(), "a keystroke's search"
    ran = []
    monkeypatch.setattr(
        "django_sift.views.SearchMixin.build_search",
        lambda self, form: ran.append(form) or None,
    )
    client.post("/search/?q=search+tips", {"sift_settled": "1"})
    row = SearchQueryDay.objects.get()
    assert (row.query, row.zero_results) == ("search tips", 0)
    assert ran == [], "counted from the search made while typing"


def test_a_settled_search_without_one_typed_is_searched_again():
    visitor().post("/search/?q=search+tips", {"sift_settled": "1"})
    assert SearchQueryDay.objects.get().zero_results == 0


def test_settled_beacons_count_as_searches_for_the_throttle(settings):
    settings.SEARCH_THROTTLE = {"search": "1/min", "click": "100/min"}
    client = visitor()
    assert client.post("/search/?q=a", {"sift_settled": "1"}).status_code == 204
    assert client.post("/search/?q=a", {"sift_settled": "1"}).status_code == 429
    assert client.post("/search/?q=a", {"sift_click": "1"}).status_code == 204


def test_what_people_search_next_is_counted():
    client = visitor()
    client.get("/search/", {"q": "lamp", "sift_previous": "lantern"})
    client.get("/search.json", {"q": "lamp", "sift_previous": "lantern"})
    client.get("/search/", {"q": "lantern oil", "sift_previous": "lantern"})
    pair = SearchReformulation.objects.get()
    assert (pair.from_query, pair.to_query, pair.count) == ("lantern", "lamp", 2)
    assert pair.day == timezone.localdate()


def test_insights_flag_clicks_moving_down_the_ranking(admin_client):
    def clicks(query, ago, number, positions):
        day(query, ago, number)
        SearchQueryDay.objects.filter(
            query=query, day=timezone.localdate() - dt.timedelta(days=ago)
        ).update(clicks=number, click_positions=positions)

    for query in ("desk", "lamp", "stable", "rare", "rising"):
        clicks(query, 7, 20, 40)
    clicks("desk", 1, 19, 70)
    clicks("desk", 0, 1, 10)
    clicks("lamp", 0, 50, 210)
    clicks("stable", 0, 100, 399)
    clicks("rare", 0, 19, 190)
    clicks("rising", 0, 30, 30)
    response = admin_client.get(INSIGHTS, {"days": 7})
    rows = response.context["deeper_clicks"]
    assert [row.query for row in rows] == ["lamp", "desk"]
    assert [(row.previous_position, row.average_position) for row in rows] == [
        (2, 4.2),
        (2, 4),
    ]
    assert "Clicks further down the results" in response.content.decode()
    assert not admin_client.get(INSIGHTS).context["deeper_clicks"]


def test_insights_reuse_verified_spelling_results(admin_client, monkeypatch):
    from python_sift.query.search import Search

    execute = Search.execute
    queries = []

    def recorded(search):
        found = execute(search)
        queries.append(found.query_text)
        return found

    monkeypatch.setattr(Search, "execute", recorded)
    day("serch", 1, 4, zero=4)
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Did you mean “search”? Finds 3." in page
    assert queries.count("search") == 1


def test_insights_offer_fixes_for_searches_that_found_nothing(admin_client):
    day("serch", 1, 4, zero=4)
    day("tipz", 1, 3, zero=3)
    SearchReformulation.objects.create(
        index_name="testapp.article",
        from_query="tipz",
        to_query="search tips",
        day=timezone.localdate(),
        count=3,
    )
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Did you mean “search”? Finds 3." in page
    assert "relevance/?rule=serch+%3D%3E+search" in page, "a one-way synonym"
    assert "People then searched “search tips”." in page
    assert "What people search next" in page and "Make a synonym" in page


def test_insights_show_reformulations_of_the_period_only(admin_client):
    SearchReformulation.objects.create(
        index_name="testapp.article",
        from_query="lanternx",
        to_query="torchx",
        day=timezone.localdate() - dt.timedelta(days=60),
        count=9,
    )
    assert "lanternx" not in admin_client.get(INSIGHTS).content.decode()
    assert "lanternx" in admin_client.get(INSIGHTS, {"days": 90}).content.decode()


def test_admins_hide_and_add_suggestions(admin_client, settings):
    settings.SEARCH_ANALYTICS = {"suggest_min_visitors": 1}
    day("search tips", 1, 9)
    page = admin_client.get(INSIGHTS).content.decode()
    assert "Suggested as people type" in page and "search tips" in page
    admin_client.post(INSIGHTS, {"query": "Search tips", "action": "hide"})
    assert SuggestedSearch.objects.get().hidden, "normalised, then hidden"
    admin_client.post(INSIGHTS, {"query": "opening hours", "action": "add"})
    assert SuggestedSearch.objects.filter(query="opening hours", hidden=False).exists()
    admin_client.post(INSIGHTS, {"query": "search tips", "action": "reset"})
    assert not SuggestedSearch.objects.filter(query="search tips").exists()


def test_a_failed_count_is_logged_without_what_was_searched(rf, caplog, monkeypatch):
    from django.db import DatabaseError

    from django_sift.contrib.analytics import recording

    def refuse(model, key, amounts):
        raise DatabaseError(f"Key (query)=({key['query']}) already exists.")

    monkeypatch.setattr(recording, "increment", refuse)
    request = rf.get("/", headers={"user-agent": "Mozilla/5.0"})
    recording.record_search(request, "articles", "private words", 1)
    assert "DatabaseError" in caplog.text
    assert "private words" not in caplog.text
