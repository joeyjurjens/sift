from collections.abc import Iterator
from urllib.parse import urlparse

from django.db import connections

import pytest

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.backends.sql.base import SqlRequest
from python_sift.query.nodes import Similarity
from python_sift.schema.fields import VectorField
from python_sift.schema.index import Index
from python_sift.testing import BackendConformance, ConformancePlaceIndex
from python_sift.testing.vectors import VectorConformance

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


class TestPostgresWithoutPgvector(VectorConformance):
    @pytest.fixture
    def alias(self, settings, postgres_database, django_db_blocker) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "plain": {
                "BACKEND": "django_sift.backends.postgres.PostgresBackend",
                "OPTIONS": {"database": postgres_database, "table": "sift_plain"},
            },
        }
        backends.close_all()
        with django_db_blocker.unblock():
            yield "plain"

    @pytest.mark.parametrize(
        ("metric", "expected"),
        [
            (Similarity.COSINE, [0.8, 0.5, 0.0]),
            (Similarity.DOT_PRODUCT, [2.0, 0.5, 0.0]),
            (Similarity.L2, [1 / 2, 1 / 5, 1 / 21]),
        ],
    )
    def test_exact_scores_skip_missing_vectors(self, backend, metric, expected):
        class Points(Index):
            point = VectorField(dims=2, similarity=metric, null=True)

            class Meta:
                name = "sift_plain_points"

        assert backend.features.support(Feature.VECTOR_NEAREST) is Support.EMULATED
        backend.setup(Points)
        backend.upsert(
            Points,
            Points.prepare_many(
                [
                    {"id": 1, "point": (3, 4)},
                    {"id": 2, "point": (0, 0)},
                    {"id": 3, "point": (-1, 0)},
                    {"id": 4, "point": None},
                ]
            ),
        ).wait()
        query = Points.search(Points.point.nearest((1, 0))).using(backend.alias)
        result = query.execute()
        assert result.total == 3
        assert [hit.score for hit in result] == pytest.approx(expected)


class TestPostgresBackend(BackendConformance):
    @pytest.fixture
    def alias(self, settings, postgres_database, django_db_blocker) -> Iterator[str]:
        settings.SEARCH_BACKENDS = {
            **settings.SEARCH_BACKENDS,
            "postgres": {
                "BACKEND": "django_sift.backends.postgres.PostgresBackend",
                "OPTIONS": {
                    "database": postgres_database,
                    "fuzzy": True,
                    "vectors": True,
                },
            },
        }
        backends.close_all()
        with django_db_blocker.unblock():
            yield "postgres"

    def test_check_passes_on_postgres(self, backend) -> None:
        assert backend.check() == []

    def test_native_hook_edits_the_sql_request(self, search) -> None:
        def only_cabins(request: SqlRequest) -> None:
            request.where.append(request.table.c.data["kind"].astext == "cabin")

        results = search.native(only_cabins).execute()
        assert [hit.id for hit in results] == ["3"]
        assert isinstance(results.raw, SqlRequest)

    def test_values_never_reach_the_sql_text(self, search) -> None:
        index = ConformancePlaceIndex
        assert search.filter(index.kind.startswith("%")).execute().total == 0
        assert search.filter(index.kind == "x' OR '1'='1").execute().total == 0
        assert search.query("sea'); DROP TABLE x; --").execute().total == 3

    def test_setup_creates_expression_indexes(self, backend) -> None:
        with connections[backend.database].cursor() as cursor:
            cursor.execute(
                "SELECT indexdef FROM pg_indexes WHERE tablename = %s",
                (backend.table_name,),
            )
            definitions = " ".join(row[0] for row in cursor.fetchall())
        assert "(data ->> 'price'::text))::numeric" in definitions
        assert "data ->> 'listed'::text" in definitions
        assert "(data ->> 'amenities'" not in definitions

    def test_range_filters_can_use_the_expression_index(self, backend, search) -> None:
        index = ConformancePlaceIndex
        sql = "EXPLAIN SELECT doc_id FROM sift_documents WHERE index_name = %s AND ((data ->> 'price'))::numeric >= 100"
        with connections[backend.database].cursor() as cursor:
            cursor.execute("SET enable_seqscan = off")
            cursor.execute(sql, (index._meta.name,))
            plan = " ".join(row[0] for row in cursor.fetchall())
            cursor.execute("RESET enable_seqscan")
        assert "Index" in plan

    def test_filtered_vector_searches_scan_iteratively(self, backend, search) -> None:
        from django.test.utils import CaptureQueriesContext

        index = ConformancePlaceIndex
        nearest = search.query(index.embedding.nearest((1, 0, 0), k=2))
        with CaptureQueriesContext(connections[backend.database]) as queries:
            assert [
                hit.id for hit in nearest.filter(index.kind == "apartment").execute()
            ] == ["4", "2"]
        assert any("hnsw.iterative_scan" in query["sql"] for query in queries)
