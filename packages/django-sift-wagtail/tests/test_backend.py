"""Wagtail searching with sift: indexes made from search_fields, the
queryset's filters on the engine (or the database, when the engine can't
apply them exactly), and Wagtail's own admin searching through it."""

from io import StringIO
from typing import Any

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client

import pytest
from modelsearch.backends.base import SearchFieldError
from wagtail.models import Page
from wagtail.search.backends import get_search_backend

from django_sift_modelsearch import indexes
from django_sift_modelsearch.backend import SearchBackend
from python_sift import indexing
from python_sift.registry import registry
from tests.site.models import BlogPage, Notice, Product, Region

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def empty_indexes():
    for index in registry:
        indexing.clear(index)
    yield
    for index in registry:
        indexing.clear(index)


@pytest.fixture
def pages():
    home = Page.objects.get(depth=2)
    kettle = home.add_child(
        instance=BlogPage(
            title="Copper kettle", body="<p>Boils water fast</p>", featured=True
        )
    )
    lamp = home.add_child(instance=BlogPage(title="Copper lamp", body="<p>Bright</p>"))
    mine = home.add_child(instance=Page(title="Copper mine"))
    return {"home": home, "kettle": kettle, "lamp": lamp, "mine": mine}


def q(queryset: Any) -> Any:
    """A queryset with Wagtail's search methods (added at runtime)."""
    return queryset


def made(model: Any) -> Any:
    found = indexes.index_for(model)
    assert found is not None
    return found


def titles(results) -> list[str]:
    return sorted(str(page.title) for page in results)


def test_the_backend_is_wagtails():
    assert isinstance(get_search_backend(), SearchBackend)


def test_an_index_is_made_from_search_fields():
    index = made(BlogPage)
    assert index is made(Page), "page types share Page's index"
    fields = index.get_fields()
    assert fields["title"].searchable and getattr(fields["title"], "autocomplete")
    assert fields["body"].searchable, "BlogPage's own search field"
    assert fields["featured"].filterable and fields["live"].filterable
    assert fields["title_filter"].filterable, "a searched field filtered too"
    assert index._meta.name in registry


def test_pages_are_found_with_their_types(pages):
    assert titles(q(Page.objects).search("copper")) == [
        "Copper kettle",
        "Copper lamp",
        "Copper mine",
    ]
    assert titles(q(BlogPage.objects).search("copper")) == [
        "Copper kettle",
        "Copper lamp",
    ]
    assert titles(q(BlogPage.objects).search("water")) == ["Copper kettle"], "the body"


def test_a_relation_of_one_page_type_is_searched_and_faceted(pages):
    north = Region.objects.create(name="Northumbria")
    pages["lamp"].region = north
    pages["lamp"].save_revision().publish()
    index = made(Page)
    # Every page type's documents are built, also those without the relation.
    indexing.rebuild(index)
    assert titles(q(Page.objects).search("northumbria")) == ["Copper lamp"]
    results = (
        index.search()
        .filter(index.region_name_filter == "Northumbria")
        .facet(index.region_name_filter.terms())
        .execute()
    )
    assert [hit.id for hit in results] == [str(pages["lamp"].pk)]
    assert [
        bucket.value for bucket in results.facets["region_name_filter"].buckets
    ] == ["Northumbria"]


def test_the_querysets_filters_run_on_the_engine(pages):
    found = q(BlogPage.objects.filter(featured=True)).search("copper")
    assert found.query_compiler.exact, "a FilterField: the engine filters"
    assert titles(found) == ["Copper kettle"]
    children = q(pages["home"].get_children().live()).search("copper")
    assert children.query_compiler.exact, "the page tree: path and depth"
    assert len(children) == 3 and children.count() == 3
    assert titles(q(Page.objects.exclude(pk=pages["mine"].pk)).search("copper")) == [
        "Copper kettle",
        "Copper lamp",
    ]


def test_what_the_engine_cant_apply_the_database_does(pages):
    found = q(Page.objects.filter(title__icontains="MINE")).search("copper")
    assert not found.query_compiler.exact
    assert titles(found) == ["Copper mine"]
    ordered = Page.objects.filter(depth=3).order_by("-title")
    by_title = q(ordered).search("copper", order_by_relevance=False)
    assert [page.title for page in by_title] == [
        "Copper mine",
        "Copper lamp",
        "Copper kettle",
    ], "the queryset's own ordering"


def test_results_page_count_facet_and_score(pages):
    found = q(BlogPage.objects).search("copper")
    assert found.count() == 2 and len(found[0:1]) == 1
    assert found.facet("featured") == {True: 1, False: 1}
    scored = list(found.annotate_score("relevance"))
    assert all(hasattr(page, "relevance") for page in scored)


def test_autocomplete_and_fields(pages):
    assert titles(q(Page.objects).autocomplete("cop")) == [
        "Copper kettle",
        "Copper lamp",
        "Copper mine",
    ]
    assert titles(q(BlogPage.objects).search("bright", fields=["body"])) == [
        "Copper lamp"
    ]
    with pytest.raises(SearchFieldError, match="doesn.t search"):
        q(BlogPage.objects).search("bright", fields=["slug_unknown"])


