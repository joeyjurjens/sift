import subprocess
import sys

from django.core import checks

import pytest

import django_sift as sift
from django_sift.core import indexing
from tests.testapp.models import Article
from tests.testapp.search import ArticleIndex


def test_search_modules_are_autodiscovered():
    assert sift.registry.get("testapp.article") is ArticleIndex
    assert ArticleIndex._meta.description == "Articles from the test app"


def test_backend_checks_pass():
    assert checks.run_checks(tags=["search"]) == []


@pytest.mark.django_db
def test_index_and_load_model_objects():
    first = Article.objects.create(
        title="Django search", category="dev", tags="python,django"
    )
    second = Article.objects.create(
        title="Search engines", category="dev", tags="search"
    )
    Article.objects.create(title="Cooking", category="food")
    indexing.update(ArticleIndex)

    results = (
        ArticleIndex.search("search")
        .filter(ArticleIndex.category == "dev")
        .facet(ArticleIndex.tags.terms())
        .execute()
    )
    assert results.total == 2
    assert set(results.objects()) == {first, second}
    tags = {b.value: b.count for b in results.facets[ArticleIndex.tags].buckets}
    assert tags == {"python": 1, "django": 1, "search": 1}


FRAMEWORK_AGNOSTIC = [
    "django_sift.core",
    "django_sift.core.indexing",
    "django_sift.core.testing",
    "django_sift.backends.memory",
    "django_sift.backends.esfamily.base",
    "django_sift.backends.esfamily.query",
    "django_sift.backends.elasticsearch",
    "django_sift.backends.opensearch",
    "django_sift.backends.meilisearch",
    "django_sift.backends.typesense",
    "django_sift.backends.hosted",
]


def test_framework_agnostic_modules_import_without_django():
    """The core and the engine backends must not need Django (see docs/plan.md)."""
    code = "import sys; sys.modules['django'] = None\n" + "".join(
        f"import {module}\n" for module in FRAMEWORK_AGNOSTIC
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.django_db(transaction=True)
def test_async_search_and_object_loading():
    import asyncio

    first = Article.objects.create(title="Django search", category="dev")
    second = Article.objects.create(title="Search engines", category="dev")
    indexing.update(ArticleIndex)

    async def run():
        results = await ArticleIndex.search("search").aexecute()
        return await results.aobjects()

    assert set(asyncio.run(run())) == {first, second}


@pytest.mark.django_db
def test_results_to_json():
    Article.objects.create(title="Django search", category="dev", tags="python,django")
    indexing.update(ArticleIndex)
    data = (
        ArticleIndex.search("django")
        .facet(ArticleIndex.tags.terms())
        .highlight(ArticleIndex.title)
        .execute()
        .to_json()
    )
    assert data["total"] == 1 and data["num_pages"] == 1
    hit = data["hits"][0]
    assert hit["document"]["tags"] == ["python", "django"]
    assert hit["highlights"]["title"] == ["<mark>Django</mark> search"]
    assert {"value": "python", "count": 1, "selected": False} in data["facets"]["tags"]


def test_search_backends_handler_is_not_shadowed_by_the_backends_package():
    import django_sift.backends.memory  # noqa: F401 - makes the package an attribute
    from django_sift.core.backends.handler import BackendHandler

    assert isinstance(sift.search_backends, BackendHandler)
