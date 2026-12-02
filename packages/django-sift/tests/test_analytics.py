import datetime as dt

from django.contrib.auth.models import User
from django.test import Client
from django.utils import timezone

import pytest

from django_sift import analytics
from django_sift.models import SearchQuery
from sift import indexing
from tests.testapp.models import Article
from tests.testapp.search import ArticleIndex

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
    assert analytics.prune() == 1
    assert list(SearchQuery.objects.values_list("query", flat=True)) == ["search"]


def test_admin_links_to_synonyms_and_curations(enabled):
    Client().get("/search.json", {"q": "nothing here"})
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    page = client.get("/admin/django_sift/searchquery/?results=none").content.decode()
    assert "nothing here" in page
    assert "/admin/django_sift/curation/add/?query=nothing+here" in page
