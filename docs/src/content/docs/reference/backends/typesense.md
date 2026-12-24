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
| `vector_ef` | `100` | How many candidates a vector search looks at. Higher finds more of the true nearest documents and takes longer. |
| `model_timeout` | `600` | How many seconds to wait for an embedding model to download. |

## How your index is stored

Each sift index is an alias that points at a collection named `<alias>__<random>`. A rebuild fills a new collection, then moves the alias to it.

Only fields that are searched, filtered, faceted or sorted are added to the collection schema. Every value is stored in the document.

Dates, datetimes and decimals also get a numeric field, `sift_n_<field>`. Geo points get a field named `sift_geo_<field>`.

The `sift_present` field lists the fields that have a value. `exists()` filters use it.

Keyword fields index ASCII punctuation as part of their words, using `symbols_to_index`, so `C++` and `C#` stay apart. Typesense still compares string filter values by their words. It ignores case, spaces between words and backticks. Facet values are cut to 255 characters.

Nested fields are stored flat, and their elements are also stored as an `object[]` field. Collections get `enable_nested_fields`. For `match()` and `pick_within()`, each element's keyword, boolean and integer values are also stored in every combination, in a `sift_match_<field>_…` string array. Finding a red M is then an ordinary, fast filter. This covers equal values, `any_of()`, `&` and `|` on nested fields with up to five such sub-fields. Other conditions, such as `stock > 0`, use Typesense's own nested filter, which gets slower as more products match.

Adding the first nested field to an existing collection, or a filterable or facetable sub-field to a nested field, needs `sift rebuild`. So does upgrading a collection with nested fields from a version without these combinations. `sift setup` says so.

`sift setup` adds new fields to the schema, and redefines changed fields in place. Typesense then re-indexes those fields.

A field's `options={"typesense": {...}}` is merged into its schema entry:

```python
import python_sift as sift

title = sift.TextField(options={"typesense": {"locale": "nl", "stem": True}})
```

## Ranking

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

### Boosts

Typesense packs how well a document matches into one number, so sift can't multiply it. A boost orders the documents that match equally well instead, and never lifts a weaker match over a better one. A search then sorts by these keys, in this order:

| Sort key | Made from |
|---|---|
| Relevance | The text match, when the search has text |
| The conditions | `boost_if()` and `boost_exact()`. A document gets the product of the factors of the conditions it meets, and a higher product comes first. |
| The value | One `boost()` or `boost_distance()`, ordered by the value or by distance itself. Its `weight` and `half_life` make no difference. |

Typesense sorts by at most 3 keys, and every other `order_by()` field takes one. A search takes at most 5 different conditions, with 50 comparisons in all (an `any_of()` counts as one), and one boost by value, and `startswith()` can't be a condition, because Typesense only tests a few of the values a prefix stands for when it sorts. sift raises `UnsupportedFeature` for these before it sends anything. Without text, the boosts order all results. For `nearest()`, the `k` nearest vectors are ordered by the boosts first and by distance after that.

A search sorted by fields alone, without relevance, doesn't use its boosts.

Many matches get the same score, so a field can also decide between them without a boost:

```python
ProductIndex.search("shirt").order_by(sift.score.desc(), ProductIndex.popularity.desc())
```

An index with a [`PopularityField`](../../django/popularity.md) does this for text searches: it orders matches that are equally good by popularity.

## Native, emulated and unsupported features

| Feature | State | What sift does | Cost |
|---|---|---|---|
| Multi-select facets, ranges, stats | Emulated | Runs extra searches | Sent in the same multi-search request |
| Facet value search | Emulated | Checks word starts among the 1,000 most frequent values, or 10,000 when those don't settle the order | One request, or two |
| Histograms | Emulated | Gets stats with the search, then uses range facets | A second request. At most 100 buckets. |
| "Did you mean" | Emulated | Reads which words typo-tolerant searches matched | One request |
| More like this | Emulated | Reads the documents, and searches for their most frequent words | One extra request |
| Text variants | Emulated | Copies the value when indexing | Larger documents |
| Custom analyzers | Emulated | Stores tokens in a `sift_tokens_<field>` string array and finds them with a filter. [What that means for matching](../../guides/fields.md#text-fields). Rebuild when adding an analyzer. | One or two extra requests |
| Keyword fields in text searches | Emulated | Finds the normalized value with a filter and puts those documents first | One extra request, and another for values that start with the text |
| Cursors and `scan()` | Emulated | The cursor holds the hit's position, and sift fetches the pages that cover it | A second page when the position falls mid-page |
| Hybrid search | Native or emulated | Native for `nearest_text()` on an engine-embedded field, without `order_by()` or a cursor. The keywords and the embedding go in `query_by`, and `alpha` sets the ratio. Otherwise sift fuses two searches. | When fused, two searches |

These features are native: pinned results, ordering by boosts (see [Boosts](#boosts)), range facets, stats, collapsing (`group_by`), synonyms and stopwords (as sets per index), vector search (cosine or inner product), and everything not listed as emulated or unsupported.

A page holds at most 250 hits. Paging depth has no limit.

sift counts the groups of a collapsed search itself, in the same round of requests, so totals are exact. The exception is `nearest()` with a `native()` hook. A document without a value is a group of its own. The facets of a collapsed search are counted in separate queries. They count documents, not groups, as on other backends.

Typesense can't run range facets on arrays. For ranges and histograms on list and nested fields, sift counts each bucket with a filter, in the same multi-search request. A document counts once per bucket, even if several elements match.

### Unsupported features

- More than one `boost()` or `boost_distance()` in a search, more than 5 conditions, and `startswith()` as a condition.
- `Match(at_least=...)`, and text queries combined with `&`, `|` or `~`.
- Phrases in a field with an analyzer.
- Snapshots.
- Excluding by a geo filter. Typesense filters have no NOT, so sift rewrites a negation into the opposite comparison, and these filters have no opposite.
- Negation inside `match()`, and excluding a `match()` with other conditions than equal values.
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
