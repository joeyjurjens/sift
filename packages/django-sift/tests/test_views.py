from dataclasses import replace

from django.core.exceptions import ImproperlyConfigured
from django.template.response import TemplateResponse
from django.test import AsyncClient, Client, RequestFactory

import pytest

from django_sift.forms import FacetField
from python_sift import indexing
from tests.testapp.forms import ArticleSearchForm
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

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
        results = form.apply_to().execute()
        form.update_from(results)
        return form, results

    def test_a_form_searches_text_and_counts_facets(self):
        form, results = self.run(q="search", category=["dev"])
        assert titles(results) == ["Django search", "Search engines"]
        category = form.fields["category"]
        assert isinstance(category, FacetField)
        assert dict(category.choices) == {
            "dev": "Development (2)",
            "food": "food (1)",
        }

    def test_a_search_box_finds_words_from_their_start(self):
        _, results = self.run(q="garde")
        assert titles(results) == ["Gardening"]
        _, results = self.run(q="engines sear")
        assert titles(results) == [
            "Django search",
            "Search engines",
            "Search for food",
        ]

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
        results = form.apply_to().execute()
        form.update_from(results)
        category = form.fields["category"]
        assert isinstance(category, FacetField)
        assert len(category.buckets) == 3


class TestViews:
    @pytest.mark.parametrize("raw", ["²", "9" * 5000])
    def test_unparseable_page_numbers_are_not_found(self, raw):
        for path in ("/search/", "/api/search/"):
            assert Client().get(path, {"page": raw}).status_code == 404

    @pytest.mark.parametrize("estimate", [1, 50])
    def test_group_estimates_do_not_hide_pages_or_link_past_the_end(
        self, monkeypatch, estimate
    ):
        from python_sift.query.search import Search

        execute = Search.execute

        def estimated(search):
            found = execute(search.collapse(ArticleIndex.category))
            return replace(found, total=estimate, total_is_exact=False)

        monkeypatch.setattr(Search, "execute", estimated)
        client = Client()
        assert client.get("/search/").context["page_obj"].has_next()
        last = client.get("/search/", {"page": 2})
        assert last.status_code == 200
        assert not last.context["page_obj"].has_next()
        assert client.get("/search/", {"page": 3}).status_code == 404
        assert "page=2" in client.get("/api/search/").json()["next"]
        second = client.get("/api/search/", {"page": 2}).json()
        assert second["count"] == 3 and second["next"] is None
        assert client.get("/api/search/", {"page": 3}).status_code == 404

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
    def test_an_async_view_renders_html(self):
        import asyncio

        async def get():
            return await AsyncClient().get("/async/search/", {"q": "django"})

        response = asyncio.run(get())
        assert response.status_code == 200
        assert "<li>Django search</li>" in response.content.decode()

    @pytest.mark.django_db(transaction=True)
    def test_an_async_view_suggests_a_correction_when_nothing_is_found(self):
        import asyncio

        async def get(text):
            return await AsyncClient().get("/async/search/", {"q": text})

        response = asyncio.run(get("serch"))
        assert str(response.context["suggestion"]) == "search"
        assert asyncio.run(get("search")).context["suggestion"] is None

    def test_a_json_view_returns_hits_facets_and_errors(self):
        data = Client().get("/search.json", {"q": "search", "category": "dev"}).json()
        assert data["total"] == 2
        labels = {item["value"]: item["label"] for item in data["facets"]["category"]}
        assert labels["dev"] == "Development (2)"
        assert data["errors"] == {}

    def test_json_view_describes_the_form(self):
        data = Client().get("/search.json", {"q": "search", "sort": "popular"}).json()
        form = data["form"]
        assert form["q"] == {"label": "Q", "kind": "query", "value": "search"}
        assert form["category"] == {
            "label": "Category",
            "kind": "facet",
            "widget": "checkboxes",
            "options": {"search": "auto", "visible": None},
            "searchable": False,
        }
        assert form["views"]["kind"] == "range"
        assert form["views"]["names"] == ["views_min", "views_max"]
        assert form["sort"]["value"] == "popular"
        assert [c["value"] for c in form["sort"]["choices"]] == ["relevance", "popular"]

    def test_json_view_reports_form_errors(self):
        data = Client().get("/search.json", {"views_min": "lots"}).json()
        assert "views" in data["errors"]


