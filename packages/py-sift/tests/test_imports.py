import inspect
import subprocess
import sys

import sift
from sift import exceptions

FRAMEWORK_AGNOSTIC = [
    "sift",
    "sift.indexing",
    "sift.testing",
    "sift.testing.fixtures",
    "sift.backends.memory",
    "sift.backends.esfamily.backend",
    "sift.backends.esfamily.compiler",
    "sift.backends.esfamily.mapping",
    "sift.backends.esfamily.results",
    "sift.backends.esfamily.query",
    "sift.backends.elasticsearch",
    "sift.backends.opensearch",
    "sift.backends.meilisearch",
    "sift.backends.typesense",
    "sift.backends.solr",
    "sift.backends.hosted.facets",
    "sift.backends.hosted.numbers",
    "sift.backends.hosted.text",
    "sift.backends.sql.base",
    "sift.backends.sql.connection",
    "sift.backends.postgres",
    "sift.backends.sqlite",
]


def test_framework_agnostic_modules_import_without_django():
    """py-sift must work without Django installed (see "Package layout" in
    docs/src/content/docs/contributing.md)."""
    code = "import sys; sys.modules['django'] = None\n" + "".join(
        f"import {module}\n" for module in FRAMEWORK_AGNOSTIC
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_every_sift_error_is_exported_from_sift():
    errors = {
        name
        for name, value in vars(exceptions).items()
        if inspect.isclass(value) and issubclass(value, exceptions.SiftError)
    }
    assert errors <= set(sift.__all__)


def test_sift_exports_are_sorted():
    assert sift.__all__ == sorted(sift.__all__)
