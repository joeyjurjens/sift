"""Buckets: named ranges of a number or date field, as checkboxes with
counts. In code, per search form in the admin (with live counts and
suggestions), on pages, and from the MCP tools."""

import json

from django.test import Client

import pytest

from django_sift import changes, configuration, mcp_tools
from django_sift.forms import FacetField, searchform_factory
from django_sift.managed_forms import default_form
from django_sift.models import FieldSetting, FormSetting
from sift import indexing, params
from tests.test_field_configuration import FIELDS, reload
from tests.test_managed_forms import form_page_data
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex

pytestmark = pytest.mark.django_db

POPULARITY = [
    {"label": "Popular", "from": 100, "to": None},
    {"label": "Quiet", "from": None, "to": 100},
]


@pytest.fixture(autouse=True)
def reset():
    yield
    configuration.loader.invalidate()


@pytest.fixture
def articles(settings) -> None:
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    Article.objects.create(title="Gardening", category="home", views=10)
    indexing.update(ArticleIndex)


def configure(buckets):
    """views as a facet (data), shown as buckets on the default form."""
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="views", facetable=True
    )
    FormSetting.objects.create(form="testapp.article", name="views", buckets=buckets)
    reload()


@pytest.fixture
def faceted_views() -> None:
    """views is filterable and sortable in the code, not a facet."""
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="views", facetable=True
    )
    reload()


def test_in_code_buckets_replace_the_range(articles, faceted_views):
    form_class = searchform_factory(
        ArticleIndex, buckets={"views": [("Popular", 100, None), ("Quiet", None, 100)]}
    )
    assert (
        "views" in form_class.base_fields
        and "views_range" not in form_class.base_fields
    )
    form = form_class({"views": ["100.."]})
    assert form.is_valid()
    results = form.get_search(ArticleIndex.search()).execute()
    form.update_from(results)
    assert sorted(hit.doc.title for hit in results) == [
        "Django search",
        "Search for food",
    ]
    views = form.fields["views"]
    assert isinstance(views, FacetField)
    assert views.choices == [
        ("100..", "Popular (2)"),
        ("..100", "Quiet (2)"),
    ], "both still counted: picking one doesn't hide the other"


def test_configured_pages_show_buckets_as_checkboxes(articles, client: Client):
    configure(POPULARITY)
    views = default_form(ArticleIndex)().fields["views"]
    assert isinstance(views, FacetField)
    param = views.param
    assert isinstance(param, params.Buckets)
    page = client.get("/configured/", {"views": "..100"}).content.decode()
    assert 'value="..100"' in page and "Quiet (2)" in page and "Popular (2)" in page
    data = client.get("/configured.json", {"views": "..100"}).json()
    assert data["total"] == 2
    assert data["facets"]["views"] == [
        {"value": "100..", "label": "Popular (2)", "count": 2, "selected": False},
        {"value": "..100", "label": "Quiet (2)", "count": 2, "selected": True},
    ]


def test_buckets_are_checked_against_the_field():
    views = ArticleIndex.get_field("views")
    with pytest.raises(changes.ChangeError, match="has to be a facet"):
        changes.checked_buckets(views, POPULARITY)
    assert changes.checked_buckets(views, POPULARITY, facetable=True) == POPULARITY
    assert changes.checked_buckets(
        views, [{"label": " Many ", "from": "100"}], facetable=True
    ) == [{"label": "Many", "from": 100, "to": None}], (
        "trimmed, and bounds in the field's own form"
    )
    with pytest.raises(changes.ChangeError, match="is empty"):
        changes.checked_buckets(
            views, [{"label": "Odd", "from": 100, "to": 10}], facetable=True
        )
    with pytest.raises(changes.ChangeError, match="needs a label"):
        changes.checked_buckets(views, [{"from": 1}], facetable=True)
    with pytest.raises(changes.ChangeError, match="same bounds"):
        changes.checked_buckets(
            views,
            [{"label": "A", "from": 1}, {"label": "B", "from": 1}],
            facetable=True,
        )
    with pytest.raises(changes.ChangeError, match="keyword field"):
        changes.checked_buckets(ArticleIndex.get_field("category"), POPULARITY)


