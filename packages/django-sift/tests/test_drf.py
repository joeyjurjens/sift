import pytest
from rest_framework.test import APIClient

from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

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
    assert get("/api/search/", page="0").status_code == 404  # DRF's convention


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


def test_search_filter_asks_for_no_more_hits_than_the_engines_largest_page(settings):
    from python_sift.backends.base.handler import backends

    # Typesense returns at most 250 hits a page, fewer than search_max_results.
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "default": {
            "BACKEND": "python_sift.backends.memory.MemoryBackend",
            "OPTIONS": {
                "behave_like": "python_sift.backends.typesense.TypesenseBackend"
            },
        },
    }
    backends.close_all()
    try:
        indexing.update(ArticleIndex)
        titles = [item["title"] for item in get("/api/articles/", q="django").json()]
        assert titles == ["Django search"]
    finally:
        backends.close_all()


def test_search_api_caps_paging_depth():
    assert get("/api/search/", page=10_000).status_code == 404


def test_search_filter_rejects_huge_queries():
    assert get("/api/articles/", q="x" * 201).status_code == 400


def test_openapi_schema_documents_search_parameters():
    from rest_framework.schemas.openapi import SchemaGenerator

    schema = SchemaGenerator().get_schema(request=None, public=True)
    operation = schema["paths"]["/api/search/"]["get"]
    names = {parameter["name"] for parameter in operation["parameters"]}
    assert {"q", "category", "views_min", "views_max", "sort", "page", "size"} <= names


def test_cursor_pagination_follows_next_links_to_the_end():
    titles, url = [], "/api/search/cursor/?q=search&sort=popular"
    while url:
        data = APIClient().get(url).json()
        assert data["previous"] is None and data["count"] == 3
        titles += [hit["document"]["title"] for hit in data["results"]]
        url = data["next"]
    assert titles == ["Django search", "Search for food", "Search engines"]


def test_bad_cursors_are_not_found():
    assert get("/api/search/cursor/", cursor="nonsense").status_code == 404


def test_browsable_api_renders_the_search_form():
    response = APIClient().get("/api/search/", {"q": "search"}, HTTP_ACCEPT="text/html")
    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="q"' in content and 'name="views_min"' in content


def test_browsable_api_with_a_filterset():
    response = APIClient().get("/api/search/filtered/", HTTP_ACCEPT="text/html")
    assert response.status_code == 200
    assert 'name="min_views"' in response.content.decode()


def test_search_api_suggests_a_correction_when_nothing_is_found():
    data = get("/api/search/", q="serch").json()
    assert data["count"] == 0 and data["suggestion"] == "search"
    assert get("/api/search/", q="search").json()["suggestion"] is None


def test_search_api_follows_the_admins_redirects_unless_typing():
    from django_sift.configuration import rewrites
    from django_sift.models import Curation

    Curation.objects.create(
        index_name="testapp.article", query="returns", redirect="/help/returns/"
    )
    rewrites.loader.invalidate()
    assert get("/api/search/", q="Returns").json() == {"redirect": "/help/returns/"}
    typing = get("/api/search/", q="returns", sift_typing="1").json()
    assert "results" in typing, "while typing, results show"


def test_search_api_redirects_a_removed_filter_to_the_clean_url():
    response = get("/api/search/", q="search", category="dev", sift_remove="category")
    assert response.status_code == 302
    assert response["Location"] == "/api/search/?q=search"


def test_search_api_sends_searches_but_not_those_typed_live():
    from django_sift.signals import search_performed

    sent = []

    def receiver(sender, request, query, total, **kwargs):
        sent.append((sender._meta.name, query, total, type(request).__name__))

    search_performed.connect(receiver)
    try:
        get("/api/search/", q="engines", sift_typing="1")
        assert sent == []
        get("/api/search/", q="engines")
    finally:
        search_performed.disconnect(receiver)
    assert sent == [("testapp.article", "engines", 1, "WSGIRequest")]
