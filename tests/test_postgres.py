from collections.abc import Iterator
from urllib.parse import urlparse

from django.db import connections

import pytest

from django_sift.backends.postgres import PostgresRequest, Sql
from django_sift.core.backends.handler import backends
from django_sift.core.testing import BackendConformance, ConformancePlaceIndex

pytestmark = pytest.mark.containers


@pytest.fixture(scope="session")
def postgres_database(postgres_url: str) -> Iterator[str]:
    """A Django database alias for the service, outside pytest-django's test DBs."""
    alias = "sift_postgres"
    url = urlparse(postgres_url)
    # configure_settings() fills Django's per-database defaults; it insists
    # on a "default" entry, which is discarded.
    connections.settings[alias] = connections.configure_settings(
        {
            "default": {},
            alias: {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": url.path.lstrip("/"),
                "USER": url.username,
                "PASSWORD": url.password,
                "HOST": url.hostname,
                "PORT": url.port,
            },
        }
    )[alias]
    yield alias
    connections[alias].close()
    del connections.settings[alias]


class TestPostgresBackend(BackendConformance):
    @pytest.fixture
    def alias(self, settings, postgres_database, django_db_blocker) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "postgres": {
                "BACKEND": "django_sift.backends.postgres.PostgresBackend",
                "OPTIONS": {"database": postgres_database},
            },
        }
        backends.close_all()
        with django_db_blocker.unblock():
            yield "postgres"

    def test_check_passes_on_postgres(self, backend) -> None:
        assert backend.check() == []

    def test_native_hook_edits_the_sql_request(self, search) -> None:
        def only_cabins(request: PostgresRequest) -> None:
            request.where.append(Sql("data ->> 'kind' = %s", ("cabin",)))

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]
        assert isinstance(results.raw, PostgresRequest)

    def test_values_never_reach_the_sql_text(self, search) -> None:
        index = ConformancePlaceIndex
        assert search.filter(index.kind.startswith("%")).execute().total == 0
        assert search.filter(index.kind == "x' OR '1'='1").execute().total == 0
        assert search.query("sea'); DROP TABLE x; --").execute().total == 3
