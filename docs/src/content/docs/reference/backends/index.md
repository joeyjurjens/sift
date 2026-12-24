---
title: Features per backend
description: Which features each backend supports natively, which sift emulates and at what cost, and which are unsupported.
---

This page lists which features each backend supports. Each feature is in one of three states on a backend:

| Mark | State | Meaning |
|---|---|---|
| ✓ | Native | sift uses the engine's own feature. |
| E | Emulated | The engine has no such feature, so sift does the work itself. sift only emulates what stays exact and takes a small, fixed number of requests, however many documents match. |
| – | Unsupported | A search that uses the feature raises `UnsupportedFeature` before anything is sent to the engine, whatever the search finds. |

Notes after a mark describe limits, such as "one geo field". PostgreSQL's `fuzzy` option switches to trigram similarity.

## Text

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Match, phrase, autocomplete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Combined text queries (`a \| b`, `a & b`, `~a`) | ✓ | ✓ | ✓ | ✓ | ✓ | – | – | ✓ |
| Keyword fields matched by whole value or its start ([codes](../../django/searching-codes.md)) | ✓ | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Typo tolerance (`Fuzzy`) | ✓ | E or ✓ with `fuzzy` | E | ✓ | ✓ | ✓ always on | ✓ always on | ✓ |
| Search box syntax (`UserQuery`) | E | E | E | E | E | ✓ (no `or`) | ✓ (no `or`) | ✓ |
| Per-field `language` | E | ✓ | E | ✓ | ✓ | ✓ word splitting | ✓ | ✓ |
| Stemming in that language | E | ✓ | E (✓ English with `porter`) | ✓ | ✓ | – | ✓ | ✓ |
| Custom analyzers | E | E | E | ✓ | ✓ | E | E | ✓ |
| `backend.analyze()` | – | ✓ | – | ✓ | ✓ | – | – | ✓ |
| Synonyms | E | E | E | E | E | ✓ | ✓ | ✓ |
| Stopwords | E | E | E | E | E | ✓ | ✓ | ✓ |
| A number or share of the words (`at_least`) | ✓ | ✓ | ✓ | ✓ | ✓ | – | – | ✓ |
| [Missing or extra spaces](../../guides/searching.md#missing-or-extra-spaces) | E | E | E | E | E | ✓ | ✓ | E |
| "Did you mean" (`suggest()`) | ✓ | E or ✓ with `fuzzy` | ✓ | ✓ | ✓ | E | E | ✓ |
| More like this (`similar_to()`) | E | E | E | ✓ | ✓ | E | E | E |

## Filters and sorting

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Filters, `startswith` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Nested `match()` | ✓ | ✓ | ✓ | ✓ | ✓ | E | ✓ (limited negation) | ✓ |
| Geo radius, box, polygon | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (one geo field) | ✓ (no excluding) | ✓ |
| Sort by distance | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Boost by a number, date or distance (`boost()`, `boost_distance()`) | ✓ | ✓ | ✓ | ✓ | ✓ | – | ✓ (one per search) | ✓ |
| Boost by a condition (`boost_if()`, `boost_exact()`) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (5 conditions) | ✓ (5 conditions) | ✓ |
| Boosts multiply the relevance score | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | – (they order equal matches) | ✓ |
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
| Snapshots | – | – | – | ✓ | ✓ | – | – | – |
| Deepest result by page number | – | – | – | 10,000 | 10,000 | 1,000 | – | – |
| Largest page | – | – | – | – | – | – | 250 | – |

## Vectors

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch | OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|---|
| Vector search | ✓ exact | E exact or ✓ with `vectors` | ✓ exact | ✓ | ✓ | ✓ cosine only | ✓ cosine, inner product | ✓ |
| Engine embeds text | – | – | – | – | ✓ | ✓ | ✓ | – |
| Hybrid search | E | E | E | E | ✓ (see notes) | E | ✓ (see notes) | E |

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
| Search box syntax | All but Meilisearch, Typesense, Solr | Parses quotes, `-` and `or` into `Match` and `Phrase` queries | None |
| "Did you mean" | Meilisearch, Typesense | A typo-tolerant search per typed word, all in one multi-search request, reading which words the top 25 hits matched | One request |
| Typo tolerance and "did you mean" | PostgreSQL by default | Compares the typed words with the vocabulary | More work with more distinct words |
| Word forms | Memory, SQLite | Snowball stems the words of fields with a language at indexing and search time | Extra stored stems and more work per query |
| [Custom analyzers](../../guides/fields.md#text-fields) | Memory, SQLite, PostgreSQL, Meilisearch, Typesense | Runs the recipe in Python at indexing and search time | Extra stored tokens. On Meilisearch and Typesense, one or two extra requests that filter by the tokens. |
| More like this | All but Elasticsearch, OpenSearch | Reads the given documents, takes their most frequent words (`terms=`, default 12), and searches for those | One extra request. `terms=` and `fields=` are per search. |
| Pinned results | OpenSearch, Solr | Each pinned id as a clause with a constant score above any relevance score | None |
| Pinned results | Meilisearch | Fetches the pinned documents beside the search, which leaves them out | One extra request |
| Nested `match()` | Meilisearch | Stores filterable values by position and checks all conditions at the same position | A larger index and one extra request to find the longest list |
| Keyword fields in text searches | Meilisearch, Typesense | Filters by the normalized value and puts those documents first, except for native search syntax | One extra request, and another for values that start with the text |
| Multi-select facets | Meilisearch, Typesense | One extra query per selected facet, so its own counts ignore its selection | Extra queries, in the same multi-search request |
| Ranges, stats | Meilisearch, Typesense | Stats from the engine's facet stats; one count query per range | Extra queries, in the same multi-search request |
| Histograms | Meilisearch, Typesense | The field's bounds with the search, then a count per bucket | A second request; at most 100 buckets |
| Histograms | Solr | The field's min and max, then a `range` facet | A second request; numeric histograms at most 100 buckets |
| Facet value search | Memory, PostgreSQL, SQLite, Solr | Looks for a word starting with the typed text in order of frequency | Memory filters before sorting. SQL streams counts in batches of 1,000. Solr makes one request per 1,000 values examined. |
| Facet value search | Meilisearch | Checks word starts among the facet's most frequent values (`max_values_per_facet`), and asks the engine for rarer values that start with the text | One request, or two |
| Facet value search | Typesense | Checks word starts among the 1,000 most frequent values, or 10,000 when those don't settle the order | One request, or two |
| Text variants | Memory, PostgreSQL, SQLite, Meilisearch, Typesense; keyword and normalized variants everywhere | Copies the field's value into the variant when indexing | Larger documents |
| Hybrid search | Memory, PostgreSQL, SQLite, Elasticsearch, Meilisearch, Solr; others in some cases | Ranks the first 250 text matches and the nearest vectors together with reciprocal rank fusion. The other text matches follow. | Two searches, and a third with more than 250 text matches. Facets and highlights come from the text side. |
| Vector search | PostgreSQL by default | Scores JSONB vectors in SQL | Compares every dimension of each candidate after filters |

### Features with a cost on every backend

These features cost extra on every backend, including those where they are native:

| Feature | Cost |
|---|---|
| A multi-select range facet with a selection | One extra count-only query for its own counts |
| `pick_within()` with selections | Up to two requests per grouped facet |
| `sift.in_queryset()` on a search engine | One database query for the ids, and no result cache |
| `MultiSearch` page `n` | Each search fetches its first `n × size` hits |

### Boosts on Meilisearch and Typesense

Both engines count boosts as native, and the number of requests never grows with the number of matches. They do it within limits that sift checks before it sends anything:

| | Meilisearch | Typesense |
|---|---|---|
| `boost_if()`, `boost_exact()` | One query for each factor the conditions can multiply to, so the engine multiplies the score | A sort key. It orders hits that match equally well and never lifts a weaker match. |
| `boost()`, `boost_distance()` | Unsupported. Use ranking rules in `index_settings`. | One per search, ordered by the value itself, so `weight` and `half_life` have no effect |
| Different conditions in a search | At most 5 | At most 5 |
| Other limits | `boost_if()` without text, with `collapse()` or after another sort field, on an index that ranks by a field | At most 3 sort keys, and no `startswith()` as a condition |

See [Boosts on Meilisearch and Typesense](../../guides/relevance.md#boosts-on-meilisearch-and-typesense).

### When hybrid search is native

Typesense and OpenSearch run hybrid searches natively only in some cases. In every other case, sift runs the two searches and fuses them.

| Backend | Native when |
|---|---|
| Typesense | The vector side is `nearest_text()` on an engine-embedded field, without `order_by()` or a cursor. |
| OpenSearch | `semantic_ratio` is strictly between 0 and 1, and the search has no sorting, cursor, collapsing or boosts. |

For these two backends, `backend.features.support(Feature.VECTOR_HYBRID)` reports `NATIVE`, even though sift fuses the searches that don't match the conditions above.

## Checking support in code

A backend's `features` attribute tells you what it supports:

```python
import python_sift as sift

backend = sift.search_backends["default"]
backend.features.has(sift.Feature.TEXT_FUZZY)  # True or False
backend.features.support(sift.Feature.RANKING_PINNED)  # NATIVE, EMULATED or None
backend.features.as_dict()  # {"text": {"fuzzy": ...}, ...}
backend.features.limits.max_boost_conditions  # 5 on Meilisearch and Typesense
```

The three boost rows map to `Feature.RANKING_BOOST`, `Feature.RANKING_BOOST_IF` and `Feature.RANKING_BOOST_SCORE`. `backend.can_boost(index, search.spec)` says whether a backend takes the boosts of one search, within its `max_boost_conditions` and `max_boost_values`.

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
