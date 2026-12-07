import importlib

from django.core import checks

import pytest

import django_sift as sift
from python_sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex


def test_search_modules_are_autodiscovered():
    assert sift.registry.get("testapp.article") is ArticleIndex
    assert ArticleIndex._meta.description == "Articles from the test app"


def test_the_test_projects_backend_checks_pass():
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
def test_results_convert_to_json_with_facets_and_highlights():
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
    import python_sift.backends.memory  # noqa: F401 - makes the package an attribute
    from python_sift.backends.base.handler import BackendHandler

    assert isinstance(sift.search_backends, BackendHandler)


def test_the_alias_reaches_sift_modules_django_sift_does_not_have():
    core = importlib.import_module("python_sift")
    assert sift.schema is core.schema
    assert sift.query is core.query
    assert sift.text is core.text
    assert sift.exceptions is core.exceptions


def test_the_alias_gives_django_sifts_own_module_where_names_collide():
    assert sift.indexing is importlib.import_module("django_sift.indexing")
    assert sift.configuration is importlib.import_module("django_sift.configuration")


@pytest.mark.parametrize("name", ["backends", "checks", "configuration", "indexing"])
def test_django_sifts_same_named_modules_offer_everything_the_core_ones_do(name):
    core = importlib.import_module(f"python_sift.{name}")
    django = getattr(sift, name)
    assert core.__all__
    for public in core.__all__:
        assert getattr(django, public) is getattr(core, public), public


def test_the_alias_reaches_the_engines_through_backends():
    from python_sift.backends.memory import MemoryBackend

    assert sift.backends.memory.MemoryBackend is MemoryBackend
    assert sift.backends.postgres is importlib.import_module(
        "django_sift.backends.postgres"
    )


def test_the_alias_raises_attribute_error_for_unknown_names():
    with pytest.raises(AttributeError):
        sift.nothing_here  # noqa: B018


@pytest.mark.django_db
def test_indexing_a_queryset_streams_it_in_batches(settings):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from tests.testapp.models import Topic

    settings.SEARCH_INDEXING = {"mode": "off"}
    topic = Topic.objects.create(name="search")
    for number in range(25):
        Article.objects.create(title=f"Article {number}", category="dev")
    topic.article_set.set(Article.objects.all())  # ty: ignore[missing-attribute] - Django's reverse accessor
    queryset = ArticleIndex.get_queryset()
    sizes: list[int] = []
    with CaptureQueriesContext(connection) as queries:
        indexing.update(ArticleIndex, queryset, batch_size=10, progress=sizes.append)
    assert queryset._result_cache is None, "the queryset isn't loaded whole"
    assert sizes == [10, 10, 5]
    prefetches = [q for q in queries if "testapp_article_topics" in q["sql"]]
    assert len(prefetches) == 3, "topics are prefetched per batch"
    found = ArticleIndex.search().filter(topics="search").execute().total
    assert found == 25


@pytest.mark.django_db
def test_an_evaluated_queryset_is_indexed_without_querying_again(settings):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Alpha", category="dev")
    queryset = Article.objects.all()
    list(queryset)
    with CaptureQueriesContext(connection) as queries:
        indexing.update(ArticleIndex, queryset)
    assert [q for q in queries if 'FROM "testapp_article" ' in q["sql"]] == []
