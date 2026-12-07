# Meilisearch

Fast, typo-tolerant search with very little tuning.

## Configure

```python
{
    "BACKEND": "sift.backends.meilisearch.MeilisearchBackend",
    "OPTIONS": {"url": "http://localhost:7700", "api_key": "..."},
}
```

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:7700"` | Server URL |
| `api_key` | | An API key with index and document rights |
| `index_prefix` | `""` | Prefix for index names |
| `max_total_hits` | `1000` | How deep page numbers can go (Meilisearch's `pagination.maxTotalHits`) |
| `max_values_per_facet` | `100` | `faceting.maxValuesPerFacet` |
| `index_settings` | `{}` | Extra [index settings](https://www.meilisearch.com/docs/reference/api/settings), applied last: `typoTolerance`, `separatorTokens`, `dictionary`, `proximityPrecision`, `localizedAttributes`, `rankingRules`, ... |
| `task_timeout` | `30` | Seconds `WriteResult.wait()` waits for a write task |

## How your index is stored

`setup` creates the index (primary key `sift_key`) and sets:

| Setting | From |
|---|---|
| `searchableAttributes` | searchable fields, **ordered by boost**, highest first |
| `filterableAttributes` | filterable and facetable fields (plus `sift_key`, `_geo` and `_geojson`) |
| `sortableAttributes` | sortable fields (plus `sift_key` and `_geo`) |
| `rankingRules` | the server's default rules, with `sort` moved first |
| `synonyms`, `stopWords` | the admin-managed synonym rules and stopword lists (django-sift), or `sift.query.synonyms` / `sift.query.stopwords` sources |
| `embedders` | a `userProvided` embedder per vector field |

Some values are also stored in hidden attributes:
- **Dates, datetimes and decimals** get numeric `sift_n_<field>` attributes, so they filter and sort as numbers.
- **The first geo field** is stored as `_geo`, and as a GeoJSON point in `_geojson` for polygon filters. Meilisearch has one geo point per document, so geo filters and sorting on other geo fields raise `UnsupportedFeature`. Documents indexed before polygon support lack `_geojson`; rebuild the index to filter them by polygon.

**Document ids** can be any text. The id is stored in `sift_id`; the primary key is `sift_key`, the id spelled in `a-z 0-9 -` with every other character (capitals and `_` included) as `_` plus its UTF-8 bytes in hex: `Ab_` is `_41b_5f`. Meilisearch only takes `a-z A-Z 0-9 - _` in a key, and compares strings in filters without case, so id filters and the cursor tie-break use the key, and ids that differ only in case stay apart. An id longer than 468 characters once spelled out can't be stored: writing it raises `DocumentError` (before anything is written), filtering by it `UnsupportedFeature`, and deleting it does nothing.

**String filters** compare values the way Meilisearch does: without case and surrounding spaces, and by their first 468 bytes. Filtering by an empty string raises `UnsupportedFeature`, since Meilisearch doesn't index empty strings as filter values.

## Text matching and ranking

Meilisearch ranks with its **ranking rules**, not with a score formula. The rules are words, typo, proximity, attribute, sort and exactness, applied in turn as tie-breakers.

**What sift chooses:**
- **Boosts become attribute order.** Meilisearch has no numeric field weights; a field with a higher `boost` comes earlier in `searchableAttributes`, so matches there rank higher.
- **`sort` is the first ranking rule**, so `order_by()` wins over relevance, as on the other backends. Relevance can only come last in an `order_by()`: `order_by(price.asc(), score.desc())` works, but `score` before a field raises.
- **`Match` OR** uses `matchingStrategy: "last"`: when not every word can match, Meilisearch drops words from the end of the query until something does. That's Meilisearch's own notion of "any word".
- **`Match` AND and `Autocomplete`** use `matchingStrategy: "all"`.
- **Prefix matching.** Meilisearch always matches the last word as a prefix. For `Match`, sift adds a trailing space to turn that off, so `"sea"` doesn't match "seaside"; `Autocomplete` keeps it.
- **Typo tolerance is always on.** `Fuzzy` is a plain query. Tune it, or turn it off, with `index_settings={"typoTolerance": {...}}`.

**What you can change:** any setting through `index_settings`, which is applied after sift's own. Be careful with the ones sift generates (`searchableAttributes`, `filterableAttributes`, `sortableAttributes`, `rankingRules`): overriding them can make searches fail.

Changing `rankingRules` is how you rank by popularity on Meilisearch, which has no per-query boosts:

```python
"index_settings": {
    "rankingRules": ["sort", "words", "typo", "proximity", "attribute", "popularity:desc", "exactness"],
},
# popularity must be a sortable field
```

## Native, emulated, unsupported

| | |
|---|---|
| **Emulated, in the same multi-search request** | multi-select facets, range facets and stats (`facetStats` and a count query per range) |
| **Emulated, with another multi-search request** | pinned results (one before the search), histograms (bounds with the search, then a count query per bucket; ≤ 100 buckets), "did you mean" (which words typo-tolerant searches matched) |
| **Unsupported** | `match()` on nested fields (filters can't target one array element); combined text queries (`a \| b`): one query string per search; `boost()`; cursors over relevance-ordered searches; cursors over distance sorts; pinning vector results; cursors over pinned searches; sorting nearest-vector searches |
| **Vectors** | cosine similarity only (Meilisearch's `userProvided` embedders) |
| **Native** | everything else, including synonyms, stopwords, collapse (`distinct`), cursors over field sorts and facet value search (the facet-search API, for text and keyword fields) |

Writes are tasks: `WriteResult.wait()` waits for the task and raises if it failed.

## Escape hatches

`search.native(hook)` receives the main query's parameters (a dict) and returns a modified copy:

```python
def matches(params):
    return {**params, "showMatchesPosition": True}
```

`backend.client` is the official `meilisearch` client.
