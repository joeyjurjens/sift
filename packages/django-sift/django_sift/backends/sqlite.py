"""SQLite search on a Django database.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"database": "default"},
        },
    }

``OPTIONS`` are those of ``python_sift.backends.sqlite.SQLiteBackend`` (``tokenize``,
``table``), with ``database`` naming the Django database instead of a URL.
See ``django_sift.backends.connection``.
"""

from django_sift.backends.connection import DjangoDatabase
from python_sift.backends import sqlite


class SQLiteBackend(DjangoDatabase, sqlite.SQLiteBackend):
    vendor = "sqlite"
    check_id = "django_sift.E020"
