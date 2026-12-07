---
title: Using engine-specific features
description: Reach what an engine can do beyond sift's common API - per-field settings, native request hooks, engine query nodes and the raw client.
---

sift's API covers what engines have in common. When you need more, there are four ways in, from most to least portable:

| Way | Scope | Example |
|---|---|---|
| [Field `options`](#engine-settings-per-field) | One field, at index time | An Elasticsearch analyzer, a Typesense locale |
| [Backend `OPTIONS`](../reference/settings.md#backend-options) | One backend | Index settings, ranking rules |
| [`native()` hooks](#native-hooks) | One search | Add a raw clause to the engine's request |
| [Engine query nodes](#engine-query-nodes) | Inside a query | Elasticsearch `function_score` |
| [The raw client](#the-raw-client) | Anything | Cluster stats, snapshots, API keys |

Each backend's reference page lists the engine's notable features and which of these reaches them.

## Engine settings per field

`options` holds settings per engine. They're merged into what sift generates for that field and never leak into the common API, so one index can carry settings for several engines:

```python
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(
        options={
            "elasticsearch": {"analyzer": "dutch"},
            "opensearch": {"analyzer": "dutch"},
            "typesense": {"locale": "nl", "stem": True},
            "solr": {"type": "text_nl"},
        }
    )

    class Meta:
        model = Article
```

| Key | Merged into | Examples |
|---|---|---|
| `"elasticsearch"`, `"opensearch"` | The field's mapping | `{"analyzer": ...}`, `{"similarity": "boolean"}`, `{"copy_to": "all_text"}` |
| `"typesense"` | The field's schema entry | `{"locale": "nl"}`, `{"stem": True}`, `{"infix": True}` |
| `"solr"` | The field definition | `{"type": "text_en"}` |
| `"meilisearch"` | Vector fields only | `{"embedder": ...}` |

PostgreSQL, SQLite and Meilisearch analyse text per backend or per index, not per field. See their reference pages.

## Native hooks

`.native(hook)` edits the backend's own request after sift has built it. What the hook receives depends on the backend:

| Backend | The hook receives | Returns |
|---|---|---|
| Elasticsearch, OpenSearch | The DSL `Search` (`elasticsearch.dsl.Search`, `opensearchpy.helpers.search.Search`) | A modified copy |
| Meilisearch, Typesense | The query parameters, a dict | A modified copy |
| Solr | The JSON request body | A modified copy |
| PostgreSQL, SQLite | A mutable `SqlRequest`: `where`, `order_by`, `score`, `limit`, `offset`, over `request.table` | Nothing; change it in place |

Elasticsearch:

```python
from elasticsearch.dsl import Q


def recent_only(search):
    return search.filter(Q("range", published_at={"gte": "now-30d"})).extra(
        min_score=0.5
    )


ArticleIndex.search("climate").native(recent_only).execute()
```

PostgreSQL (SQLAlchemy expressions; values stay bound parameters):

```python
import sqlalchemy as sa


def long_reads(request):
    words = request.table.c.data["word_count"].astext.cast(sa.Integer)
    request.where.append(words > 2000)


ArticleIndex.search("climate").native(long_reads).execute()
```

Typesense:

```python
def popular_first(params):
    return {**params, "sort_by": "_text_match(buckets: 10):desc,popularity:desc"}
```

Conditions added in a hook narrow the hits, totals and facets. A hook only works on its engine, so keep engine-specific searches behind a check of which backend runs them. Searches with hooks are never cached. In Django, ORM expressions don't work inside SQL hooks; bring a queryset in with [`sift.in_queryset()`](security.md#permissions-in-other-tables).

## Engine query nodes

Engine query nodes put engine features into sift's query tree. They compile only on their engine and raise `UnsupportedFeature` elsewhere:

```python
from python_sift.backends.esfamily import query as es

ArticleIndex.search(
    es.FunctionScore(
        sift.Match("climate"),
        functions=(
            es.decay(ArticleIndex.published_at, origin="now", scale="30d"),
            es.field_value_factor(ArticleIndex.views, modifier="log1p"),
        ),
    )
).filter(ArticleIndex.section == "news")

ArticleIndex.search().filter(es.RawQuery({"match_phrase_prefix": {"title": "clim"}}))
```

`FunctionScore`, `RawQuery`, `decay()` and `field_value_factor()` work on Elasticsearch and OpenSearch.

## The raw client

`backend.client` is the engine's own client:

```python
backend = sift.search_backends["default"]
backend.client.indices.stats()  # Elasticsearch
```

| Backend | `client` |
|---|---|
| Elasticsearch, OpenSearch | The official Python client |
| Meilisearch, Typesense | The official Python client |
| Solr | An `httpx.Client` on Solr's base URL |

`results.raw` holds the engine's response for a search.

## Next

- [Features per backend](../reference/backends/index.md)
- [Writing a backend](writing-a-backend.md)
- [Security](security.md): what must stay in code
