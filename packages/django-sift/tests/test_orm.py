import pytest
from sqlalchemy.dialects import postgresql

import django_sift as sift
from django_sift.orm import InQueryset, as_text
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.exceptions import UnsupportedFeature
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


def test_queryset_values_stay_bound_parameters(search):
    tricky = Article.objects.filter(title="x' OR '1'='1")
    assert search.filter(sift.in_queryset(tricky)).execute().total == 0
    percent = Article.objects.filter(title__startswith="100%")
    assert titles(search.filter(sift.in_queryset(percent)).execute()) == [
        "100% gardening"
    ]


@pytest.fixture
def engine(settings, db):
    """The memory backend: a search engine, which can't run SQL."""
    settings.SEARCH_INDEXING = {"mode": "off"}
    Article.objects.create(title="Django search", category="dev", views=500)
    Article.objects.create(title="Search engines", category="dev", views=50)
    Article.objects.create(title="Search for food", category="food", views=150)
    indexing.rebuild(ArticleIndex)
    yield ArticleIndex.search()
    indexing.clear(ArticleIndex)


def test_search_engines_filter_on_the_querysets_ids(engine):
    # Any queryset: a join, a case-insensitive match; the database runs it.
    dev = sift.in_queryset(Article.objects.filter(category__iexact="DEV"))
    found = engine.query("search").filter(dev).execute()
    assert titles(found) == ["Django search", "Search engines"]
    assert titles(engine.exclude(dev).execute()) == ["Search for food"]
    popular = engine.filter(dev, ArticleIndex.views > 100).execute()
    assert titles(popular) == ["Django search"], "with the typed API"


def test_it_reads_the_database_for_each_search(engine):
    dev = sift.in_queryset(Article.objects.filter(category="dev"))
    assert engine.filter(dev).execute().total == 2
    Article.objects.filter(title="Search engines").update(category="food")
    assert engine.filter(dev).execute().total == 1, "not served from a cache"
    with_text = ArticleIndex.search().without_rewrites().filter(dev)
    assert with_text.execute().total == 1, "resolved without rewriters too"


def test_too_large_a_queryset_says_what_to_do(engine, settings):
    from django_sift.orm import TooManyObjects

    settings.SEARCH_QUERYSET_LIMIT = 2
    everything = sift.in_queryset(Article.objects.all())
    with pytest.raises(TooManyObjects, match="Filter on a field the index stores"):
        engine.filter(everything).execute()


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
    ((name, value),) = compiled.params.items()
    assert f"%({name})s" in sql
    assert value == "tv"


def test_each_queryset_keeps_its_own_values(search):
    dev = sift.in_queryset(Article.objects.filter(category="dev"))
    popular = sift.in_queryset(Article.objects.filter(views__gte=100))
    assert titles(search.filter(dev, popular).execute()) == ["Django search"]
    food = sift.in_queryset(Article.objects.filter(category="food"))
    ranked = search.filter(popular).boost_if(food, factor=3).execute()
    assert [hit.doc.title for hit in ranked] == ["Search for food", "Django search"]


def test_search_engines_boost_by_the_querysets_ids(engine):
    food = sift.in_queryset(Article.objects.filter(category="food"))
    found = engine.query("search").boost_if(food, factor=3).execute()
    assert found.hits[0].doc.title == "Search for food"
    assert found.total == 3
    Article.objects.filter(title="Search engines").update(category="food")
    Article.objects.filter(title="Search for food").update(category="dev")
    again = engine.query("search").boost_if(food, factor=3).execute()
    assert again.hits[0].doc.title == "Search engines", "not served from a cache"
