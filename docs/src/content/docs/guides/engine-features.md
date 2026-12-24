---
title: Using engine-specific features
description: Use engine features that sift's common API doesn't cover, through field options, native hooks, engine query nodes and the engine's client.
---

sift's API covers what the engines have in common. This page shows how to use an engine feature that the common API doesn't cover. There are five ways in, listed from the most portable to the least:

| Way | Applies to | Example |
|---|---|---|
| [Field `options`](#engine-settings-per-field) | One field, at index time | An Elasticsearch analyzer, a Typesense locale |
| [Backend `OPTIONS`](../reference/configuration.md#backend-options) | One backend | Index settings, ranking rules |
| [`native()` hooks](#native-hooks) | One search | A raw clause added to the engine's request |
| [Engine query nodes](#engine-query-nodes) | Part of a query | Elasticsearch's `function_score` |
| [The engine's client](#the-engines-client) | Anything | Cluster stats, snapshots, API keys |

Each backend's reference page lists the engine's notable features and which of these ways reaches them.

## Engine settings per field

A field's `options` holds settings per engine, keyed by the engine's name. sift merges them into what it generates for that field on that engine. Other engines ignore them, so one index can carry settings for several engines:

```python
import python_sift as sift


class ArticleIndex(sift.Index):
    title = sift.TextField(
        options={
            "elasticsearch": {"analyzer": "dutch"},
            "opensearch": {"analyzer": "dutch"},
            "typesense": {"locale": "nl", "stem": True},
            "solr": {"type": "text_nl"},
        }
    )

    class Meta:
        name = "articles"
```

| Key | Merged into | Examples |
|---|---|---|
| `"elasticsearch"`, `"opensearch"` | The field's mapping | `{"analyzer": ...}`, `{"similarity": "boolean"}`, `{"copy_to": "all_text"}` |
| `"typesense"` | The field's schema entry | `{"locale": "nl"}`, `{"stem": True}`, `{"infix": True}` |
| `"solr"` | The field definition | `{"type": "text_en"}` |
| `"meilisearch"` | Only used on vector fields | `{"embedder": ...}` |

PostgreSQL, SQLite and Meilisearch configure text analysis for a whole backend or index, not per field. Their reference pages explain how.

## Native hooks

`.native(hook)` lets you edit the request that sift builds for the engine, just before it is sent. The hook receives the request and returns the changed request. It may also change the request in place and return `None`.

What the hook receives depends on the backend:

| Backend | The hook receives |
|---|---|
| Elasticsearch | An `elasticsearch.dsl.Search` |
| OpenSearch | An `opensearchpy.helpers.search.Search` |
| Meilisearch, Typesense | The query parameters, as a dict |
| Solr | The JSON request body, as a dict |
| PostgreSQL, SQLite | An `SqlRequest`, with the lists `where` and `order_by`, the `score` expression, `limit` and `offset`, over the documents table `request.table` |

The memory backend has no request to edit, so a search with a hook raises `UnsupportedFeature` there.

A backend that stands in for another engine with `behave_like` runs hooks only when it builds the same kind of request. SQLite standing in for PostgreSQL runs them, because both hand the hook a `SqlRequest`. SQLite standing in for Meilisearch raises `UnsupportedFeature`, because the hook is written for Meilisearch's request.

On Meilisearch and Typesense, a hook can run several times for one search. It edits the main query and the separate queries used for counts and facet selections. Keep the hook consistent across calls. To narrow a search, combine your condition with the existing filter so you keep the search's own restrictions.

This Elasticsearch hook keeps articles from the last 30 days and drops weak matches:

```python
from elasticsearch.dsl import Q


def recent_only(search):
    return search.filter(Q("range", published_at={"gte": "now-30d"})).extra(
        min_score=0.5
    )


ArticleIndex.search("climate").native(recent_only).execute()
```

On PostgreSQL and SQLite, add SQLAlchemy expressions to the request. Values stay bound parameters:

```python
import sqlalchemy as sa


def long_reads(request):
    words = request.table.c.data["word_count"].astext.cast(sa.Integer)
    request.where.append(words > 2000)


ArticleIndex.search("climate").native(long_reads).execute()
```

On Typesense, change the query parameters:

```python
def popular_first(params):
    return {**params, "sort_by": "_text_match(buckets: 10):desc,popularity:desc"}
```

Conditions that a hook adds narrow the hits, the totals and the facets.

A hook only works on its own engine. If the same code can run on different backends, check which backend runs the search before you add the hook.

sift never caches the results of a search with hooks.

In Django, ORM expressions don't work inside SQL hooks. To filter by a queryset, use [`sift.in_queryset()`](../django/security.md#permissions-in-other-tables).

## Engine query nodes

Engine query nodes add an engine's own queries to sift's query tree. They only compile on their engine. On any other backend they raise `UnsupportedFeature`.

The nodes for Elasticsearch and OpenSearch are in `python_sift.backends.esfamily.query`: `FunctionScore`, `RawQuery`, `decay()` and `field_value_factor()`.

```python
import python_sift as sift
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

## The engine's client

`backend.client` is the client that the backend uses to talk to the engine. Use it for anything outside searching and indexing:

```python
import python_sift as sift

backend = sift.search_backends["default"]
backend.client.indices.stats()  # Elasticsearch
```

| Backend | `client` |
|---|---|
| Elasticsearch, OpenSearch | The official Python client |
| Meilisearch, Typesense | The official Python client |
| Solr | An `httpx.Client` on Solr's base URL |

The engine's full response to a search is in `results.raw`.

## See also

- [Features per backend](../reference/backends/index.md)
- [Writing a backend](../extending/writing-a-backend.md)
- [Security](security.md), for what must stay in code
