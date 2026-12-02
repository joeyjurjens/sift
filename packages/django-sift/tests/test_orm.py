import pytest
from sqlalchemy.dialects import postgresql

import django_sift as sift
from django_sift.orm import InQueryset, as_text
from sift import indexing
from sift.backends.handler import backends
from sift.exceptions import UnsupportedFeature
from tests.testapp.models import Article
from tests.testapp.sift import ArticleIndex


@pytest.fixture
def search(settings, db):
    settings.SEARCH_INDEXING = {"mode": "off"}
    settings.SEARCH_BACKENDS = {
        **settings.SEARCH_BACKENDS,
        "sqlite": {"BACKEND": "django_sift.backends.sqlite.SQLiteBackend"},
    }
    backends.close_all()
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    Article.objects.create(title="100% gardening", category="home", views=10)
    indexing.update(ArticleIndex, using=["sqlite"])
    return ArticleIndex.search().using("sqlite")


def titles(results):
    return sorted(hit.doc.title for hit in results)


def test_queryset_narrows_hits_totals_and_facets(search):
    mine = sift.in_queryset(Article.objects.filter(views__gte=100))
    results = search.filter(mine).facet(ArticleIndex.category.terms()).execute()
    assert titles(results) == ["Django search", "Search for food"]
    assert results.total == 2
    counts = {b.value: b.count for b in results.facets[ArticleIndex.category].buckets}
    assert counts == {"dev": 1, "food": 1}


def test_combines_with_text_and_other_filters(search):
    dev = sift.in_queryset(Article.objects.filter(category="dev"))
    found = search.query("engines").filter(dev, ArticleIndex.views < 100).execute()
    assert titles(found) == ["Search engines"]
    assert titles(search.exclude(dev).execute()) == [
        "100% gardening",
        "Search for food",
    ]


def test_values_stay_bound(search):
    tricky = Article.objects.filter(title="x' OR '1'='1")
    assert search.filter(sift.in_queryset(tricky)).execute().total == 0
    percent = Article.objects.filter(title__startswith="100%")
    assert titles(search.filter(sift.in_queryset(percent)).execute()) == [
        "100% gardening"
    ]


def test_other_backends_refuse_it(search):
    dev = sift.in_queryset(Article.objects.filter(category="dev"))
    with pytest.raises(UnsupportedFeature):
        ArticleIndex.search().filter(dev).execute()  # the memory backend


def test_the_queryset_must_be_on_the_search_database(search):
    elsewhere = InQueryset('SELECT "id" AS sift_id FROM article', (), "elsewhere")
    with pytest.raises(UnsupportedFeature, match="elsewhere"):
        search.filter(elsewhere).execute()


def test_postgresql_casts_and_percent_signs_survive():
    node = InQueryset(
        'SELECT ("id")::text AS "sift_id" FROM "a" WHERE "t" = %s AND "u" LIKE \'%%x\'',
        ("tv",),
        "default",
    )
    compiled = as_text(node).compile(dialect=postgresql.psycopg.dialect())
    sql = str(compiled)
    assert '("id")::text' in sql
    assert "%(sift_qs_0)s" in sql
    assert compiled.params == {"sift_qs_0": "tv"}
