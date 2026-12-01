from django.test import AsyncClient, Client

import pytest

from django_sift.core import indexing
from django_sift.forms import FacetField
from tests.testapp.forms import ArticleSearchForm
from tests.testapp.models import Article
from tests.testapp.search import ArticleIndex

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def articles(settings):
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(
        title="Django search", category="dev", tags="python", views=500
    )
    Article.objects.create(
        title="Search engines", category="dev", tags="search", views=50
    )
    Article.objects.create(
        title="Search for food", category="food", tags="cooking", views=150
    )
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)


def titles(results) -> list[str]:
    return sorted(hit.doc.title for hit in results)


class TestSearchForm:
    def run(self, **params):
        form = ArticleSearchForm(data=params)
        results = form.get_search().execute()
        form.update_from(results)
        return form, results

    def test_text_and_facets(self):
        form, results = self.run(q="search", category=["dev"])
        assert titles(results) == ["Django search", "Search engines"]
        category = form.fields["category"]
        assert isinstance(category, FacetField)
        assert dict(category.choices) == {
            "dev": "Development (2)",
            "food": "food (1)",
        }

    def test_range_custom_field_and_sort(self):
        _, results = self.run(
            views_min="40", views_max="600", popular="on", sort="popular"
        )
        assert [hit.doc.title for hit in results] == [
            "Django search",
            "Search for food",
        ]

    def test_invalid_fields_are_skipped_not_fatal(self):
        form, results = self.run(q="search", views_min="lots")
        assert "views" in form.errors
        assert len(results.hits) == 3

    def test_unbound_form_still_shows_facets(self):
        form = ArticleSearchForm()
        results = form.get_search().execute()
        form.update_from(results)
        category = form.fields["category"]
        assert isinstance(category, FacetField)
        assert len(category.buckets) == 3


class TestViews:
    def test_html_view_with_pagination_and_objects(self):
        response = Client().get("/search/", {"q": "search", "page": 2})
        content = response.content.decode()
        assert response.status_code == 200
        assert "page 2 of 2; 3 results" in content
        assert content.count("<li>") == 1
        assert "Development (2)" in content

    def test_pages_past_the_end_are_not_found(self):
        assert Client().get("/search/", {"page": 9}).status_code == 404
        assert Client().get("/search/", {"page": "x"}).status_code == 404

    @pytest.mark.django_db(transaction=True)
    def test_async_html_view(self):
        import asyncio

        async def get():
            return await AsyncClient().get("/async/search/", {"q": "django"})

        response = asyncio.run(get())
        assert response.status_code == 200
        assert "<li>Django search</li>" in response.content.decode()

    def test_json_view(self):
        data = Client().get("/search.json", {"q": "search", "category": "dev"}).json()
        assert data["total"] == 2
        labels = {item["value"]: item["label"] for item in data["facets"]["category"]}
        assert labels["dev"] == "Development (2)"
        assert data["errors"] == {}

    def test_json_view_reports_form_errors(self):
        data = Client().get("/search.json", {"views_min": "lots"}).json()
        assert "views" in data["errors"]
