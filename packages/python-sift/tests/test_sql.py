"""The SQL backends on plain SQLAlchemy engines, as Flask or FastAPI use them."""

import datetime as dt
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from python_sift.backends.base.handler import backends
from python_sift.backends.postgres import PostgresBackend
from python_sift.backends.sql.base import SqlRequest
from python_sift.exceptions import ConfigurationError
from python_sift.query.nodes import Match, Operator, Similarity
from python_sift.query.ranking import Boost
from python_sift.schema.fields import IntegerField, KeywordField, VectorField
from python_sift.schema.index import Index
from python_sift.testing import (
    PLACES,
    BackendConformance,
    ConformanceDutchIndex,
    ConformancePlaceIndex,
)


class TestSQLiteEngine(BackendConformance):
    @pytest.fixture
    def alias(self, search_backends: dict[str, Any]) -> Iterator[str]:
        # One shared in-memory database for the whole test.
        engine = sa.create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        search_backends["sql"] = {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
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

    @pytest.mark.usefixtures("changes_places")
    def test_every_word_of_a_long_query_must_match(self, backend, search) -> None:
        """Past SQLite's 64 joins, and its 500 selects to a compound one."""
        index = ConformancePlaceIndex
        words = [f"word{n}" for n in range(600)]
        wordy = {**PLACES[0], "id": "wordy", "title": " ".join(words[:300])}
        wordy["body"] = " ".join(words[300:])
        backend.upsert(index, [index.prepare(wordy)]).wait()
        for count in (80, 600):
            text = " ".join(words[:count])
            every = Match(text, operator=Operator.AND)
            assert [hit.id for hit in search.query(every).execute()] == ["wordy"]
            missing = Match(f"{text} absent", operator=Operator.AND)
            assert search.query(missing).execute().total == 0
        highlighted = search.query(Match("word1 word400", operator=Operator.AND))
        hit = highlighted.highlight(index.title, index.body).execute().hits[0]
        assert hit.highlights


def test_a_rebuild_on_a_fresh_database_creates_the_tables(
    search_backends: dict[str, Any],
) -> None:
    """``start_rebuild`` promises callers needn't run ``setup()`` first."""
    search_backends["fresh"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"engine": sa.create_engine("sqlite://", poolclass=StaticPool)},
    }
    backends.close_all()
    index = ConformancePlaceIndex
    rebuild = backends["fresh"].start_rebuild(index)
    rebuild.upsert([index.prepare(PLACES[0])]).wait()
    rebuild.promote()
    assert index.search().using("fresh").execute().total == 1


@pytest.mark.containers
class TestPostgresEngine(BackendConformance):
    @pytest.fixture
    def alias(
        self, search_backends: dict[str, Any], postgres_url: str
    ) -> Iterator[str]:
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        search_backends["sql"] = {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": url,
                "fuzzy": True,
                "vectors": True,
                "table": "sift_engine",
            },
        }
        backends.close_all()
        yield "sql"

    def test_facet_values_on_an_autocommit_engine(
        self, search, search_backends, postgres_url
    ):
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        engine = sa.create_engine(url, isolation_level="AUTOCOMMIT")
        search_backends["autocommit"] = {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {"engine": engine, "table": "sift_engine", "vectors": True},
        }
        try:
            values = search.using("autocommit").facet_values(
                ConformancePlaceIndex.kind, "ap"
            )
            assert [(b.value, b.count) for b in values] == [("apartment", 2)]
        finally:
            engine.dispose()

    def test_missing_vectors_match_negated_exists(self, backend, loaded):
        class Images(Index):
            embedding = VectorField(dims=3, null=True, filterable=True)

            class Meta:
                name = "sift_missing_embedding"

        search = loaded.ensure(
            backend,
            Images,
            [{"id": 1, "embedding": None}, {"id": 2, "embedding": (1, 0, 0)}],
        )
        assert [
            hit.id for hit in search.filter(~Images.embedding.exists()).execute()
        ] == ["1"]

    def test_ranking_and_vector_index_options(
        self, search_backends: dict[str, Any], postgres_url: str
    ) -> None:
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        search_backends["tuned"] = {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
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

    def test_text_in_chosen_fields_is_narrowed_by_the_indexed_vector(
        self, backend, search
    ) -> None:
        title = ConformancePlaceIndex.title
        request = backend.request(
            ConformancePlaceIndex, search.query("sea", fields=[title]).spec
        )
        assert "sift_engine.search @@" in request["sql"]


def test_wrong_database_is_refused(search_backends: dict[str, Any]) -> None:
    search_backends["sql"] = {
        "BACKEND": "python_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": "sqlite://"},
    }
    with pytest.raises(ConfigurationError, match="postgresql"):
        backends["sql"].setup(ConformancePlaceIndex)


