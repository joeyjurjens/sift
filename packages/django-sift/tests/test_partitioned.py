"""Partitioned indexes in Django: an index per language prepared with
Django's language active, a customer's own catalog picked per request, and
the console counting every partition."""

from django.test import RequestFactory
from django.utils import translation

import pytest

import sift
from django_sift.admin.status import backend_status
from django_sift.console.base import console_search
from sift import indexing

pytestmark = pytest.mark.django_db


class Brochures(sift.Index):
    title = sift.TextField(searchable=True)

    # As translated model fields do: the active language's value.
    def prepare_title(self, obj):
        return obj["titles"][translation.get_language()]

    class Meta:
        name = "partitioned_brochures"
        partitions = sift.Partitions(("en", "nl"), language=True)

    @classmethod
    def get_documents(cls):
        return [{"id": 1, "titles": {"en": "Copper kettle", "nl": "Koperen ketel"}}]


class Catalog(sift.Index):
    name = sift.TextField(searchable=True)

    class Meta:
        name = "partitioned_catalog"
        partitions = sift.Partitions(("acme", "globex"))

    @classmethod
    def get_documents(cls):
        return [{"id": 1, "name": "Widget"}]

    @classmethod
    def restrict(cls, search, request):
        # Each customer searches its own catalog.
        return search.partition(request.GET["customer"])


@pytest.fixture(autouse=True)
def indexed():
    indexing.rebuild(Brochures)
    indexing.rebuild(Catalog)
    yield
    indexing.clear(Brochures)
    indexing.clear(Catalog)


def test_each_language_is_prepared_with_it_active():
    with translation.override("nl"):
        found = Brochures.search().query("koperen").execute()
    assert [hit.doc.title for hit in found] == ["Koperen ketel"]
    with translation.override("en"):
        assert Brochures.search().query("koperen").execute().total == 0


def test_restrict_picks_the_customers_catalog():
    request = RequestFactory().get("/", {"customer": "globex"})
    search = Catalog.search_for(request)
    assert search.stored_index()._meta.name == "partitioned_catalog__globex"
    assert search.query("widget").execute().total == 1


def test_the_console_counts_and_searches_every_partition():
    assert backend_status(Catalog, "default").documents == 2, "both catalogs"
    request = RequestFactory().get("/", {"sift_partition": "globex"})
    assert console_search(Catalog, request).stored_index().partition == "globex"
    assert console_search(Catalog).stored_index().partition == "acme", "the first"
