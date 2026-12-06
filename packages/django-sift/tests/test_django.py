from django.core import checks

import pytest

import django_sift as sift
from sift import indexing
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex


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
    import sift.backends.memory  # noqa: F401 - makes the package an attribute
    from sift.backends.handler import BackendHandler

    assert isinstance(sift.search_backends, BackendHandler)


@pytest.mark.django_db
def test_a_search_can_start_from_a_queryset(settings):
    from django_sift.querysets import Untranslatable
    from sift import indexing
    from tests.testapp.models import Article
    from tests.testapp.sift import ArticleIndex

    settings.SEARCH_INDEXING = {"mode": "off"}
    for title, category, views in [
        ("Django search", "dev", 500),
        ("Search engines", "dev", 50),
        ("Search for food", "food", 150),
    ]:
        Article.objects.create(title=title, category=category, views=views)
    indexing.rebuild(ArticleIndex)
    search = ArticleIndex.search_in(
        Article.objects.filter(category="dev").order_by("-views")
    )
    assert [hit.doc.title for hit in search.execute()] == [
        "Django search",
        "Search engines",
    ]
    # The same typed API from there.
    popular = search.query("search").filter(ArticleIndex.views > 100).execute()
    assert [hit.doc.title for hit in popular] == ["Django search"]
    some = Article.objects.filter(pk__in=[a.pk for a in Article.objects.all()[:1]])
    assert ArticleIndex.search_in(some).execute().total == 1, "by document id"
    with pytest.raises(Untranslatable, match="'icontains' lookup"):
        ArticleIndex.search_in(Article.objects.filter(category__icontains="DEV"))
    with pytest.raises(Untranslatable, match="across a join"):
        ArticleIndex.search_in(Article.objects.filter(author__name="x"))
    indexing.clear(ArticleIndex)