@pytest.mark.containers
def test_postgres_analyze_shows_stemming_and_stopwords(search_backends, postgres_url):
    url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
    search_backends["pg"] = {
        "BACKEND": "python_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": url, "table": "sift_engine"},
    }
    backends.close_all()
    tokens = backends["pg"].analyze(
        ConformancePlaceIndex, "title", "The running cottages"
    )
    assert tokens == ["run", "cottag"]


@pytest.fixture
def postgres(search_backends: dict[str, Any], postgres_url: str) -> PostgresBackend:
    url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
    search_backends["pg"] = {
        "BACKEND": "python_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": url, "vectors": True, "table": "sift_engine_checks"},
    }
    backends.close_all()
    backend = backends["pg"]
    assert isinstance(backend, PostgresBackend)
    return backend


@pytest.mark.containers
def test_postgres_analyze_uses_the_field_language(postgres: PostgresBackend) -> None:
    # Dutch stemming makes "fiets" of "fietsen"; English leaves it.
    assert postgres.analyze(ConformanceDutchIndex, "text", "fietsen") == ["fiets"]


@pytest.mark.containers
def test_postgres_date_boosts_ignore_the_session_time_zone(
    postgres: PostgresBackend,
) -> None:
    index = ConformancePlaceIndex
    postgres.setup(index)
    postgres.upsert(index, [index.prepare(place) for place in PLACES]).wait()
    boost = Boost("listed", 1.0, half_life=30 * 86400.0)
    expected = boost.factor(dt.date(2026, 1, 5))
    table = postgres.table
    with postgres.connection.atomic():
        postgres.run(sa.text("SET LOCAL TIME ZONE 'Pacific/Kiritimati'"))
        [(factor,)] = postgres.run(
            sa.select(postgres.boost_factor(index, boost)).where(
                table.c.index_name == index._meta.name, table.c.doc_id == "1"
            )
        )
    assert factor == pytest.approx(expected, rel=1e-3, abs=0)


@pytest.mark.containers
def test_postgres_replaces_indexes_of_changed_fields(
    postgres: PostgresBackend,
) -> None:
    def field_indexes() -> set[str]:
        prefix = postgres._index_prefix(ConformancePlaceIndex)
        rows = postgres.run(
            sa.text(
                "SELECT indexname FROM pg_indexes WHERE tablename = 'sift_engine_checks'"
            )
        )
        return {name for (name,) in rows if name.startswith(prefix)}

    class Before(Index):
        rating = IntegerField(sortable=True)
        embedding = VectorField(dims=3)

        class Meta:
            name = ConformancePlaceIndex._meta.name

    class After(Index):
        rating = KeywordField(sortable=True)
        embedding = VectorField(dims=3, similarity=Similarity.L2)

        class Meta:
            name = ConformancePlaceIndex._meta.name

    postgres.setup(Before)
    before = field_indexes()
    assert len(before) == 2
    postgres.setup(After)
    after = field_indexes()
    assert len(after) == 2
    assert not before & after
    postgres.setup(After)
    assert field_indexes() == after


class TestPostgresAsyncEngine(BackendConformance):
    """The shared suite again, with aexecute() on an async engine (psycopg)
    and typos counted instead of compared by pg_trgm."""

    @pytest.fixture
    def alias(
        self, search_backends: dict[str, Any], postgres_url: str
    ) -> Iterator[str]:
        url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
        search_backends["sql"] = {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": url,
                "async_url": url,
                "table": "sift_engine_async",
            },
        }
        backends.close_all()
        yield "sql"

    def test_async_searches_use_the_async_engine(self, backend, search) -> None:
        from python_sift.backends.sql.connection import EngineConnection
        from python_sift.testing.base import run_async

        connection = backend.connection
        assert isinstance(connection, EngineConnection)
        used = []
        original = connection.run_async

        async def spy(work):
            used.append(True)
            return await original(work)

        connection.run_async = spy
        results = run_async(backend, search.query("cabin").aexecute())
        assert [hit.id for hit in results] == ["3"]
        assert used == [True]
