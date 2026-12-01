import pytest
from rest_framework.test import APIClient

from django_sift.core import indexing
from tests.testapp.models import Article
from tests.testapp.search import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)


def get(url: str, **params):
    return APIClient().get(url, params, format="json")


def test_search_api_pages_like_drf():
    data = get("/api/search/", q="search").json()
    assert data["count"] == 3
    assert len(data["results"]) == 2
    assert data["previous"] is None
    assert "page=2" in data["next"]
    second = get("/api/search/", q="search", page=2).json()
    assert len(second["results"]) == 1 and second["next"] is None
    assert "page=" not in second["previous"]


def test_search_api_facets_and_page_size():
    data = get("/api/search/", q="search", category="dev", size=10).json()
    assert data["count"] == 2 and len(data["results"]) == 2
    labels = {item["value"]: item["label"] for item in data["facets"]["category"]}
    assert labels == {"dev": "Development (2)", "food": "food (1)"}


def test_search_api_rejects_invalid_parameters():
    response = get("/api/search/", views_min="lots")
    assert response.status_code == 400
    assert "views" in response.json()
    assert get("/api/search/", page="0").status_code == 400


def test_search_api_can_serialize_model_objects():
    data = get("/api/search/objects/", q="django").json()
    assert data["results"] == [
        {
            "id": Article.objects.get(title="Django search").pk,
            "title": "Django search",
            "category": "dev",
        }
    ]


def test_search_filter_narrows_a_viewset_in_relevance_order():
    titles = [item["title"] for item in get("/api/articles/", q="django search").json()]
    assert titles[0] == "Django search"
    assert set(titles) == {"Django search", "Search engines", "Search for food"}
    assert len(get("/api/articles/").json()) == 4
    assert get("/api/articles/", q="nothing-matches").json() == []
