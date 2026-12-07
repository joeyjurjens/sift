---
title: Meilisearch
description: Meilisearch 1.x - options, index settings, ranking rules, and what's native or emulated.
---

Fast, typo-tolerant search with little tuning.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
    },
}
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:7700"` | Server URL |
| `api_key` | | An API key with index and document rights |
| `index_prefix` | `""` | Prefix for index names |
| `max_total_hits` | `1000` | How deep page numbers go (`pagination.maxTotalHits`) |
| `max_values_per_facet` | `100` | `faceting.maxValuesPerFacet` |
| `index_settings` | `{}` | Extra [index settings](https://www.meilisearch.com/docs/reference/api/settings), applied after sift's own |
| `task_timeout` | `30` | Seconds `WriteResult.wait()` waits for a write task |

## How your index is stored

`sift setup` creates the index (primary key `sift_key`) and sets:

| Setting | From |
|---|---|
| `searchableAttributes` | Searchable fields, ordered by boost, highest first |
| `filterableAttributes` | Filterable and facetable fields, plus `sift_key`, `_geo` and `_geojson` |
| `sortableAttributes` | Sortable fields, plus `sift_key` and `_geo` |
| `rankingRules` | The default rules, with `sort` moved first |
| `synonyms`, `stopWords` | Your synonym and stopword rules |
| `localizedAttributes` | Fields with a `language` |
| `embedders` | One per vector field |

- Dates, datetimes and decimals also get numeric `sift_n_<field>` attributes, so they filter and sort as numbers.
- The first geo field is stored as `_geo`, and as GeoJSON in `_geojson` for polygons. Meilisearch has one geo point per document, so filters and sorting on other geo fields raise `UnsupportedFeature`.
- Document ids can be any text. The id is stored in `sift_id`; the primary key `sift_key` spells it in `a-z 0-9 -`, with every other character (capitals and `_` included) as `_` plus its UTF-8 bytes in hex: `Ab_` becomes `_41b_5f`. Id filters and the cursor tie-break use the key, so ids that differ only in case stay apart.
- An id longer than 468 characters once spelled out can't be stored: writing it raises `DocumentError` (before anything is written), filtering by it raises `UnsupportedFeature`, and deleting it does nothing.
- String filters compare values the way Meilisearch does: ignoring case and surrounding spaces, and only their first 468 bytes. Filtering by an empty string raises `UnsupportedFeature`, since Meilisearch doesn't index empty strings as filter values.
- A rebuild fills a new index and swaps it with the old one.
- Writes are tasks. `WriteResult.wait()` waits for the task and raises if it failed.

## Ranking

Meilisearch ranks with ranking rules, not a score formula: words, typo, proximity, attribute, sort and exactness, each a tie-breaker for the one before.

- **Boosts become attribute order.** A field with a higher `boost` comes earlier in `searchableAttributes`, so matches there rank higher.
- **`sort` is the first rule**, so `order_by()` wins over relevance, as on other backends. Relevance can only come last in an `order_by()`: `order_by(price.asc(), sift.score.desc())` works; `score` before a field raises.
- **`Match` with any word** uses `matchingStrategy: "last"`: when not every word matches, Meilisearch drops words from the end.
- **`Match` with all words and `Autocomplete`** use `matchingStrategy: "all"`.
- **Prefixes.** Meilisearch always matches the last word as a prefix. For `Match`, sift adds a trailing space to turn that off, so "sea" doesn't match "seaside". `Autocomplete` keeps it.
- **Typo tolerance** is always on. Tune or disable it with `index_settings={"typoTolerance": {...}}`.

Meilisearch has no per-query boosts, so `boost()` raises `UnsupportedFeature`. Rank by popularity with a ranking rule instead, on a sortable field:

```python
"OPTIONS": {
    "index_settings": {
        "rankingRules": ["sort", "words", "typo", "proximity", "attribute", "popularity:desc", "exactness"],
    },
}
```

Be careful overriding the settings sift generates (`searchableAttributes`, `filterableAttributes`, `sortableAttributes`, `rankingRules`): searches can fail. Keep `sort` first.

## Native, emulated, unsupported

| | What sift does | Cost |
|---|---|---|
| **Multi-select facets, ranges, stats** | Extra queries: one per selected facet, `facetStats`, one count per range | In the same multi-search request |
| **Pinned results** | Fetches the pinned documents that pass the filters, then searches | One extra request, before the search |
| **Histograms** | Bounds with the search, then a count per bucket | A second request; at most 100 buckets |
| **"Did you mean"** | A typo-tolerant search per word, reading which words the hits matched | One request |
| **More like this** | Reads the documents, searches their frequent words | One extra request |
| **Text variants** | Copied when indexing | Larger documents |
| **Hybrid search** | Native (`hybrid.semanticRatio`) for text plus a vector without `order_by()` or a cursor; otherwise fused by sift | Fused: two searches |
| **Unsupported** | `match()` on nested fields; combined text queries (`a \| b`); `boost()`; cursors over relevance or distance; cursors over pinned searches; pinning vector results; sorting vector searches; snapshots; custom analyzers | |
| **Native** | Text, typo tolerance, search box syntax (no `or`), per-field `language` (words split for it, not stemmed), filters, geo, synonyms, stopwords, collapse (`distinct`), cursors over field sorts, facet value search, vectors (cosine only) | |

## Engine features and how to reach them

| Feature | How |
|---|---|
| Ranking rules, custom ranking | `index_settings={"rankingRules": [...]}` |
| Typo tolerance, separators, dictionary, proximity precision, search cutoff | `index_settings` |
| Matching strategy `frequency`, ranking score threshold, score details, match positions | `native()`: add the parameter |
| AI embedders (Hugging Face, OpenAI, Ollama, REST) | `options={"meilisearch": {"embedder": ...}}` on a `VectorField`; see [Vectors](../../guides/vectors.md#2-the-engine-embeds) |
| Federated multi-search | Not used: `MultiSearch` merges with rank fusion on any backend |
| Tenant tokens, keys, dumps, snapshots | `backend.client`, the official `meilisearch` client |

```python
def with_positions(params):
    return {**params, "showMatchesPosition": True}


ProductIndex.search("kettle").native(with_positions)
```

## Next

- [Features per backend](index.md)
- [Typesense](typesense.md)
