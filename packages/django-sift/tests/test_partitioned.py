"""Partitioned indexes in Django: an index per language prepared with
Django's language active, a customer's own catalog picked per request, and
the console counting every partition."""

import json
from typing import Any

from django.test import RequestFactory
from django.utils import translation

import pytest

import python_sift as sift
from django_sift.console.base import console_search
from django_sift.console.status import backend_statuses
from python_sift import indexing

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


def test_a_view_picks_the_customers_catalog():
    from django_sift.views import SearchJsonView

    class CatalogSearch(SearchJsonView):
        """Each customer searches its own catalog."""

        index = Catalog
        document_fields = ["name"]

        def get_base_search(self):
            return super().get_base_search().partition(self.request.GET["customer"])

    request = RequestFactory().get("/", {"customer": "globex", "q": "widget"})
    response: Any = CatalogSearch.as_view()(request)
    assert json.loads(response.content)["total"] == 1
    with pytest.raises(sift.InvalidSearch, match="pick one"):
        Catalog.search().query("widget").execute()


def test_the_console_counts_and_searches_every_partition():
    assert backend_statuses(Catalog, documents=True)[0].documents == 2, "both catalogs"
    request = RequestFactory().get("/", {"sift_partition": "globex"})
    assert console_search(Catalog, request).stored_index().partition == "globex"
    assert console_search(Catalog, None).stored_index().partition == "acme", "the first"


@pytest.fixture
def registered():
    from python_sift.registry import registry

    registry.register(Catalog)
    yield
    registry.unregister(Catalog)


@pytest.mark.django_db
def test_the_overview_lists_partitions_and_rebuilds_one(
    registered, admin_client, django_capture_on_commit_callbacks
):
    from django_sift.models import IndexJob

    base = "/admin/django_sift/searchindex/partitioned_catalog/"
    page = admin_client.get(base).content.decode()
    assert "Partitions" in page and "partitioned_catalog__acme" in page
    assert 'name="partition" value="globex"' in page
    indexing.clear(Catalog.in_partition("globex"))
    with django_capture_on_commit_callbacks(execute=True):
        answer = admin_client.post(
            base + "run/",
            {"backend": "default", "action": "rebuild", "partition": "globex"},
        )
    assert answer.status_code == 302
    job = IndexJob.objects.get()
    assert (job.partition, job.status) == ("globex", "succeeded")
    found = Catalog.in_partition("globex").search().execute()
    assert found.total == 1, "rebuilt on its own"
    admin_client.post(
        base + "run/", {"backend": "default", "action": "rebuild", "partition": "x"}
    )
    assert IndexJob.objects.count() == 1, "an unknown partition is refused"


def test_rebuilding_one_partition_leaves_the_others_as_they_are(
    registered,
    django_capture_on_commit_callbacks,
):
    from django_sift.indexing.jobs import start_job

    indexing.clear(Catalog)
    with django_capture_on_commit_callbacks(execute=True):
        start_job(Catalog, "default", "rebuild", partition="globex")
    assert Catalog.in_partition("globex").search().execute().total == 1
    assert Catalog.in_partition("acme").search().execute().total == 0


def test_synonyms_and_stopwords_apply_per_language_partition():
    from django_sift.models import StopwordList, SynonymRule

    SynonymRule.objects.create(index_name="partitioned_brochures", rule="ketel, pot")
    SynonymRule.objects.create(
        index_name="partitioned_brochures", language="nl", rule="kookpot, ketel"
    )
    StopwordList.objects.create(
        index_name="partitioned_brochures", language="en", words="de"
    )
    with translation.override("nl"):
        assert Brochures.search().query("kookpot").execute().total == 1
        assert Brochures.search().query("pot").execute().total == 1, "any language"
        dutch = Brochures.search().query("de ketel").rewritten().query
        assert dutch is not None and "de" in str(dutch), "English stopwords stay out"
    with translation.override("en"):
        assert Brochures.search().query("kookpot").execute().total == 0
        english = Brochures.search().query("de kettle").rewritten().query
        assert english is not None and "'de" not in str(english)
