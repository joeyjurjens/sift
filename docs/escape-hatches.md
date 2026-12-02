# Escape hatches

**`.native(hook)`** edits the backend's own request after everything common has been applied. The hook receives the backend's request object. The database backends pass a mutable `SqlRequest` with `where`, `order_by`, `score`, `limit` and `offset`, holding SQLAlchemy expressions over `request.table` (the documents table). You can add anything SQLAlchemy can express, and values stay bound parameters. Added conditions narrow hits, totals and facets. Django's ORM doesn't apply inside these hooks; to bring in a queryset, use [`sift.in_queryset()`](django/database-backends.md#using-querysets-in-a-search):

```python
import sqlalchemy as sa


def in_stock(request):
    stock = request.table.c.data["stock"].astext.cast(sa.Integer)  # PostgreSQL
    request.where.append(stock > 0)


ArticleIndex.search("boots").native(in_stock).execute()
```

Elasticsearch and OpenSearch hooks receive their DSL's `Search` (`elasticsearch.dsl.Search` or `opensearchpy.helpers.search.Search`) and return a modified copy:

```python
from elasticsearch.dsl import Q


def recent_and_relevant(search):
    return search.filter(Q("range", published_at={"gte": "now-30d"})).extra(
        min_score=0.5
    )


ArticleIndex.search("climate").native(recent_and_relevant).execute()
```

**`backend.client`** on the engine backends is the native client, for anything else: `sift.search_backends["default"].client.indices.stats()`.

**`results.raw`** keeps the backend's native request or response.

**Engine query nodes** bring engine features into the same expression tree as the common API. They compile only on their engine and raise `UnsupportedFeature` everywhere else:

```python
from sift.backends.esfamily import query as es

ArticleIndex.search(
    es.FunctionScore(
        sift.Match("climate"),
        functions=(
            es.decay(ArticleIndex.published_at, origin="now", scale="30d"),
            es.field_value_factor(ArticleIndex.views, modifier="log1p"),
        ),
    )
).filter(ArticleIndex.category == "news")

ArticleIndex.search().filter(es.RawQuery({"match_phrase_prefix": {"title": "clim"}}))
```

`FunctionScore`, `RawQuery`, `decay()` and `field_value_factor()` work on Elasticsearch and OpenSearch. (Pinned results are a core feature now: `sift.Pinned`, on every backend.) `decay()` encodes `origin` with the field's type, so `origin=date(2026, 3, 1)` works as well as `"now"`.

