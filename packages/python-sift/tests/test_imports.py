import inspect
import subprocess
import sys

import python_sift as sift
from python_sift import exceptions

FRAMEWORK_AGNOSTIC = [
    "python_sift",
    "python_sift.indexing",
    "python_sift.testing",
    "python_sift.testing.fixtures",
    "python_sift.backends.memory",
    "python_sift.backends.esfamily.backend",
    "python_sift.backends.esfamily.compiler",
    "python_sift.backends.esfamily.mapping",
    "python_sift.backends.esfamily.results",
    "python_sift.backends.esfamily.query",
    "python_sift.backends.elasticsearch",
    "python_sift.backends.opensearch",
    "python_sift.backends.meilisearch",
    "python_sift.backends.typesense",
    "python_sift.backends.solr",
    "python_sift.backends.hosted.facets",
    "python_sift.backends.hosted.numbers",
    "python_sift.backends.hosted.text",
    "python_sift.backends.sql.base",
    "python_sift.backends.sql.connection",
    "python_sift.backends.postgres",
    "python_sift.backends.sqlite",
]


def test_framework_agnostic_modules_import_without_django():
    """python-sift must work without Django installed (see "Package layout" in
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
