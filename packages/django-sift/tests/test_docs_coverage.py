"""Every public name of django-sift's public modules is mentioned in the docs."""

import importlib
import inspect
import re
from pathlib import Path

import pytest

import django_sift
from django_sift import forms, testing, views
from django_sift.contrib import drf, filters

DOCS = Path(__file__).resolve().parents[3] / "docs" / "src" / "content" / "docs"

# Public names the docs leave out on purpose, each with the reason.
UNDOCUMENTED: dict[str, str] = {}


def classes_of(module) -> list[str]:
    """The public classes a module defines itself."""
    return [
        name
        for name, value in vars(module).items()
        if not name.startswith("_")
        and inspect.isclass(value)
        and value.__module__ == module.__name__
    ]


def docs_text() -> str:
    return "\n".join(page.read_text() for page in sorted(DOCS.rglob("*.md*")))


def mentioned(name: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text) is not None


@pytest.mark.skipif(not DOCS.is_dir(), reason="the docs aren't in this checkout")
@pytest.mark.parametrize(
    ("module", "names"),
    [
        ("django_sift", django_sift.__all__),
        ("django_sift.forms", forms.__all__),
        ("django_sift.views", classes_of(views)),
        ("django_sift.contrib.drf", drf.__all__),
        ("django_sift.contrib.filters", ["SearchFilterSet", *classes_of(filters)]),
        ("django_sift.testing", testing.__all__),
        ("django_sift.indexing", ["flush_outbox"]),
        (
            "django_sift.signals",
            ["search_performed", "result_clicked", "conversion_recorded"],
        ),
        (
            "django_sift.clients",
            ["masked_ip", "default_client", "client_key", "client_digest"],
        ),
    ],
)
def test_every_public_name_appears_in_the_docs(module, names):
    assert names
    assert all(hasattr(importlib.import_module(module), n) for n in names)
    text = docs_text()
    missing = [n for n in names if n not in UNDOCUMENTED and not mentioned(n, text)]

    assert not missing, (
        f"{module} exports names the docs don't mention: {', '.join(missing)}. "
        "Document them, or list them in UNDOCUMENTED with a reason."
    )