def test_wagtails_admin_searches_with_sift(pages):
    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    found = client.get("/admin/pages/search/", {"q": "kettle"}).content.decode()
    assert "Copper kettle" in found and "Copper mine" not in found
    Notice.objects.create(title="Water outage", urgent=True)
    Notice.objects.create(title="Road works")
    listing = client.get("/admin/snippets/site/notice/", {"q": "wat"}).content.decode()
    assert "Water outage" in listing and "Road works" not in listing
    Product.objects.create(name="Desk lamp")
    Product.objects.create(name="Kettle")
    products = client.get(
        "/admin/snippets/site/product/", {"q": "lam"}
    ).content.decode()
    assert "Desk lamp" in products and "Kettle</a>" not in products


def test_update_index_rebuilds_through_sift(pages):
    index = made(Page)
    indexing.clear(index)
    assert q(Page.objects).search("copper").count() == 0
    call_command("update_index", stdout=StringIO())
    assert q(Page.objects).search("copper").count() == 3


def test_an_index_can_be_printed_as_code():
    out = StringIO()
    call_command("sift_modelsearch_export", "site.BlogPage", stdout=out)
    code = out.getvalue()
    assert "class PageIndex(ModelSearchIndex):" in code
    assert "body = sift.TextField(null=True, searchable=True)" in code
    assert "featured = sift.BooleanField(" in code
    compile(code, "exported", "exec")


def test_primary_keys_filter_by_document_id(pages):
    kettle = pages["kettle"]
    found = q(BlogPage.objects.filter(pk=kettle.pk)).search("copper")
    assert found.query_compiler.exact and titles(found) == ["Copper kettle"]
    some = q(Page.objects.filter(pk__in=[kettle.pk, pages["mine"].pk])).search("copper")
    assert titles(some) == ["Copper kettle", "Copper mine"]


def test_wagtails_image_tags_keep_their_boost():
    from wagtail.images.models import Image

    tags = made(Image).get_field("tags_name")
    assert tags.searchable and tags.boost == 10


def test_wagtails_page_bookkeeping_stays_out_of_search_pages():
    offered = made(Page).public_fields()
    assert "path" not in offered and "translation_key" not in offered
    assert "live" in offered, "a page's own state stays"
    assert made(Page).get_field("path").filterable, "Wagtail still filters on it"


def test_model_viewsets_search_with_sift():
    from tests.site.models import Region, Supplier

    client = Client()
    client.force_login(User.objects.create_superuser("admin", "a@example.com", "x"))
    Supplier.objects.create(name="Copper works")
    Supplier.objects.create(name="Glass factory")
    listing = client.get("/admin/suppliers/", {"q": "copp"}).content.decode()
    assert "Copper works" in listing and "Glass factory" not in listing, "no Indexed"
    Region.objects.create(name="Northern hills")
    Region.objects.create(name="Southern coast")
    regions = client.get("/admin/regions/", {"q": "nort"}).content.decode()
    assert "Northern hills" in regions and "Southern coast" not in regions, "Indexed"


def test_listings_search_with_the_projects_sift_options(settings):
    from django_sift_wagtail.views import search_backend

    settings.WAGTAILSEARCH_BACKENDS = {
        "default": {"BACKEND": "modelsearch.backends.database"},
        "sift": {
            "BACKEND": "django_sift_modelsearch.backend",
            "CANDIDATES": 50,
            "USING": "default",
        },
    }
    backend = search_backend()
    assert (backend.candidates, backend.alias) == (50, "default")
    settings.WAGTAILSEARCH_BACKENDS = {
        "default": {"BACKEND": "django_sift_modelsearch.backend", "CANDIDATES": 7}
    }
    assert search_backend().candidates == 7


def test_wagtails_scoping_goes_on_as_a_sift_search(pages):
    import django_sift as sift

    PageIndex = made(Page)
    blog = sift.in_queryset(BlogPage.objects.live().child_of(pages["home"]))
    results = (
        PageIndex.search("copper")
        .filter(blog)
        .facet(PageIndex.featured.terms())
        .execute()
    )
    assert results.total == 2
    assert {b.value: b.count for b in results.facets["featured"].buckets} == {
        True: 1,
        False: 1,
    }
    loaded = results.objects()
    assert {type(page) for page in loaded} == {BlogPage}, "specific pages back"
    assert any(page.featured for page in loaded)


def test_a_site_search_page_wagtail_scopes_and_sift_searches(pages, client):
    page = client.get("/search/", {"q": "copper", "featured": "true"})
    html = page.content.decode()
    assert "Copper kettle (Blog page)" in html and "Copper lamp" not in html
    assert "<legend>Featured</legend>" in html, "facets from sift's default form"
    unpublished = pages["lamp"]
    unpublished.live = False
    unpublished.save()
    assert "Copper lamp" not in client.get("/search/", {"q": "lamp"}).content.decode()


def test_an_exported_index_replaces_the_made_one(pages):
    out = StringIO()
    call_command("sift_modelsearch_export", "wagtailcore.Page", stdout=out)
    made_one = made(Page)
    # As a project's sift.py would: the code, registered under the same name.
    code = out.getvalue().replace("@sift.register\n", "")
    namespace: dict[str, Any] = {}
    exec(compile(code, "sift.py", "exec"), namespace)
    owned = namespace["PageIndex"]
    registry.replace(owned)
    try:
        assert indexes.index_for(BlogPage) is owned, "a registered index wins"
        indexing.rebuild(owned)
        assert titles(q(BlogPage.objects).search("water")) == ["Copper kettle"]
        assert {type(page) for page in owned.search("copper").execute().objects()} == {
            BlogPage,
            Page,
        }
    finally:
        registry.replace(made_one)
