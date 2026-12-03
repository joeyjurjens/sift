import datetime as dt

from django.contrib.auth.models import User
from django.test import Client
from django.utils import timezone

import pytest

from django_sift import analytics
from django_sift.models import SearchQuery, SearchQueryDay
from sift import indexing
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
    assert "/admin/django_sift/synonymrule/add/?rule=zzz" in page
    assert "merchandising/new/?q=zzz" in page
    longer = admin_client.get(INSIGHTS, {"days": 90}).content.decode()
    assert "ancient" in longer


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
