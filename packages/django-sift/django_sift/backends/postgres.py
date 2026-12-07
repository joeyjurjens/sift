"""PostgreSQL search on a Django database.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "django_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {"database": "default", "config": "english"},
        },
    }

``OPTIONS`` are those of ``python_sift.backends.postgres.PostgresBackend`` (``config``,
``fuzzy``, ``vectors``, ``table``), with ``database`` naming the Django
database instead of a URL. See ``django_sift.backends.connection``.
"""

from django_sift.backends.connection import DjangoDatabase
from python_sift.backends import postgres


class PostgresBackend(DjangoDatabase, postgres.PostgresBackend):
    vendor = "postgresql"
    check_id = "django_sift.E010"
