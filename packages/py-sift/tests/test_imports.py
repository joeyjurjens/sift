import inspect
import subprocess
import sys

import py_sift as sift
from py_sift import exceptions

FRAMEWORK_AGNOSTIC = [
    "py_sift",
    "py_sift.indexing",
    "py_sift.testing",
    "py_sift.testing.fixtures",
    "py_sift.backends.memory",
    "py_sift.backends.esfamily.backend",
    "py_sift.backends.esfamily.compiler",
    "py_sift.backends.esfamily.mapping",
    "py_sift.backends.esfamily.results",
    "py_sift.backends.esfamily.query",
    "py_sift.backends.elasticsearch",
    "py_sift.backends.opensearch",
    "py_sift.backends.meilisearch",
    "py_sift.backends.typesense",
    "py_sift.backends.solr",
    "py_sift.backends.hosted.facets",
    "py_sift.backends.hosted.numbers",
    "py_sift.backends.hosted.text",
    "py_sift.backends.sql.base",
    "py_sift.backends.sql.connection",
    "py_sift.backends.postgres",
    "py_sift.backends.sqlite",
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