def test_the_forms_tab_saves_buckets_and_refuses_bad_ones(admin_client: Client):
    forms = "/admin/django_sift/searchindex/testapp.article/forms/testapp.articles/"
    refused = admin_client.post(
        forms, form_page_data(**{"e-views-buckets": json.dumps(POPULARITY)})
    )
    assert "has to be a facet" in refused.content.decode()
    FieldSetting.objects.create(
        index_name="testapp.article", field_name="views", facetable=True
    )
    reload()
    admin_client.post(
        forms, form_page_data(**{"e-views-buckets": json.dumps(POPULARITY)})
    )
    assert FormSetting.objects.get(name="views").buckets == POPULARITY
    page = admin_client.get(forms).content.decode()
    assert "sift-buckets-toggle" in page and 'data-field="views"' in page
    bad = [{"label": "Backwards", "from": 100, "to": 1}]
    response = admin_client.post(
        forms, form_page_data(**{"e-views-buckets": json.dumps(bad)})
    )
    assert "is empty" in response.content.decode()
    assert FormSetting.objects.get(name="views").buckets == POPULARITY, "unchanged"


def test_the_editor_previews_counts_and_documents_in_no_bucket(
    articles, faceted_views, admin_client: Client
):
    url = FIELDS + "buckets/"
    partial = [{"label": "Big", "from": 100, "to": 200}]
    data = admin_client.get(
        url, {"field": "views", "buckets": json.dumps(partial)}
    ).json()
    assert data == {
        "documents": 4,
        "min": 10,
        "max": 500,
        "counts": [1],
        "uncovered": 3,
    }
    bad = admin_client.get(
        url, {"field": "views", "buckets": '[{"label": "x", "from": 5, "to": 1}]'}
    )
    assert bad.status_code == 400 and "is empty" in bad.json()["error"]
    assert admin_client.get(url, {"field": "category"}).status_code == 400


def test_suggestions_are_round_and_skip_empty_bands(
    articles, faceted_views, admin_client: Client
):
    data = admin_client.get(
        FIELDS + "buckets/", {"field": "views", "suggest": "1"}
    ).json()
    suggested = data["buckets"]
    assert suggested[0]["from"] is None and suggested[-1]["to"] is None
    edges = [bucket["from"] for bucket in suggested[1:]]
    assert all(edge % 50 == 0 for edge in edges), edges
    counts = admin_client.get(
        FIELDS + "buckets/", {"field": "views", "buckets": json.dumps(suggested)}
    ).json()
    assert 0 not in counts["counts"] and counts["uncovered"] == 0


def test_the_assistant_sets_buckets_too(articles, faceted_views):
    changed = mcp_tools.configure_form(
        "testapp.article", "views", buckets=[{"label": "Popular", "from": 100}]
    )
    views = next(entry for entry in changed["entries"] if entry["name"] == "views")
    assert views["buckets"] == [{"label": "Popular", "from": 100, "to": None}]
    mcp_tools.configure_form("testapp.article", "views", buckets=[])
    assert not FormSetting.objects.exists(), "back to the form's own"


def test_whole_numbers_stay_whole_in_urls_and_storage():
    from decimal import Decimal

    from sift.fields import DecimalField, FloatField

    rating, price = FloatField(), DecimalField()
    rating.name, price.name = "rating", "price"
    stars = params.Buckets(rating, [("4★ & up", 4.0, None)])
    assert stars.key((4.0, None)) == "4.."
    bands = params.Buckets(price, [("Mid", Decimal("50.0"), Decimal("200.5"))])
    assert bands.key((Decimal("50.0"), Decimal("200.5"))) == "50..200.5"
    price.facetable = True
    assert changes.checked_buckets(
        price, [{"label": "Mid", "from": 50.0, "to": "200.50"}]
    ) == [{"label": "Mid", "from": 50, "to": "200.50"}]
