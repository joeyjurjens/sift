---
title: Typesense
description: The Typesense backend's options, collection schema and ranking, and which features are native or emulated.
---

The Typesense backend supports Typesense 30 and later. Typesense is fast and tolerates typos. It has native pinning, range facets and grouping.

Install the client with the `typesense` extra, for example `pip install "python-sift[typesense]"`.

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
| `nodes` | `["http://localhost:8108"]` | The node URLs. |
| `api_key` | `""` | An admin API key. |
| `index_prefix` | `""` | A prefix for collection names. |
| `collection_settings` | `{}` | Extra [collection options](https://typesense.org/docs/latest/api/collections.html), such as `token_separators` and `symbols_to_index`. Used when a collection is created. |
| `client` | `{}` | Extra client configuration, such as `{"connection_timeout_seconds": 5}`. |
| `model_timeout` | `600` | How many seconds to wait for an embedding model to download. |

## How your index is stored

Each sift index is an alias that points at a collection named `<alias>__<random>`. A rebuild fills a new collection, then moves the alias to it.

Only fields that are searched, filtered, faceted or sorted are added to the collection schema. Every value is stored in the document.

Dates, datetimes and decimals also get a numeric field, `sift_n_<field>`. Geo points get a field named `sift_geo_<field>`.

The `sift_present` field lists the fields that have a value. `exists()` filters use it.

Keyword fields index ASCII punctuation as part of their words, using `symbols_to_index`, so `C++` and `C#` stay apart. Typesense still compares string filter values by their words. It ignores case, spaces between words and backticks. Facet values are cut to 255 characters.

Nested fields are stored flat, and their elements are also stored as an `object[]` field. Collections get `enable_nested_fields`. Adding the first nested field to an existing collection needs a rebuild.

`sift setup` adds new fields to the schema, and redefines changed fields in place. Typesense then re-indexes those fields.

A field's `options={"typesense": {...}}` is merged into its schema entry:

```python
import python_sift as sift

title = sift.TextField(options={"typesense": {"locale": "nl", "stem": True}})
```

## Ranking

[`boost_if()`](../../guides/conditional-ranking.md) promotes or demotes matches of a filter. Like `boost()`, it needs every match to rank the page.

Typesense ranks documents by its text match score.

| Query | Compiled to |
|---|---|
| Every text query | `query_by` lists the searched fields. `query_by_weights` is each field's boost times 10, as an integer from 0 to 127. |
| `Match`, any word | Typesense's default `drop_tokens_threshold`. It looks for all the words first, and drops words only when nothing matches. |
| `Match`, all words | `drop_tokens_threshold: 0` |
| `Match`, `Phrase` | `prefix: false` |
| `Phrase` | A quoted query |
| `Fuzzy` | `num_typos`: 2, or the [typo rules](../../guides/searching.md#typo-rules) as `num_typos`, `min_len_1typo`, `min_len_2typo` and the digit switches. In a profile, only fields matched despite typos get typos. |
| `Autocomplete` | `prefix: true` on every field, and `drop_tokens_threshold: 0` |
| `Pinned` | The native `pinned_hits`, with `filter_curated_hits`, so pinned documents must pass the filters |

Typo tolerance is on by default, with `num_typos: 2`. This also applies to `Match`.

Typesense keeps a pinned position for an id even when it doesn't return the document. sift therefore first looks up which pinned documents exist and pass the filters, and pins only those. This takes one extra request.

Typesense can't adjust scores by a number per query, so sift ranks all matches for `boost()` (see [Ranking boosts](../../guides/relevance.md#ranking-boosts)). Typesense's own approach is to sort by text match in buckets and then by a field. You can do this with `native()`:

```python
def popular_first(params):
    return {**params, "sort_by": "_text_match(buckets: 10):desc,popularity:desc"}
```

## Native, emulated and unsupported features

| Feature | State | What sift does | Cost |
|---|---|---|---|
| Multi-select facets, ranges, stats | Emulated | Runs extra searches | Sent in the same multi-search request |
| Facet value search | Emulated | Checks word starts against exhaustive facet counts | [One or two requests](../../guides/facets.md#searching-within-a-facets-values) |
| Histograms | Emulated | Gets stats with the search, then uses range facets | A second request. At most 100 buckets. |
| "Did you mean" | Emulated | Reads which words typo-tolerant searches matched | One request |
| More like this | Emulated | Reads the documents, and searches for their most frequent words | One extra request |
| Text variants | Emulated | Copies the value when indexing | Larger documents |
| Custom analyzers | Emulated | Stores tokens in a `sift_tokens_<field>` string array. [Rebuild when adding an analyzer](../../guides/fields.md#text-fields). | Filter searches per field and sometimes per word, each fetching up to 10,000 hits in batches of 250. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). |
| Snapshots | Emulated | Keeps ordered hits in the backend instance | Fetches up to 10,000 hits up front in pages of 250 |
| Keyword fields in text searches | Emulated | Checks the stored values against the normalized text and combines them with the word matches | A separate filter search per keyword field, up to 10,000 hits each in batches of 250. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). |
| Ranking boosts | Emulated | Ranks all matches by boosted score | Up to 10,000 hits fetched in batches of 250 |
| Cursors and `scan()` | Emulated | The cursor holds the hit's position, and sift fetches the pages that cover it | A second page when the position falls mid-page |
| A number or share of the words (`Match(at_least=...)`) | Emulated | Searches each typed word separately and combines every match. Refuses the search when too many matches qualify on common words alone. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). | Up to 10,000 hits per word in batches of 250, plus searches per 1,000 results for facets or field sorting |
| Combined text queries (`a \| b`, `a & b`, `~a`) | Emulated | Searches each query separately, then intersects, adds up or leaves out their matches. Looks up a query with too many matches among those of the others, except `Fuzzy`. [Limits](../../guides/searching.md#combining-text-queries). | One or more requests per query, and per word where any of several words may match, each fetching up to 10,000 hits in batches of 250, plus searches per 1,000 results for facets or field sorting |
| Hybrid search | Native or emulated | Native for `nearest_text()` on an engine-embedded field, without `order_by()` or a cursor. The keywords and the embedding go in `query_by`, and `alpha` sets the ratio. Otherwise sift fuses two searches. | When fused, two searches |

These features are native: pinned results, range facets, stats, collapsing (`group_by`), synonyms and stopwords (as sets per index), vector search (cosine or inner product), and everything not listed as emulated or unsupported.

A page holds at most 250 hits. Paging depth has no limit.

The facets of a collapsed search are counted in separate queries. They count documents, not groups, as on other backends.

Typesense can't run range facets on arrays. For ranges and histograms on nested fields, sift reads the matching documents' nested values in batches of 250, up to 10,000 documents. A document counts once per bucket, even if several elements match. To select a bounded range, declare the nested field `filterable=True` as well as `facetable=True`.

### Unsupported features

- Text queries combined with vector queries, except through `hybrid()`.
- Excluding by `startswith` or by a geo filter. Typesense filters have no NOT, so sift rewrites a negation into the opposite comparison, and these filters have no opposite.
- Negation inside `match()`, and excluding a `match()`.
- Excluding ranges or ordered comparisons on lists, including nested values. For example, a product with stocks 2 and 5 matches both `stock > 3` and `stock <= 3`, so swapping the comparison would give the wrong answer.
- Pinning ids that contain `,`, or that the id filter can't express.
- Filtering by ids that are empty or `*`, contain a backtick, start or end with a space, or end with a backslash. Deleting such documents still works, with one request per id.
- Filtering by a blank string.
- Words kept exact in typo rules (`Typos(exact=...)`).

## Engine features

| Feature | How to use it |
|---|---|
| Per-field `locale`, `stem`, `infix`; `token_separators`, `symbols_to_index` | Field `options`, or `collection_settings` |
| Typo settings, drop tokens, exhaustive search, the `prioritize_*` parameters | `native()` |
| Sorting by `_text_match` buckets, or by `_eval` | `native()`, setting `sort_by` |
| Override rules, such as curation by rule or dynamic filters | sift's curations, or `native()` |
| Auto-embedding | `options={"typesense": {"embed": ...}}` on a `VectorField`. See [Vectors](../../guides/vectors.md#2-the-engine-embeds). |
| Conversational and natural-language search, analytics rules, presets, scoped API keys | `backend.client`, the official `typesense` client |

## See also

- [Features per backend](index.md)
- [Meilisearch](meilisearch.md)
