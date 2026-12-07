---
title: Features per backend
description: What each backend supports natively, what sift emulates and what that costs, and what's unsupported.
---

Each backend declares what it supports. sift uses an engine's own feature where there is one (**native**). Where there isn't, it does the work itself when it can do it correctly (**emulated**), which usually costs extra queries. Otherwise the feature is **unsupported**, and a search that needs it raises `UnsupportedFeature` before anything is sent.

✓ native · **E** emulated by sift · – unsupported

## Text

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Match, phrase, autocomplete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Combined text queries (`a \| b`) | ✓ | ✓ | ✓ | ✓ | ✓ | – | – | ✓ |
| Typo tolerance (`Fuzzy`) | – | with `fuzzy` | – | ✓ | ✓ | ✓ always on | ✓ always on | ✓ |
| Search box syntax (`UserQuery`) | E | E | E | E | E | ✓ (no `or`) | ✓ (no `or`) | ✓ |
| Per-field `language` | – | ✓ | – | ✓ | ✓ | ✓ word splitting | ✓ | ✓ |
| Stemming in that language | – | ✓ | – | ✓ | ✓ | – | ✓ | ✓ |
| Custom analyzers | – | – | – | ✓ | ✓ | – | – | ✓ |
| `backend.analyze()` | – | ✓ | – | ✓ | ✓ | – | – | ✓ |
| Synonyms | E | E | E | E | E | ✓ | ✓ | ✓ |
| Stopwords | E | E | E | E | E | ✓ | ✓ | ✓ |
| "Did you mean" (`suggest()`) | ✓ | with `fuzzy` | ✓ | ✓ | ✓ | E | E | ✓ |
| More like this (`similar_to()`) | E | E | E | ✓ | ✓ | E | E | E |

## Filters and sorting

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Filters, `startswith` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (no excluding by `startswith`) | ✓ |
| Nested `match()` | ✓ | ✓ | ✓ | ✓ | ✓ | – | ✓ (no negation inside) | ✓ |
| Geo radius, box, polygon | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (one geo field) | ✓ (no excluding) | ✓ |
| Sort by distance | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Ranking boosts (`boost()`) | ✓ | ✓ | ✓ | ✓ | ✓ | – | – | ✓ |
| Pinned results | ✓ | ✓ | ✓ | ✓ | E | E | ✓ | E |
| Collapse | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

## Facets

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Terms | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Multi-select | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Ranges, stats | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Histograms | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | E |
| Facet value search | E | E | E | ✓ | ✓ | ✓ | ✓ | E |

## Paging and results

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Highlighting, snippets | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Cursors | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (not by relevance) | – | ✓ |
| `scan()` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (needs `order_by()` with text) | – | ✓ |
| Snapshots | – | – | – | ✓ | ✓ | – | – | – |
| Deepest result by page number | – | – | – | 10,000 | 10,000 | 1,000 | – | – |
| Largest page | – | – | – | – | – | – | 250 | – |

## Vectors

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Vector search | ✓ exact | with `vectors` | ✓ exact | ✓ | ✓ | ✓ cosine only | ✓ cosine, inner product | ✓ |
| Engine embeds text | – | – | – | – | ✓ | ✓ | ✓ | – |
| Hybrid search | E | E | E | E | ✓ (see notes) | ✓ (see notes) | ✓ (see notes) | E |

## Indexing

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Atomic rebuilds | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Text variants filled by the engine | – | – | – | ✓ | ✓ | – | – | ✓ |
| Writes visible | at once | at once | at once | after refresh | after refresh | after the task | at once | after commit |

## What each emulation does and costs

None of these are configurable unless the row says so. Where a backend has the feature natively, sift always uses the native one.

