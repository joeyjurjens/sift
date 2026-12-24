---
title: Features per backend
description: Which features each backend supports natively, which sift emulates and at what cost, and which are unsupported.
---

This page lists which features each backend supports. Each feature is in one of three states on a backend:

| Mark | State | Meaning |
|---|---|---|
| ✓ | Native | sift uses the engine's own feature. |
| E | Emulated | The engine has no such feature, so sift does the work itself. This usually costs extra queries. sift only emulates a feature when it can give correct results. |
| – | Unsupported | A search that uses the feature raises `UnsupportedFeature` before anything is sent to the engine. |

Notes after a mark describe limits, such as "one geo field". PostgreSQL's `fuzzy` option switches to trigram similarity.

## Text

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Match, phrase, autocomplete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Combined text queries (`a \| b`, `a & b`, `~a`) | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Keyword fields matched by whole value or its start ([codes](../../django/searching-codes.md)) | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Typo tolerance (`Fuzzy`) | ✓ | E or ✓ with `fuzzy` | E | ✓ | ✓ | ✓ always on | ✓ always on | ✓ |
| Search box syntax (`UserQuery`) | E | E | E | E | E | ✓ (no `or`) | ✓ (no `or`) | ✓ |
| Per-field `language` | E | ✓ | E | ✓ | ✓ | ✓ word splitting | ✓ | ✓ |
| Stemming in that language | E | ✓ | E (✓ English with `porter`) | ✓ | ✓ | – | ✓ | ✓ |
| Custom analyzers | E | E | E | ✓ | ✓ | E | E | ✓ |
| `backend.analyze()` | – | ✓ | – | ✓ | ✓ | – | – | ✓ |
| Synonyms | E | E | E | E | E | ✓ | ✓ | ✓ |
| Stopwords | E | E | E | E | E | ✓ | ✓ | ✓ |
| A number or share of the words (`at_least`) | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| [Missing or extra spaces](../../guides/searching.md#missing-or-extra-spaces) | E | E | E | E | E | ✓ | ✓ | E |
| "Did you mean" (`suggest()`) | ✓ | E or ✓ with `fuzzy` | ✓ | ✓ | ✓ | E | E | ✓ |
| More like this (`similar_to()`) | E | E | E | ✓ | ✓ | E | E | E |

## Filters and sorting

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Filters, `startswith` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (no excluding by `startswith`) | ✓ |
| Nested `match()` | ✓ | ✓ | ✓ | ✓ | ✓ | E | ✓ (no negation inside) | ✓ |
| Geo radius, box, polygon | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (one geo field) | ✓ (no excluding) | ✓ |
| Sort by distance | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Ranking boosts (`boost()`) | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Pinned results | ✓ | ✓ | ✓ | ✓ | E | E | ✓ | E |
| Collapse | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

## Facets

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Terms | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Multi-select | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Ranges, stats | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Histograms | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | E |
| Facet value search | E | E | E | ✓ | ✓ | E | E | E |

## Paging and results

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Highlighting, snippets | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| `native()` hooks | – | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Cursors | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (E by relevance) | E | ✓ |
| `scan()` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (E by relevance) | E | ✓ |
| Snapshots | E | E | E | ✓ | ✓ | E | E | E |
| Deepest result by page number | – | – | – | 10,000 | 10,000 | 1,000 | – | – |
| Largest page | – | – | – | – | – | – | 250 | – |

## Vectors

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Vector search | ✓ exact | E exact or ✓ with `vectors` | ✓ exact | ✓ | ✓ | ✓ cosine only | ✓ cosine, inner product | ✓ |
| Engine embeds text | – | – | – | – | ✓ | ✓ | ✓ | – |
| Hybrid search | E | E | E | E | ✓ (see notes) | ✓ (see notes) | ✓ (see notes) | E |

## Indexing

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Atomic rebuilds | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Text variants filled by the engine | – | – | – | ✓ | ✓ | – | – | ✓ |
| Writes visible | at once | at once | at once | after refresh | after refresh | after the task | at once | after commit |

## What each emulation does and costs

This table describes how sift emulates each feature, and what it costs. You can't configure an emulation unless its row says so. When a backend has a feature natively, sift always uses the native feature.

| Emulated feature | Backends | What sift does | Cost |
|---|---|---|---|
| Synonyms | Memory, PostgreSQL, SQLite, Elasticsearch, OpenSearch | Expands `Match` text with the synonyms before sending it | None: a longer query |
| Stopwords | Memory, PostgreSQL, SQLite, Elasticsearch, OpenSearch | Removes them from the query text | None |
| [Combined text queries](../../guides/searching.md#combining-text-queries) | Meilisearch, Typesense | Searches each query separately, then intersects, adds up or leaves out their matches. Refuses searches with too many matches, and combinations with vectors. | One or more requests per query, and per word where any of several words may match, plus searches per 1,000 results for facets or field sorting |
| A number or share of the words | Meilisearch, Typesense | Searches each typed word separately and combines every match. Refuses searches with too many matches. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). | One or more requests per word, plus searches per 1,000 results for facets or field sorting |
| Search box syntax | All but Meilisearch, Typesense, Solr | Parses quotes, `-` and `or` into `Match` and `Phrase` queries | None |
| "Did you mean" | Meilisearch, Typesense | A typo-tolerant search per typed word, all in one multi-search request, reading which words the top 25 hits matched | One request |
| Typo tolerance and "did you mean" | PostgreSQL by default | Compares the typed words with the vocabulary | More work with more distinct words |
| Word forms | Memory, SQLite | Snowball stems the words of fields with a language at indexing and search time | Extra stored stems and more work per query |
| [Custom analyzers](../../guides/fields.md#text-fields) | Memory, SQLite, PostgreSQL, Meilisearch, Typesense | Runs the recipe in Python at indexing and search time | Extra stored tokens. On Meilisearch and Typesense, filter searches per field and sometimes per word, each fetching every match. |
| More like this | All but Elasticsearch, OpenSearch | Reads the given documents, takes their most frequent words (`terms=`, default 12), and searches for those | One extra request. `terms=` and `fields=` are per search. |
| Pinned results | OpenSearch, Solr | Each pinned id as a clause with a constant score above any relevance score | None |
| Pinned results | Meilisearch | Fetches the pinned documents first, then searches without them | One extra request |
| [Snapshots](../../guides/searching.md#snapshots) | All but Elasticsearch and OpenSearch | Keeps ordered hits in the backend instance | Fetches all hits up front. Up to 32 snapshots of at most 10,000 hits each. |
| Nested `match()` | Meilisearch | Stores filterable values by position and checks all conditions at the same position | A larger index and one extra request to find the longest list |
| Keyword fields in text searches | Meilisearch, Typesense | Checks normalized values and combines their matches with text hits, except for native search syntax | One filter search per keyword field, fetching every match. Refuses searches with too many matches. |
| Multi-select facets | Meilisearch, Typesense | One extra query per selected facet, so its own counts ignore its selection | Extra queries, in the same multi-search request |
| Ranges, stats | Meilisearch, Typesense | Stats from the engine's facet stats; one count query per range | Extra queries, in the same multi-search request |
| Histograms | Meilisearch, Typesense | The field's bounds with the search, then a count per bucket | A second request; at most 100 buckets |
| Histograms | Solr | The field's min and max, then a `range` facet | A second request; numeric histograms at most 100 buckets |
| Facet value search | Memory, PostgreSQL, SQLite, Solr | Looks for a word starting with the typed text in order of frequency | Memory filters before sorting. SQL streams counts in batches of 1,000. Solr makes one request per 1,000 values examined. |
| Facet value search | Meilisearch | Checks word starts against the facet's counts. If the index's facet limit cuts those off, counts the values in the matching documents. | Two requests, one of them for the limit. Four when cut off, fetching every match. Refuses more than 10,000 matches, or as many as `max_total_hits`. |
| Facet value search | Typesense | Checks word starts against exhaustive facet counts | One request for the 1,000 most frequent values, and a second for up to 10,001 when those don't settle the order. Refuses searches that stay uncertain. |
| [Ranking boosts](../../guides/relevance.md#ranking-boosts) | Meilisearch, Typesense | Ranks all matches before paging | Fetches up to 10,000 hits per page requested. Refuses larger or incomplete searches. |
| Text variants | Memory, PostgreSQL, SQLite, Meilisearch, Typesense; keyword and normalized variants everywhere | Copies the field's value into the variant when indexing | Larger documents |
| Hybrid search | Memory, PostgreSQL, SQLite, Elasticsearch, Solr; others in some cases | Runs the text and the vector search with the same filters, and merges them with reciprocal rank fusion | Two searches. Facets and highlights come from the text side. |
| Vector search | PostgreSQL by default | Scores JSONB vectors in SQL | Compares every dimension of each candidate after filters |

### Features with a cost on every backend

These features cost extra on every backend, including those where they are native:

| Feature | Cost |
|---|---|
| A multi-select range facet with a selection | One extra count-only query for its own counts |
| `pick_within()` with selections | Reads all qualifying documents per grouped facet in batches of up to 1,000. Refuses incomplete counts or more than 10,000 matches per facet. |
| `sift.in_queryset()` on a search engine | One database query for the ids, and no result cache |
| `MultiSearch` page `n` | Each search fetches its first `n × size` hits |

### When hybrid search is native

Meilisearch, Typesense and OpenSearch run hybrid searches natively only in some cases. In every other case, sift runs the two searches and fuses them.

| Backend | Native when |
|---|---|
| Meilisearch | The search is plain text plus a vector, without `order_by()` or a cursor. |
| Typesense | The vector side is `nearest_text()` on an engine-embedded field, without `order_by()` or a cursor. |
| OpenSearch | `semantic_ratio` is strictly between 0 and 1, and the search has no sorting, cursor, collapsing or boosts. |

For these three backends, `backend.features.support(Feature.VECTOR_HYBRID)` reports `NATIVE`, even though sift fuses the searches that don't match the conditions above.

## Checking support in code

A backend's `features` attribute tells you what it supports:

```python
import python_sift as sift

backend = sift.search_backends["default"]
backend.features.has(sift.Feature.TEXT_FUZZY)  # True or False
backend.features.support(sift.Feature.RANKING_PINNED)  # NATIVE, EMULATED or None
backend.features.as_dict()  # {"text": {"fuzzy": ...}, ...}
```

The search console shows the same information for each index and backend.

## Backend reference pages

Each backend's page covers its options, how it stores an index, how it matches and ranks text, and how to reach the engine's own features.

- [PostgreSQL](postgres.md)
- [SQLite](sqlite.md)
- [Elasticsearch and OpenSearch](elasticsearch.md)
- [Meilisearch](meilisearch.md)
- [Typesense](typesense.md)
- [Solr](solr.md)
- [Memory](memory.md)