class TestFacetValues:
    def values(self, url="/facet-values/", **params):
        response = Client().get(url, params)
        return response.status_code, response.json()

    def test_values_within_the_search(self):
        status, data = self.values(sift_facet="category", sift_facet_q="D", q="search")
        assert status == 200
        assert data["facet"] == "category"
        [found] = data["values"]
        html = found.pop("html")
        assert found == {
            "value": "dev",
            "key": "dev",
            "label": "Development",
            "count": 2,
            "selected": False,
        }
        assert 'value="dev"' in html and "Development (2)" in html
        assert " id=" not in html, "the page has its own options' ids"

    def test_own_selection_is_ignored_others_narrow(self):
        _, data = self.values(sift_facet="category", sift_facet_q="f", category="dev")
        assert [v["value"] for v in data["values"]] == ["food"]
        _, data = self.values(sift_facet="category", sift_facet_q="d", tags="cooking")
        assert data["values"] == []

    def test_only_facets_of_the_form(self):
        status, data = self.values(sift_facet="q", sift_facet_q="d")
        assert status == 400
        assert "facet" in data["error"]
        status, _ = self.values(sift_facet="category", sift_facet_q="x" * 101)
        assert status == 400

    def test_search_pages_answer_them_too(self):
        status, data = self.values("/search/", sift_facet="category", sift_facet_q="ho")
        assert status == 200
        assert [v["value"] for v in data["values"]] == ["home"]
        _, data = self.values("/search.json", sift_facet="category", sift_facet_q="ho")
        assert [v["value"] for v in data["values"]] == ["home"]

    def test_async_views_search_facet_values(self):
        for url in ("/async/facet-values/", "/async/search/"):
            response = Client().get(
                url, {"sift_facet": "category", "sift_facet_q": "ho"}
            )
            assert [v["value"] for v in response.json()["values"]] == ["home"]


class TestSafeguards:
    def test_long_queries_are_form_errors(self):
        form = ArticleSearchForm(data={"q": "x" * 201})
        results = form.apply_to().execute()
        assert "q" in form.errors
        assert results.total == 4

    def test_too_many_facet_selections_are_form_errors(self):
        form = ArticleSearchForm(data={"category": [f"c{i}" for i in range(21)]})
        form.apply_to()
        assert "category" in form.errors

    def test_deep_pages_are_not_found_before_searching(self):
        assert Client().get("/search/", {"page": 5001}).status_code == 404

    def test_json_views_must_choose_document_fields(self):
        with pytest.raises(ImproperlyConfigured, match="document_fields"):
            Client().get("/unconfigured.json")

    def test_json_views_only_return_chosen_fields(self):
        data = Client().get("/search.json", {"q": "django"}).json()
        assert set(data["hits"][0]["document"]) == {"title", "category"}

    def test_view_hooks_follow_django(self):
        from django.core.paginator import Paginator

        from tests.testapp.views import ArticleSearchView

        class CountingPaginator(Paginator):
            pass

        class Custom(ArticleSearchView):
            paginator_class = CountingPaginator
            prefix = "s"

            def get_paginate_by(self, queryset=None):
                return 1

        response = Custom.as_view()(RequestFactory().get("/", {"s-q": "search"}))
        assert isinstance(response, TemplateResponse) and response.context_data
        assert isinstance(response.context_data["paginator"], CountingPaginator)
        assert response.context_data["paginator"].num_pages == 3


