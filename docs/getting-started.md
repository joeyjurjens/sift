# Getting started

Pick your track: [with Django](#with-django) or [without Django](#without-django). Both end with a search that has text matching, a filter and a facet.

## With Django

### 1. Install

```bash
pip install django-sift
```

This includes the PostgreSQL and SQLite backends, which run on your existing database. For a search engine, add its client: `django-sift[elasticsearch]`, `[opensearch]`, `[meilisearch]` or `[typesense]`.

### 2. Configure

```python
# settings.py
INSTALLED_APPS = [
    # ...
    "django_sift",
]

SEARCH_BACKENDS = {
    "default": {
        # Your PostgreSQL database; use django_sift.backends.sqlite.SQLiteBackend on SQLite.
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default"},
    },
}
```

```bash
python manage.py migrate   # sift's own tables: job history, synonyms, curations, ...
```

### 3. Define an index

Put indexes in a `search.py` module of your app. django-sift imports these at startup, like the admin imports `admin.py`.

```python
# blog/search.py
import django_sift as sift

from .models import Article


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)  # matches in the title count three times
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        model = Article

    @classmethod
    def get_queryset(cls):
        return Article.objects.filter(status="published")
```

Field values are read from the model attribute with the same name. See [Defining indexes](indexes.md) for every field type and option, and [Model indexes](django/models.md) for what's specific to models.

### 4. Index your data

```bash
python manage.py sift rebuild
```

From now on, saving or deleting an `Article` updates the index automatically. [Keeping model indexes in sync](django/syncing.md) covers how and when that happens.

### 5. Search

```python
results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.category == "news")
    .facet(ArticleIndex.category.terms())
    .execute()
)

results.total  # how many matched
for hit in results:
    hit.id, hit.score, hit.doc.title  # hit.doc is a typed ArticleIndex document
results.objects()  # the Article instances, in result order
results.facets[ArticleIndex.category].buckets  # (value, count) pairs
```

For a search page, generate a form and use the view:

```python
# blog/views.py
from django_sift.forms import searchform_factory
from django_sift.views import SearchView

from .search import ArticleIndex


class ArticleSearchView(SearchView):
    form_class = searchform_factory(ArticleIndex)  # q, facets, ranges, sort
    template_name = "blog/search.html"
```

The template gets `form`, `results`, `page_obj` and more; see [Forms, views and sift.js](django/forms-and-views.md). The admin now has a **Sift** section where you can inspect the index, rebuild it and try searches.

## Without Django

### 1. Install

```bash
pip install py-sift[meilisearch]   # or [elasticsearch], [opensearch], [typesense], [sql]
```

The `sql` extra installs SQLAlchemy, for the PostgreSQL and SQLite backends. Install your database driver as well, e.g. `psycopg` for PostgreSQL.

### 2. Configure

```python
import sift

sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
        },
    }
)
```

Do this once at startup. `BACKEND` can also be `sift.backends.postgres.PostgresBackend` with `OPTIONS={"url": "postgresql+psycopg://..."}`, or with `{"engine": engine}` to reuse your SQLAlchemy engine. See [Backends](backends/README.md).

### 3. Define an index

```python
class PlaceIndex(sift.Index):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        name = "places"

    @classmethod
    def get_documents(cls):
        """What a full rebuild indexes: dicts or objects with these fields."""
        return load_places_from_somewhere()
```

Each document needs an id. By default it's read from `"id"` (or `.id`); override `get_document_id(cls, obj)` otherwise.

### 4. Index your data

```python
from sift import indexing

indexing.rebuild(PlaceIndex)  # everything from get_documents()
indexing.update(PlaceIndex, [changed_place])  # add or replace some documents
indexing.delete(PlaceIndex, ["17", "23"])  # by id
```

Storage (tables, mappings, settings) is created on the first write. Keeping the index in sync with your data is up to you here; see [Keeping indexes up to date](indexing.md).

### 5. Search

```python
results = (
    PlaceIndex.search("sea view")
    .filter(PlaceIndex.price <= 200)
    .facet(PlaceIndex.kind.terms())
    .execute()
)
for hit in results:
    print(hit.id, hit.doc.title, hit.doc.price)
```

To turn request parameters into a search with validation and limits, for Flask, FastAPI or anything else, use [search parameters](search-params.md):

```python
class PlaceSearch(sift.SearchParams):
    q = sift.params.Text()
    kind = sift.params.Facet(PlaceIndex.kind)
    price = sift.params.Range(PlaceIndex.price)  # ?price_min=&price_max=
    page = sift.params.Page(size=20)

    class Meta:
        index = PlaceIndex


parsed = PlaceSearch.parse(request.args)
data = parsed.to_json(parsed.search().execute(), fields=["title", "price"])
```

## Next

- [Defining indexes](indexes.md): every field type and flag.
- [Searching](searching.md): the whole query API.
- [Backends](backends/README.md): what each engine does well, and what sift chooses for it.
