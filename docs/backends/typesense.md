# Typesense

Fast, typo-tolerant search with native pinning, range facets and grouping.

## Configure

```python
{
    "BACKEND": "sift.backends.typesense.TypesenseBackend",
    "OPTIONS": {"nodes": ["http://localhost:8108"], "api_key": "..."},
}
```

| Option | Default | Meaning |
|---|---|---|
| `nodes` | `["http://localhost:8108"]` | Node URLs |
| `api_key` | | An admin API key |
| `index_prefix` | `""` | Prefix for collection names |
| `collection_settings` | `{}` | Extra [collection options](https://typesense.org/docs/latest/api/collections.html), used when a collection is created: `token_separators`, `symbols_to_index`, ... |
| `client` | `{}` | Extra client configuration, e.g. `{"connection_timeout_seconds": 5}` |

## How your index is stored

Each sift index is an **alias** pointing at a collection (`<alias>__<random>`). Rebuilds fill a new collection, then move the alias.

Only fields that are searched, filtered, faceted or sorted go into the schema; every value is stored anyway. Some values are also stored in hidden fields:
- **Dates, datetimes and decimals** get numeric `sift_n_<field>` fields.
- **Geo points** get `sift_geo_<field>`.
- **`sift_present`** lists the fields that have a value, which is how `exists` filters.

**Keyword fields** index ASCII punctuation as part of their words (`symbols_to_index`), so `C++` and `C#` stay apart. Typesense still compares string filters by their words, ignoring case, spaces between words and backticks; facet values come back cut to 255 characters.

**Per field**, `options={"typesense": {...}}` is merged into the schema entry: `locale`, `stem`, `infix`, `token_separators` and so on.

```python
title = sift.TextField(options={"typesense": {"locale": "nl", "stem": True}})
```

**Changing fields.** `setup` adds new fields and redefines changed ones in place. Typesense drops the field and re-indexes it.

## Text matching and ranking

Typesense ranks by its text match score.

| Query | Compiled to |
|---|---|
| any query | `query_by` the searched fields, with `query_by_weights` = `boost × 10` (integers 0–127) |
| `Match` OR | Typesense's default `drop_tokens_threshold`: all words first, dropping words only when nothing matches |
| `Match` AND | `drop_tokens_threshold: 0` |
| `Match`, `Phrase` | `prefix: false` |
| `Phrase` | a quoted query |
| `Fuzzy` | `num_typos` (2, or the node's `distance`) |
| `Autocomplete` | `prefix: true` on every field, `drop_tokens_threshold: 0` |
| `Pinned` | native `pinned_hits`, with `filter_curated_hits`, so pinned documents still have to pass the filters. Typesense keeps a pinned place for an id it doesn't show, so sift first looks up which pinned documents exist and pass the filters (one more request) and pins only those |

- **Typo tolerance** is on by default (Typesense's `num_typos: 2`), even for `Match`.
- **Synonyms and stopwords** are native, as per-index synonym and stopword sets that every collection is linked to.
- **Numeric ranking.** Typesense has no per-query numeric scoring, so `boost()` raises `UnsupportedFeature`. Its native way is bucketed sorting by text match, then by a field. Use it through `native()`:

  ```python
  def popular(params):
      return {**params, "sort_by": "_text_match(buckets: 10):desc,popularity:desc"}
  ```

## Native, emulated, unsupported

| | |
|---|---|
| **Emulated** | multi-select facets, range facets and stats (extra searches in the search's multi-search), histograms (stats with the search, then range facets in a second request; ≤ 100 buckets), "did you mean" (from the words typo-tolerant searches matched) |
| **Unsupported** | combined text queries (`a \| b`); `boost()`; cursors (Typesense filters can't compare text values, which keyset paging needs); excluding by `startswith` or geo (filters have no NOT, so sift rewrites negations into the opposite comparisons, and these have none); negations inside `match()` and excluding by `match()` (Typesense evaluates `!=` within an element over the whole document); pinning ids that contain `,` or that the id filter can't express (`pinned_hits` splits on commas and trims, and sift looks pins up with the id filter); filtering by ids that are empty or `*`, contain a backtick, start or end with a space or end with a backslash (the id filter can't express them; deleting such documents still works, one request per id); filtering by a blank string |
| **Limits** | at most 250 hits per page; no limit on paging depth |
| **Vectors** | cosine or inner product (`vec_dist`) |
| **Native** | everything else, including pinning, range facets, stats, collapse (`group_by`) |

Facets of a collapsed search are counted in separate queries, so they count documents, not groups, as on the other backends.

## Escape hatches

`search.native(hook)` receives the main query's parameters (a dict) and returns a modified copy. `backend.client` is the official `typesense` client.