class TestAutocomplete:
    def test_suggestions_show_the_forms_lines(self):
        data = Client().get("/autocomplete/", {"q": "search eng"}).json()
        engines = str(Article.objects.get(title="Search engines").pk)
        assert data == {
            "query": "search eng",
            "searches": [],  # nothing recorded: analytics are off
            "items_label": "Articles",
            "items": [
                {
                    "id": engines,
                    "label": "Search engines",
                    "url": "",
                    "lines": [
                        {
                            "field": "title",
                            "show": "title",
                            "name": "",
                            "text": "Search engines",
                            "html": "<mark>Search</mark> <mark>eng</mark>ines",
                            "value": "Search engines",
                            "picture": None,
                        },
                        {
                            "field": "category",
                            "show": "text",
                            "name": "",
                            "text": "dev",
                            "html": "dev",
                            "value": "dev",
                            "picture": None,
                        },
                    ],
                    "document": {"title": "Search engines", "category": "dev"},
                }
            ],
        }

    def test_short_queries_return_nothing_and_long_ones_are_rejected(self):
        data = Client().get("/autocomplete/", {"q": "s"}).json()
        assert data["items"] == [] and data["searches"] == []
        assert Client().get("/autocomplete/", {"q": "x" * 101}).status_code == 400

    @pytest.mark.django_db(transaction=True)
    def test_an_async_autocomplete_view_suggests(self):
        import asyncio

        async def get():
            return await AsyncClient().get("/async/autocomplete/", {"q": "gard"})

        assert asyncio.run(get()).json()["items"][0]["label"] == "Gardening"

    def test_query_field_points_front_end_code_at_the_endpoint(self):
        from django_sift.forms import QueryField

        html = QueryField(autocomplete_url="/autocomplete/").widget.render("q", "")
        assert 'data-autocomplete-url="/autocomplete/"' in html
        assert 'autocomplete="off"' in html


def test_query_field_keeps_lazy_urls_lazy():
    from django.urls import reverse_lazy

    from django_sift.forms import QueryField

    lazy = reverse_lazy("does-not-exist-until-rendered")
    QueryField(autocomplete_url=lazy)  # must not resolve the URL here


def test_json_view_supports_cursors():
    seen, cursor = [], None
    for _ in range(5):
        params = {
            "q": "search",
            "sort": "popular",
            **({"cursor": cursor} if cursor else {}),
        }
        data = Client().get("/search.json", params).json()
        seen += [hit["document"]["title"] for hit in data["hits"]]
        cursor = data["next_cursor"]
        if not cursor:
            break
    assert seen == ["Django search", "Search for food", "Search engines"]
    assert Client().get("/search.json", {"cursor": "nonsense"}).status_code == 404


def test_searchform_factory_builds_a_form_from_the_index():
    from django_sift.forms import FacetField, RangeField, SortField, searchform_factory

    form_class = searchform_factory(ArticleIndex)
    fields = form_class.base_fields
    assert isinstance(fields["category"], FacetField)
    assert isinstance(fields["views"], RangeField)
    sort = fields["sort"]
    assert isinstance(sort, SortField)
    assert set(sort.options) >= {"", "relevance", "views", "-views"}
    form = form_class(data={"q": "search", "category": ["dev"], "sort": "-views"})
    results = form.apply_to().execute()
    assert [hit.doc.title for hit in results] == ["Django search", "Search engines"]
    limited = searchform_factory(ArticleIndex, facets=["tags"], ranges=[], sorts=[])
    assert set(limited.base_fields) == {"q", "tags", "sort"}


