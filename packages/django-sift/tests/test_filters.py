from django.test import Client

import pytest
from django_filters import filters
from rest_framework.test import APIClient

import django_sift as sift
from django_sift.contrib.filters import SearchFilterSet
from python_sift import indexing
from tests.testapp.filters import ArticleFilterSet
from tests.testapp.models import Article, Author
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    ada = Author.objects.create(name="Ada")
    Article.objects.create(
        title="Django search",
        category="dev",
        tags="python,django",
        views=500,
        author=ada,
    )
    Article.objects.create(
        title="Search engines", category="dev", tags="search", views=50
    )
    Article.objects.create(
        title="Search for food", category="food", tags="cooking", views=150
    )
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)


def titles(**params) -> list[str]:
    search = ArticleFilterSet(params).search
    return [hit.doc.title for hit in search.page(1, size=10).execute()]


def test_declared_filters_narrow_the_search():
    assert sorted(titles(min_views="100")) == ["Django search", "Search for food"]
    assert sorted(titles(categories=["food", "home"])) == [
        "Gardening",
        "Search for food",
    ]
    assert sorted(titles(hide_category="dev")) == ["Gardening", "Search for food"]
    assert sorted(titles(views_range_min="40", views_range_max="200")) == [
        "Search engines",
        "Search for food",
    ]


def test_the_ordering_filter_sorts_the_search():
    assert titles(ordering="-views") == [
        "Django search",
        "Search for food",
        "Search engines",
        "Gardening",
    ]


def test_filters_generated_from_meta_fields():
    assert titles(tags="search") == ["Search engines"]
    assert sorted(titles(tags__in="cooking,python")) == [
        "Django search",
        "Search for food",
    ]
    assert sorted(titles(author_name__isnull="false")) == ["Django search"]


def test_invalid_values_are_errors_and_skipped():
    filterset = ArticleFilterSet({"min_views": "lots"})
    assert "min_views" in filterset.errors
    assert filterset.search.execute().total == 4


def test_combines_with_an_existing_search():
    search = ArticleIndex.search("search")
    filtered = ArticleFilterSet({"categories": ["dev"]}, search=search).search
    assert filtered.execute().total == 2


def test_unsupported_lookups_fail_clearly():
    class Broken(SearchFilterSet):
        title_contains = filters.CharFilter(
            field_name="category", lookup_expr="icontains"
        )

        class Meta:
            index = ArticleIndex

    with pytest.raises(sift.FieldError, match="Unknown lookup 'icontains'"):
        _ = Broken({"title_contains": "dev"}).search


def test_views_and_drf_accept_a_filterset():
    data = Client().get("/filtered.json", {"q": "search", "min_views": "100"}).json()
    assert [hit["document"]["title"] for hit in data["hits"]] == [
        "Django search",
        "Search for food",
    ]
    bad = Client().get("/filtered.json", {"min_views": "lots"}).json()
    assert "min_views" in bad["errors"]
    api = APIClient().get("/api/search/filtered/", {"categories": ["food"]}).json()
    assert [hit["document"]["title"] for hit in api["results"]] == ["Search for food"]
    assert (
        APIClient().get("/api/search/filtered/", {"min_views": "lots"}).status_code
        == 400
    )


def test_a_filterset_without_an_index_says_what_it_needs():
    from django.core.exceptions import ImproperlyConfigured

    class Indexless(SearchFilterSet):
        pass

    with pytest.raises(ImproperlyConfigured, match="Meta.index"):
        Indexless({})
