import datetime as dt
from collections.abc import Iterator
from urllib.parse import urlparse

from django.db import connections, router
from django.utils import timezone

import pytest

from django_sift.contrib.analytics import popularity
from django_sift.contrib.analytics.models import DocumentPopularity, SearchResultDay
from python_sift import indexing
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.backends.sql.base import SqlRequest
from python_sift.query.nodes import Similarity
from python_sift.schema.fields import TextField, VectorField
from python_sift.schema.index import Index
from python_sift.schema.popularity import PopularityField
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


class TestPopularityOnPostgres:
    """The points query and the held scores, with analytics' tables in
    PostgreSQL."""

    INDEX = "postgres.popularity"

    @pytest.fixture
    def database(self, postgres_database, django_db_blocker) -> Iterator[str]:
        models = (SearchResultDay, DocumentPopularity)

        class ToPostgres:
            def db_for_read(self, model, **hints):
                return postgres_database if model in models else None

            db_for_write = db_for_read

        routers = router.routers
        with django_db_blocker.unblock():
            connection = connections[postgres_database]
            with connection.schema_editor() as editor:
                for model in models:
                    editor.create_model(model)
            router.routers = [ToPostgres()]
            try:
                yield postgres_database
            finally:
                router.routers = routers
                with connection.schema_editor() as editor:
                    for model in models:
                        editor.delete_model(model)

    def count(self, document: str, weight: float, back: int = 0, kind: str = ""):
        SearchResultDay.objects.create(
            index_name=self.INDEX,
            document_id=document,
            day=timezone.localdate() - dt.timedelta(days=back),
            kind=kind,
            count=round(weight),
            weight=weight,
        )

    def test_points_scores_and_refresh(self, database, settings):
        settings.SEARCH_ANALYTICS = {"popularity_weights": {"save": 0.5}}
        items = {str(n): {"id": n, "title": "Lamp"} for n in range(1, 6)}

        class Items(Index):
            title = TextField()
            popularity = PopularityField()

            class Meta:
                name = self.INDEX

            @classmethod
            def load_objects(cls, ids):
                return [items[doc_id] for doc_id in ids if doc_id in items]

        self.count("1", 40)
        self.count("1", 40, back=30)
        self.count("2", 40, kind="purchase")
        self.count("3", 40, kind="save")
        self.count("4", 40, back=60)
        self.count("4", 1000, back=200)
        points = popularity._with_points(self.INDEX)
        assert dict(points.values_list("document_id", "points")) == pytest.approx(
            {"1": 60, "2": 400, "3": 20, "4": 10}
        )
        indexing.rebuild(Items, list(items.values()))
        top = popularity.top_documents(Items, limit=2)
        assert [(d.document_id, d.clicks, d.conversions) for d in top] == [
            ("2", 0, {"purchase": 40}),
            ("1", 80, {}),
        ]
        assert popularity.refresh(Items) == 4
        found = Items.search("lamp").execute()
        assert [hit.id for hit in found] == ["2", "1", "3", "4", "5"]
        assert popularity.refresh(Items) == 0, "nothing changed"
        self.count("5", 400)
        self.count("5", 400, kind="purchase")
        assert popularity.refresh(Items) >= 1
        before = popularity.scores(Items, ["1", "5"])
        assert before["5"] == 1
        self.count("1", 400, back=1)
        assert popularity.refresh(Items) >= 1
        assert popularity.scores(Items, ["1"])["1"] > before["1"], "held, then updated"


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
