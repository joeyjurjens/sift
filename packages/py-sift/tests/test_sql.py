"""The SQL backends on plain SQLAlchemy engines, as Flask or FastAPI use them."""

from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from sift.backends.base.handler import backends
from sift.backends.postgres import PostgresBackend
from sift.backends.sql.base import SqlRequest
from sift.exceptions import ConfigurationError
from sift.testing import PLACES, BackendConformance, ConformancePlaceIndex


class TestSQLiteEngine(BackendConformance):
    @pytest.fixture
    def alias(self, search_backends: dict[str, Any]) -> Iterator[str]:
        # One shared in-memory database for the whole test.
        engine = sa.create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        search_backends["sql"] = {
            "BACKEND": "sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"engine": engine},
        }
        backends.close_all()
        yield "sql"
        engine.dispose()

    def test_native_hook_adds_sqlalchemy_conditions(self, search) -> None:
        def only_cabins(request: SqlRequest) -> None:
            kind = sa.func.json_extract(request.table.c.data, "$.kind")
            request.where.append(kind == "cabin")

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_values_never_reach_the_sql_text(self, search) -> None:
        index = ConformancePlaceIndex
        assert search.filter(index.kind.startswith("%")).execute().total == 0
        assert search.filter(index.kind == "x' OR '1'='1").execute().total == 0
        assert search.query('sea" OR "cabin').execute().total == 4

    def test_request_shows_the_sql(self, backend, search) -> None:
        request = backend.request(ConformancePlaceIndex, search.query("sea").spec)
        assert "MATCH" in request["sql"]


@pytest.mark.containers
class TestPostgresEngine(BackendConformance):
    @pytest.fixture
    def alias(
        self, search_backends: dict[str, Any], postgres_url: str
    ) -> Iterator[str]:
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        search_backends["sql"] = {
            "BACKEND": "sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": url,
                "fuzzy": True,
                "vectors": True,
                "table": "sift_engine",
            },
        }
        backends.close_all()
        yield "sql"

    def test_ranking_and_vector_index_options(
        self, search_backends: dict[str, Any], postgres_url: str
    ) -> None:
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        search_backends["tuned"] = {
            "BACKEND": "sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": url,
                "vectors": True,
                "table": "sift_tuned",
                "rank_normalization": 1,
                "vector_index": {"m": 8, "ef_construction": 32, "ef_search": 80},
            },
        }
        backends.close_all()
        backend = backends["tuned"]
        assert isinstance(backend, PostgresBackend)
        index = ConformancePlaceIndex
        backend.setup(index)
        backend.upsert(index, [index.prepare(place) for place in PLACES]).wait()
        definitions = [
            row[0]
            for row in backend.run(
                sa.text(
                    "SELECT indexdef FROM pg_indexes WHERE tablename = 'sift_tuned'"
                )
            )
        ]
        assert any("m='8'" in d and "ef_construction='32'" in d for d in definitions)
        tuned = index.search().using("tuned")
        assert sorted(hit.id for hit in tuned.query("sea").execute()) == ["1", "2", "4"]
        nearest = tuned.query(index.embedding.nearest((0, 1, 0), k=1)).execute()
        assert [hit.id for hit in nearest] == ["3"]

    def test_native_hook_adds_sqlalchemy_conditions(self, search) -> None:
        def only_cabins(request: SqlRequest) -> None:
            request.where.append(request.table.c.data["kind"].astext == "cabin")

        assert [hit.id for hit in search.native(only_cabins).execute()] == ["3"]

    def test_values_never_reach_the_sql_text(self, search) -> None:
        index = ConformancePlaceIndex
        assert search.filter(index.kind.startswith("%")).execute().total == 0
        assert search.filter(index.kind == "x' OR '1'='1").execute().total == 0
        assert search.query("sea'); DROP TABLE x; --").execute().total == 3


def test_wrong_database_is_refused(search_backends: dict[str, Any]) -> None:
    search_backends["sql"] = {
        "BACKEND": "sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": "sqlite://"},
    }
    with pytest.raises(ConfigurationError, match="postgresql"):
        backends["sql"].setup(ConformancePlaceIndex)


@pytest.mark.containers
def test_postgres_analyze_shows_stemming_and_stopwords(search_backends, postgres_url):
    url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
    search_backends["pg"] = {
        "BACKEND": "sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": url, "table": "sift_engine"},
    }
    backends.close_all()
    tokens = backends["pg"].analyze(
        ConformancePlaceIndex, "title", "The running cottages"
    )
    assert tokens == ["run", "cottag"]


class TestPostgresAsyncEngine(BackendConformance):
    """The shared suite again, with aexecute() on an async engine (psycopg)."""

    @pytest.fixture
    def alias(
        self, search_backends: dict[str, Any], postgres_url: str
    ) -> Iterator[str]:
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        search_backends["sql"] = {
            "BACKEND": "sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": url,
                "async_url": url,
                "fuzzy": True,
                "vectors": True,
                "table": "sift_engine",
            },
        }
        backends.close_all()
        yield "sql"

    def test_async_searches_use_the_async_engine(self, backend, search) -> None:
        import asyncio

        from sift.backends.sql.connection import EngineConnection

        connection = backend.connection
        assert isinstance(connection, EngineConnection)
        used = []
        run_async = connection.run_async

        async def spy(work):
            used.append(True)
            return await run_async(work)

        connection.run_async = spy
        results = asyncio.run(search.query("cabin").aexecute())
        assert [hit.id for hit in results] == ["3"]
        assert used == [True]
