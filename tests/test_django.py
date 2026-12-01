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


def test_core_imports_without_django():
    code = (
        "import sys; sys.modules['django'] = None\n"
        "import django_sift.core\n"
        "import django_sift.core.backends.memory\n"
        "import django_sift.core.indexing\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
