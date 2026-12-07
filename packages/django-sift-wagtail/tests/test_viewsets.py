"""Wagtail's admin listings and snippet choosers searching with sift, for
models with a sift index and no search_fields."""

import pytest

from django_sift_wagtail.views import ModelIndexView
from python_sift import indexing
from python_sift.registry import registry
from tests.site.models import Product, Supplier

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def empty_indexes():
    for index in registry:
        indexing.clear(index)
    yield
    for index in registry:
        indexing.clear(index)


@pytest.fixture
def admin_client(client, django_user_model):
    client.force_login(
        django_user_model.objects.create_superuser("admin", "a@example.com", "x")
    )
    return client


def test_the_snippet_chooser_offers_a_search_box_and_searches_with_sift(admin_client):
    Product.objects.create(name="Desk lamp")
    Product.objects.create(name="Kettle")
    chooser = admin_client.get("/admin/snippets/choose/site/product/").json()
    assert 'name="q"' in chooser["html"]
    results = admin_client.get(
        "/admin/snippets/choose/site/product/results/", {"q": "lam"}
    ).content.decode()
    assert "Desk lamp" in results and "Kettle" not in results


def test_a_listing_searches_only_the_viewsets_search_fields(admin_client):
    Supplier.objects.create(name="Copper works", city="Amsterdam")
    Supplier.objects.create(name="Glass factory", city="Utrecht")
    by_name = admin_client.get("/admin/suppliers/", {"q": "copp"}).content.decode()
    assert "Copper works" in by_name and "Glass factory" not in by_name
    by_city = admin_client.get("/admin/suppliers/", {"q": "amsterdam"})
    assert "Copper works" not in by_city.content.decode(), "city isn't searched"


def test_a_listing_uses_the_viewsets_search_backend(settings):
    settings.WAGTAILSEARCH_BACKENDS = {
        "default": {"BACKEND": "django_sift_modelsearch.backend", "CANDIDATES": 7},
        "listings": {"BACKEND": "django_sift_modelsearch.backend", "CANDIDATES": 50},
    }
    named = ModelIndexView(model=Supplier, search_backend_name="listings")
    found = named.get_search_backend()
    assert found is not None and found.candidates == 50
    default = ModelIndexView(model=Supplier).get_search_backend()
    assert default is not None and default.candidates == 7


def test_a_listing_without_a_search_backend_searches_in_the_database():
    view = ModelIndexView(model=Supplier, search_backend_name="")
    assert view.get_search_backend() is None
