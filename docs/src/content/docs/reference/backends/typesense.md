---
title: Typesense
description: Typesense 30+ - options, collection schema, ranking, and what's native or emulated.
---

Fast, typo-tolerant search with native pinning, range facets and grouping.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.typesense.TypesenseBackend",
        "OPTIONS": {"nodes": ["http://localhost:8108"], "api_key": "..."},
    },
}
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `nodes` | `["http://localhost:8108"]` | Node URLs |
| `api_key` | | An admin API key |
| `index_prefix` | `""` | Prefix for collection names |
| `collection_settings` | `{}` | Extra [collection options](https://typesense.org/docs/latest/api/collections.html), used when a collection is created: `token_separators`, `symbols_to_index` |
| `client` | `{}` | Extra client configuration, such as `{"connection_timeout_seconds": 5}` |
| `model_timeout` | `600` | Seconds to wait for an embedding model to download |

## How your index is stored

Each sift index is an alias pointing at a collection (`<alias>__<random>`). A rebuild fills a new collection, then moves the alias.

- Only fields that are searched, filtered, faceted or sorted go into the schema. Every value is stored.
- Dates, datetimes and decimals also get numeric `sift_n_<field>` fields. Geo points get `sift_geo_<field>`.
- `sift_present` lists the fields that have a value, which is how `exists()` filters.
- Keyword fields index ASCII punctuation as part of their words (`symbols_to_index`), so `C++` and `C#` stay apart. Typesense still compares string filters by their words, ignoring case, spaces between words and backticks. Facet values come back cut to 255 characters.
- Nested fields are stored flat, plus the elements as an `object[]` field; collections get `enable_nested_fields`. Adding the first nested field to a collection needs a rebuild.
- `sift setup` adds new fields and redefines changed ones in place; Typesense re-indexes the field.

Per field, `options={"typesense": {...}}` is merged into the schema entry:

```python
title = sift.TextField(options={"typesense": {"locale": "nl", "stem": True}})
```

## Ranking

Typesense ranks by its text match score.

| Query | Compiled to |
|---|---|
| Any | `query_by` the searched fields, `query_by_weights` = `boost × 10` (integers 0 to 127) |
| `Match`, any word | Typesense's default `drop_tokens_threshold`: all words first, dropping words only when nothing matches |
| `Match`, all words | `drop_tokens_threshold: 0` |
| `Match`, `Phrase` | `prefix: false` |
| `Phrase` | A quoted query |
| `Fuzzy` | `num_typos` (2, or the node's `distance`) |
| `Autocomplete` | `prefix: true` on every field, `drop_tokens_threshold: 0` |
| `Pinned` | Native `pinned_hits`, with `filter_curated_hits`, so pinned documents must pass the filters. Typesense keeps a pinned place for an id it doesn't show, so sift first looks up which pinned documents exist and pass the filters (one more request), and pins only those. |

Typo tolerance is on by default (`num_typos: 2`), even for `Match`.

Typesense has no per-query numeric scoring, so `boost()` raises `UnsupportedFeature`. Its own way is bucketed sorting by text match, then by a field, through `native()`:

```python
def popular_first(params):
    return {**params, "sort_by": "_text_match(buckets: 10):desc,popularity:desc"}
```

## Native, emulated, unsupported

| | What sift does | Cost |
|---|---|---|
| **Multi-select facets, ranges, stats** | Extra searches | In the same multi-search request |
| **Histograms** | Stats with the search, then range facets | A second request; at most 100 buckets |
| **"Did you mean"** | Reads which words typo-tolerant searches matched | One request |
| **More like this** | Reads the documents, searches their frequent words | One extra request |
| **Text variants** | Copied when indexing | Larger documents |
| **Hybrid search** | Native for `nearest_text()` on an engine-embedded field (keywords and the embedding in `query_by`, `alpha` as the ratio), without `order_by()` or a cursor; otherwise fused by sift | Fused: two searches |
| **Unsupported** | Combined text queries (`a \| b`); `boost()`; cursors and `scan()` (Typesense filters can't compare text values, which keyset paging needs); excluding by `startswith` or geo (filters have no NOT, so sift rewrites negations into opposite comparisons, and these have none); negation inside `match()` and excluding a `match()`; pinning ids containing `,` or that the id filter can't express; filtering by ids that are empty or `*`, contain a backtick, start or end with a space, or end with a backslash (deleting such documents still works, one request per id); filtering by a blank string; snapshots; custom analyzers | |
| **Limits** | At most 250 hits per page. No limit on paging depth. | |
| **Native** | Everything else, including pinning, range facets, stats, collapse (`group_by`), synonyms and stopwords (per-index sets), facet value search (`facet_query`), vectors (cosine or inner product) | |

Facets of a collapsed search are counted in separate queries, so they count documents, not groups, as on other backends.

## Engine features and how to reach them

| Feature | How |
|---|---|
| Per-field `locale`, `stem`, `infix`, `token_separators`, `symbols_to_index` | Field `options` or `collection_settings` |
| Typo settings, drop tokens, exhaustive search, `prioritize_*` | `native()` |
| Sorting by `_text_match` buckets, `_eval` | `native()`: `sort_by` |
| Override rules (curation by rule, dynamic filters) | Use sift curations, or `native()` |
| Auto-embedding | `options={"typesense": {"embed": ...}}` on a `VectorField`; see [Vectors](../../guides/vectors.md#2-the-engine-embeds) |
| Conversational and natural-language search, analytics rules, presets, scoped API keys | `backend.client`, the official `typesense` client |

## Next

- [Features per backend](index.md)
- [Meilisearch](meilisearch.md)
