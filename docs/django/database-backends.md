# PostgreSQL and SQLite in Django

django-sift's database backends search your Django database: `django_sift.backends.postgres.PostgresBackend` and `django_sift.backends.sqlite.SQLiteBackend`. This page explains how they relate to Django's ORM, and to SQLAlchemy.

## How they work: SQLAlchemy builds the SQL, Django runs it

The search code is shared with py-sift, where it also runs without Django. It builds its SQL with **SQLAlchemy Core**, a query builder, because search needs SQL the ORM can't express well: `tsvector` matching and ranking, FTS5 tables, JSON paths, pgvector, window functions for collapsing.

In Django, SQLAlchemy only builds that SQL. The statement is compiled to a string with bound parameters and **run on Django's connection** (`connections[OPTIONS["database"]]`). SQLAlchemy never connects to anything itself. In practice:

- **Your `DATABASES` settings are used**, with Django's connections and their settings. There's no second connection pool or URL to configure.
- **Writes join Django transactions.** Saving a model and updating its search document commit or roll back together, and `on_commit` syncing sees committed data only.
- **Queries show up where Django's do**: `connection.queries`, the debug toolbar, `django.db.backends` logging.
- **Tests use Django's test databases**, and `TestCase` rollbacks undo search writes too.
- **Async views** run searches with `sync_to_async`, on the thread Django uses for database access.
- SQLAlchemy is a dependency of django-sift, installed with it; nothing needs configuring.

## Where documents live

One table holds the documents of every index (`OPTIONS["table"]`, default `sift_documents`): the index name, the document id, the document as JSON and the search columns. **It isn't a Django model** and has no migrations: `manage.py sift setup` creates it (and its indexes and extensions), the way a search engine creates its own storage. Changing an index's fields never needs a migration.

So the ORM doesn't query this table. Search through sift's API instead, which covers text, filters, facets, sorting, geo and vectors on these backends like on the engines.

## Using querysets in a search

`sift.in_queryset(queryset)` filters a search to documents of objects in a queryset: any queryset Django can express, with joins, subqueries, a manager's `published()`, Wagtail's `live().descendant_of(blog)`. Use it for scoping the index doesn't hold, such as permissions in other tables. It works on every backend ([below](#on-search-engines)); on the database backends it's a subquery:

```python
import django_sift as sift


class ArticleIndex(sift.ModelIndex):
    @classmethod
    def restrict(cls, search, request):
        if request is not None and request.user.is_staff:
            return search
        readable = Article.objects.filter(team__members=request.user)
        return search.filter(sift.in_queryset(readable))
```

- **It runs in the same SQL**, as a subquery (`doc_id IN (SELECT ...)`), with the queryset's values bound as parameters. Nothing is loaded into Python, however many objects match.
- **It narrows everything**: hits, totals, facet counts and cursors, like any other filter. It combines with `&`, `|`, `~`, `exclude()` and other filters.
- **Document ids are primary keys**, as `ModelIndex` makes them. With a custom `get_document_id()`, this doesn't apply.
- **The queryset must be on the search table's database** (`OPTIONS["database"]`); `queryset.using(...)` picks it.
- **It's an ordinary filter**, so it combines with `search_for(request)` and `restrict()`: scope a view in `get_base_search()` with `super().get_base_search(form).filter(sift.in_queryset(...))`, which keeps the index's restrictions.

### On search engines

Elasticsearch, OpenSearch, Meilisearch, Typesense and Solr can't run SQL. There the queryset's primary keys are read first, in one query, and the engine filters on those document ids; the result is the same set.

- **Up to `SEARCH_QUERYSET_LIMIT` objects** (10,000 by default): the ids travel with every search, and engines cap such lists (Elasticsearch at 65,536 terms). A larger queryset raises `django_sift.orm.TooManyObjects` rather than sending them. For scopes that large ("all live pages"), store what you filter on in the index (a `live` field, a `team_ids` list) and filter on that; the engine then needs no ids.
- **Read for each search**: the scope is the database's as it is, so these searches aren't served from the result cache.
- Small, known sets of ids can also go in directly, `sift.DocumentIds(...)`.

## Native SQL

For anything else, `search.native(hook)` gets the query before it runs: a `SqlRequest` whose `where`, `order_by`, `score`, `limit` and `offset` are **SQLAlchemy expressions** over `request.table`. Conditions you add narrow the hits, totals and facets.

```python
import sqlalchemy as sa


def long_reads(request):
    words = request.table.c.data["word_count"].astext.cast(sa.Integer)
    request.where.append(words > 2000)


ArticleIndex.search("climate").native(long_reads)
```

- Django's `Q`, `F` and expressions don't apply inside hooks: they build ORM queries, not SQLAlchemy ones. Use `sift.in_queryset()` to bring a queryset in.
- `sa.text("...")` takes raw SQL; keep values in `.bindparams()`, never in the string.
- The table's columns and the JSON layout are described on the [PostgreSQL](../backends/postgres.md) and [SQLite](../backends/sqlite.md) pages.

## Without Django

py-sift's own PostgreSQL and SQLite backends (`sift.backends.postgres`, `sift.backends.sqlite`) run the same code on a SQLAlchemy engine instead (`OPTIONS["url"]` or `engine`). Everything above except Django's connections, transactions and querysets applies there too.