| Emulated feature | Backends | What sift does | Cost |
|---|---|---|---|
| Synonyms | Memory, PostgreSQL, SQLite, Elasticsearch, OpenSearch | Expands `Match` text with the synonyms before sending it | None: a longer query |
| Stopwords | Memory, PostgreSQL, SQLite, Elasticsearch, OpenSearch | Removes them from the query text | None |
| Search box syntax | All but Meilisearch, Typesense, Solr | Parses quotes, `-` and `or` into `Match` and `Phrase` queries | None |
| "Did you mean" | Meilisearch, Typesense | A typo-tolerant search per typed word, all in one multi-search request, reading which words the top 25 hits matched | One request |
| More like this | All but Elasticsearch, OpenSearch | Reads the given documents, takes their most frequent words (`terms=`, default 12), and searches for those | One extra request. `terms=` and `fields=` are per search. |
| Pinned results | OpenSearch, Solr | Each pinned id as a clause with a constant score above any relevance score | None |
| Pinned results | Meilisearch | Fetches the pinned documents first, then searches without them | One extra request |
| Multi-select facets | Meilisearch, Typesense | One extra query per selected facet, so its own counts ignore its selection | Extra queries, in the same multi-search request |
| Ranges, stats | Meilisearch, Typesense | Stats from the engine's facet stats; one count query per range | Extra queries, in the same multi-search request |
| Histograms | Meilisearch, Typesense | The field's bounds with the search, then a count per bucket | A second request; at most 100 buckets |
| Histograms | Solr | The field's min and max, then a `range` facet | A second request; numeric histograms at most 100 buckets |
| Facet value search | Memory, PostgreSQL, SQLite, Solr | Reads the field's 1,000 most common values among the matches and keeps those with a word starting with the typed text | One request. Exact unless the field has more than 1,000 distinct values among the matches. |
| Text variants | Memory, PostgreSQL, SQLite, Meilisearch, Typesense; keyword and normalized variants everywhere | Copies the field's value into the variant when indexing | Larger documents |
| Hybrid search | Memory, PostgreSQL, SQLite, Elasticsearch, Solr; others in some cases | Runs the text and the vector search with the same filters, and merges them with reciprocal rank fusion | Two searches. Facets and highlights come from the text side. |

Some features cost extra on every backend:

| Feature | Cost |
|---|---|
| A multi-select range facet with a selection | One extra count-only query for its own counts |
| `pick_within()` with selections | One extra request per facet on the nested field with a selection; counts exact over the first 1,000 matches |
| `sift.in_queryset()` on a search engine | One database query for the ids, and no result cache |
| `MultiSearch` page `n` | Each search fetches its first `n × size` hits |

### Native hybrid search: when it applies

| Backend | Native when | Otherwise |
|---|---|---|
| Meilisearch | Plain text plus a vector, without `order_by()` or a cursor | sift fuses |
| Typesense | The vector side is `nearest_text()` on an engine-embedded field, without `order_by()` or a cursor | sift fuses |
| OpenSearch | `semantic_ratio` strictly between 0 and 1, without sorting, cursors, collapsing or boosts | sift fuses |

`backend.features.support(Feature.VECTOR_HYBRID)` reports `NATIVE` for these backends, though sift still fuses the searches in the right-hand column.

## Checking support in code

```python
import python_sift as sift

backend = sift.search_backends["default"]
backend.features.has(sift.Feature.TEXT_FUZZY)  # True or False
backend.features.support(sift.Feature.RANKING_PINNED)  # NATIVE, EMULATED or None
backend.features.as_dict()  # {"text": {"fuzzy": ...}, ...}
```

The search console shows the same for each index and backend.

## Per backend

- [PostgreSQL](postgres.md)
- [SQLite](sqlite.md)
- [Elasticsearch and OpenSearch](elasticsearch.md)
- [Meilisearch](meilisearch.md)
- [Typesense](typesense.md)
- [Solr](solr.md)
- [Memory](memory.md)

Each page covers its options, how your index is stored, how text is matched and ranked, and which engine features you can reach.
