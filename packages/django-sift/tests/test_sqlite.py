from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from asgiref.sync import async_to_sync

from python_sift.backends.base.handler import backends
from python_sift.backends.sql.base import SqlRequest
from python_sift.testing import PLACES, BackendConformance, ConformancePlaceIndex
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex


@pytest.mark.django_db
def test_async_searches_see_the_tests_uncommitted_data(settings) -> None:
    """Async SQL work runs on Django's thread, in its transaction (as a
    request does under ``TestCase``), not on a worker thread's connection."""
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "sqlite": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
    }
    backends.close_all()
    backend = backends["sqlite"]
    index = ConformancePlaceIndex
    backend.setup(index)
    backend.upsert(index, [index.prepare(place) for place in PLACES]).wait()
    search = index.search().using("sqlite")
    buckets = async_to_sync(backend.afacet_values)(index, search.spec, "kind", "cab", 5)
    assert [(bucket.value, bucket.count) for bucket in buckets] == [("cabin", 1)]
    cabins = search.query("cabin").spec
    results = async_to_sync(backend.aexecute)(index, cabins)
    assert [hit.id for hit in results] == ["3"]


@pytest.mark.django_db
def test_saves_before_the_first_rebuild_set_the_index_up(settings) -> None:
    """A fresh database has no search tables until something sets them up;
    an app's first saves mustn't depend on a rebuild having run."""
    settings.SEARCH_INDEXING = {"mode": "inline"}
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "default": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
    }
    backends.close_all()
    Article.objects.create(title="Fresh start", category="dev", views=1)
    assert [hit.doc.title for hit in ArticleIndex.search().execute()] == ["Fresh start"]


@pytest.mark.django_db(transaction=True)
class TestSQLiteBackend(BackendConformance):
    """Runs on the test database itself, which is SQLite: no container needed.

    Transactional, so the async test's second connection isn't blocked by a
    lock held by the test's own open transaction.
    """

    @pytest.fixture
    def alias(self, settings) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "sqlite": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
        }
        backends.close_all()
        yield "sqlite"

    def test_check_passes_on_sqlite(self, backend) -> None:
        assert backend.check() == []

    def test_native_hook_edits_the_sql_request(self, search) -> None:
        def only_cabins(request: SqlRequest) -> None:
            kind = sa.func.json_extract(request.table.c.data, "$.kind")
            request.where.append(kind == "cabin")

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]
        assert isinstance(results.raw, SqlRequest)

    def test_native_conditions_narrow_facets_too(self, search) -> None:
        def only_cabins(request: SqlRequest) -> None:
            kind = sa.func.json_extract(request.table.c.data, "$.kind")
            request.where.append(kind == "cabin")

        index = ConformancePlaceIndex
        results = search.native(only_cabins).facet(index.kind.terms()).execute()
        assert {b.value: b.count for b in results.facets[index.kind].buckets} == {
            "cabin": 1
        }

    def test_values_never_reach_the_sql_text(self, search) -> None:
        index = ConformancePlaceIndex
        assert search.filter(index.kind.startswith("%")).execute().total == 0
        assert search.filter(index.kind == "x' OR '1'='1").execute().total == 0
        assert search.query('sea" OR "cabin').execute().total == 4

    def test_startswith_is_case_sensitive(self, search) -> None:
        assert (
            search.filter(ConformancePlaceIndex.kind.startswith("Ca")).execute().total
            == 0
        )

    @pytest.mark.usefixtures("changes_places")
    def test_large_deletes_are_chunked(self, backend, search) -> None:
        index = ConformancePlaceIndex
        ids = [f"missing-{n}" for n in range(2000)] + ["1", "2"]
        assert backend.delete(index, ids).count == 2
        assert sorted(hit.id for hit in search.execute()) == ["3", "4"]