class TestSharedParams:
    """Forms and other frameworks share one definition through sift.params."""

    def test_form_for_a_params_class(self):
        import python_sift as sift
        from django_sift.forms import FacetField, RangeField, form_for

        class ArticleParams(sift.SearchParams):
            q = sift.params.Query()
            category = sift.params.Facet(ArticleIndex.category)
            views = sift.params.Range(ArticleIndex.views)

            class Meta:
                index = ArticleIndex

        form_class = form_for(ArticleParams)
        assert isinstance(form_class.base_fields["category"], FacetField)
        assert isinstance(form_class.base_fields["views"], RangeField)
        form = form_class(data={"q": "search", "views_min": "100"})
        assert titles(form.apply_to().execute()) == [
            "Django search",
            "Search for food",
        ]
        same = ArticleParams.parse({"q": "search", "views_min": "100"})
        assert titles(same.search().execute()) == ["Django search", "Search for food"]

    def test_each_form_field_is_named_after_the_param_it_wraps(self):
        import python_sift as sift
        from django_sift.forms import formfield_for

        declared = [
            sift.params.Query(),
            sift.params.Facet(ArticleIndex.category),
            sift.params.Range(ArticleIndex.views),
            sift.params.Sort({"views": ("Views", ArticleIndex.views.desc())}),
        ]
        for param in declared:
            param.name = "x"
            field = formfield_for(param)
            assert type(field).__name__ == f"{type(param).__name__}Field"

    def test_forms_report_the_core_limits(self):
        form = ArticleSearchForm(
            data={"q": "x" * 201, "views_min": "9", "views_max": "1"}
        )
        assert not form.is_valid()
        assert form.errors.as_data()["q"][0].code == "max_length"
        assert form.errors.as_data()["views"][0].code == "inverted"

    def test_a_form_describes_itself_as_params(self):
        names = [spec["name"] for spec in ArticleSearchForm.params().openapi()]
        assert names == ["q", "category", "tags", "views_min", "views_max", "sort"]


def test_json_view_suggests_a_correction_when_nothing_is_found():
    data = Client().get("/search.json", {"q": "serch"}).json()
    assert data["total"] == 0
    assert data["suggestion"] == "search"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("path", ["/search.json", "/async/search.json", "/api/search/"])
def test_spelling_fallback_respects_filters_and_keeps_the_requested_page(
    monkeypatch, path
):
    from django_sift.searching import FallbackMixin

    monkeypatch.setattr(FallbackMixin, "fallback_spelling", True)
    client = Client()
    data = client.get(path, {"q": "serch", "category": "dev"}).json()
    assert data["fallback"] == "spelling"
    assert data["corrected_query"] == "search"
    assert data["suggestion"] is None
    assert data.get("total", data.get("count")) == 2
    assert "fallback" not in client.get(path, {"q": "serch", "category": "home"}).json()
    assert "fallback" not in client.get(path, {"q": "search"}).json()
    assert client.get(path, {"q": "django", "page": 2}).status_code == 404


def test_named_fallback_keeps_the_form_pages_cursors_and_facet_lookup(monkeypatch):
    from django_sift.searching import FallbackMixin
    from python_sift import Match
    from tests.testapp.views import ArticleSearchJsonView

    monkeypatch.setattr(
        FallbackMixin,
        "get_fallbacks",
        lambda self, form: {"nothing": Match("unknown"), "broader": Match("search")},
    )
    monkeypatch.setattr(ArticleSearchJsonView, "paginate_by", 2)
    client = Client()
    params = {"q": "absent", "sort": "popular"}
    page = client.get("/search/", {**params, "page": 2})
    assert page.context["form"].typed() == "absent"
    assert page.context["fallback"] == "broader"
    assert titles(page.context["results"]) == ["Search engines"]
    first = client.get("/search.json", params).json()
    assert first["next_cursor"]
    wrong = {"q": "absent", "cursor": first["next_cursor"]}
    assert client.get("/search.json", wrong).status_code == 404
    last = client.get("/search.json", {**params, "cursor": first["next_cursor"]}).json()
    assert last["fallback"] == "broader"
    assert [hit["document"]["title"] for hit in last["hits"]] == ["Search engines"]
    facet = client.get(
        "/search.json", {**params, "sift_facet": "category", "sift_facet_q": "d"}
    ).json()
    assert {item["value"]: item["count"] for item in facet["values"]} == {
        "dev": 2,
    }
    assert "fallback" not in client.get("/search.json", {"q": "django"}).json()
