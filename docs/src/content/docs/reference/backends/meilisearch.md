---
title: Meilisearch
description: The Meilisearch backend's options, index settings and ranking rules, and which features are native or emulated.
---

The Meilisearch backend supports Meilisearch 1.x. Meilisearch is fast and tolerates typos, and needs little tuning.

Install the client with the `meilisearch` extra, for example `pip install "python-sift[meilisearch]"`.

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
| `url` | `"http://localhost:7700"` | The server URL. |
| `api_key` | None | An API key with rights to manage indexes and documents. |
| `index_prefix` | `""` | A prefix for index names. |
| `max_total_hits` | `1000` | How deep paging by page number can go. Sets `pagination.maxTotalHits`, unless `index_settings` does. |
| `max_values_per_facet` | `100` | The most values returned per facet. Sets `faceting.maxValuesPerFacet`, unless `index_settings` does. |
| `index_settings` | `{}` | Extra [index settings](https://www.meilisearch.com/docs/reference/api/settings), applied after sift's own. |
| `task_timeout` | `30` | How many seconds `WriteResult.wait()` waits for a write task. |

Meilisearch keeps both limits with the index, so run `sift setup` after changing them.

`max_total_hits` limits how deep someone can page, not how many documents are counted. Meilisearch cuts its own totals off there, but counts facet values in full. sift stores a `sift_all` attribute in every document and counts it, so totals, ranges and histograms are exact. After upgrading from a version without it, run `sift setup` before searching and `sift rebuild` to add it to existing documents. Until the rebuild, totals stop at `max_total_hits` with `total_is_exact=False`. The number of groups with `collapse()` also stops there.

## How your index is stored

`sift setup` creates the index with the primary key `sift_key`, and sets these index settings:

| Setting | Value |
|---|---|
| `searchableAttributes` | The searchable fields, ordered by boost, highest first |
| `filterableAttributes` | The filterable and facetable fields, searchable keyword fields, plus `sift_key`, `_geo`, `_geojson` and, for nested fields, `sift_c_<field>`, `sift_v_<field>` and `sift_e_<field>.<sub-field>` |
| `sortableAttributes` | The sortable fields, plus `sift_key` and `_geo` |
| `rankingRules` | The default rules, with `sort` moved to the front and `exactness` moved before `wordPosition`, and `<field>:desc` last for each [`PopularityField`](../../django/popularity.md) |
| `synonyms`, `stopWords` | Your synonym and stopword rules. Stopwords are left out however visitors capitalise them. |
| `localizedAttributes` | The fields that have a `language` |
| `embedders` | One embedder per vector field |

Dates, datetimes and decimals also get a numeric attribute, `sift_n_<field>`, so they can be filtered and sorted as numbers.

The first geo field is stored as `_geo`, and also as GeoJSON in `_geojson` for polygon filters. Meilisearch allows one geo point per document, so filtering or sorting by any other geo field raises `UnsupportedFeature`.

A rebuild fills a new index and then swaps it with the old one. It first waits for all its writes, however long they take. If one failed, the rebuild raises `BackendError`, the new index is deleted and the old one stays.

Writes are tasks. `WriteResult.wait()` waits for the task to finish, and raises an exception if the task failed.

### Nested fields

Meilisearch can't filter within one element of an array: it reads a list of variants as one list of colours and one list of sizes. For `match()`, sift stores the filterable and facetable sub-fields of each element a second time in `sift_e_<field>`, under the sub-field's name and the element's position. `sift_c_<field>` holds the number of elements, and `sift_v_<field>` lists the sub-fields stored this way. A `match()` then becomes the same conditions on position 0, or on position 1, and so on.

Meilisearch evaluates that filter itself, so totals, facets, paging and other filters work as in any search, and negation works inside and around `match()`. This is what it costs:

- **One extra request per search with `match()`.** sift first asks how many elements the longest document has, and whether every document has its elements stored. Searches without `match()` don't pay this.
- **A longer filter.** It repeats the conditions for every position in the longest document of the index, so one document with 500 variants makes every `match()` check 500 positions. sift raises `UnsupportedFeature` when the `match()` conditions of one search would take more than 500,000 bytes. With two short conditions, that is at about 4,000 elements in one document.
- **A larger index and slower writes.** Every position of every sub-field is a filterable attribute of its own.
- **A limit on elements.** Meilisearch holds 65,536 attributes per index. The longest document uses at least one for every combination of an element and a filterable or facetable sub-field. sift raises `DocumentError` for a document that goes over this limit on its own. If documents go over it together, their write task fails.

A document that gains elements between the two requests of a search can be judged without its newest elements in that one search.

Values compare as in [string filters](#string-filters), without regard to case. `hit.matched` and `pick_within()` use the same string equality for nested elements. A selection of `red` counts a product with both `Red` and `RED` once, and both matching variants appear in `hit.matched`.

An index filled before sift stored these elements needs a rebuild. So does an index that gains a nested field, or where a sub-field becomes filterable or facetable. This includes a sub-field made filterable in the admin. Until the rebuild, `sift setup` raises `ConfigurationError`, and so does the first write of each process, which runs the setup. Searches keep working, except that a `match()` on a sub-field some document lacks raises an error, so no results go missing silently.

If you set `filterableAttributes` in `index_settings`, include the attributes from the table above. Without them, `match()` raises an error.

On an index with a nested field `parts`, the names `sift_c_parts`, `sift_v_parts` and `sift_e_parts` are taken. A field of your own with such a name raises `ConfigurationError`.

### Document ids

A document id can be any text. sift stores the id in `sift_id`. The primary key, `sift_key`, spells the id using only `a-z`, `0-9` and `-`. Every other character, including capital letters and `_`, becomes `_` followed by its UTF-8 bytes in hex. For example, `Ab_` becomes `_41b_5f`. Id filters and the cursor tie-break use the key, so ids that differ only in case stay apart.

An id can be at most 468 characters long once it is spelled out. Writing a document with a longer id raises `DocumentError` before anything is written. Filtering by such an id raises `UnsupportedFeature`, and deleting it does nothing.

### String filters

Meilisearch compares string filter values without regard to case or surrounding spaces, and only compares their first 468 bytes after Unicode normalization. Its facets group those spellings too. If one document has `Acme` and another has `acme`, selecting `acme` shows one selected bucket, `acme (2)`, even if the engine calls it `Acme`. A document that has both spellings counts once.

Meilisearch doesn't index empty strings as filter values. Filtering by an empty string raises `UnsupportedFeature`.

## Ranking

Meilisearch doesn't compute a score with a formula. It ranks with a list of ranking rules: words, typo, proximity, attribute, sort and exactness. Each rule breaks ties left by the rule before it.

sift maps its ranking onto these rules:

- A field with a higher `boost` comes earlier in `searchableAttributes`, so matches in that field rank higher.
- `sort` is the first rule, so `order_by()` takes precedence over relevance, as on other backends. Relevance can only come last in an `order_by()`. `order_by(price.asc(), sift.score.desc())` works. Putting `score` before a field raises an exception.
- `Match` with any word uses `matchingStrategy: "last"`. When not every word matches, Meilisearch drops words from the end of the query.
- `Match` with all words, and `Autocomplete`, use `matchingStrategy: "all"`.
- Meilisearch always matches the last word of a query as a prefix. For `Match`, sift adds a trailing space to turn this off, so "sea" doesn't match "seaside". `Autocomplete` and `Match(prefix_last=True)` keep the prefix match.
- `exactness` comes before `wordPosition`, so a whole word ranks above words it only starts, wherever it stands in the field. Meilisearch's default ranks by word position first, so "Training runs" would come before "The night train" for "train". Servers with a single `attribute` rule instead of `attributeRank` and `wordPosition` keep their default order.
- Typo tolerance is always on. To tune or disable it, set `typoTolerance` in `index_settings`.

### Boosts

`boost_if()` and `boost_exact()` multiply the ranking score of the documents that match a condition. sift sends one query for each factor the conditions can multiply to, over documents that no other query has, with that factor as the query's weight, and merges the hits. This is a federated search of its own, sent together with the queries that count facets.

This takes no extra round of requests, with three exceptions that each add one: conditions with `match()`, nearest-vector searches, and later pages without search words on an index that ranks by a field, such as a `PopularityField`. Boosting a nearest-vector search needs a `k` of at most `max_total_hits`.

A search takes at most 5 different conditions, which makes at most 32 queries. More raise `UnsupportedFeature`. Without text there is no score to multiply, so on an index whose ranking rules read a field (below), `boost_if()` without text can't be combined with `collapse()` or follow another `order_by()` field. sift raises `UnsupportedFeature` for that. Search for text, or drop `collapse()` or `order_by()`.

`boost()` and `boost_distance()` raise `UnsupportedFeature`: Meilisearch ranks by a number or a date through the ranking rules of the index, not per search. To let a sortable field such as popularity decide between equally good matches, add it to the ranking rules. This works over all matches and costs no extra request:

```python
"OPTIONS": {
    "index_settings": {
        "rankingRules": ["sort", "words", "typo", "proximity", "attribute", "popularity:desc", "exactness"],
    },
}
```

An index with a [`PopularityField`](../../django/popularity.md) gets this rule without settings: sift adds `<field>:desc` as the last ranking rule. Rules you set in `index_settings["rankingRules"]` replace sift's, popularity included, so add the field there yourself. Existing indexes get the rule when you run `sift setup`.

### Overriding the settings

Take care when you override the settings that sift generates: `searchableAttributes`, `filterableAttributes`, `sortableAttributes` and `rankingRules`. Searches can fail if they don't match what sift expects. Keep `sort` as the first ranking rule.

## Native, emulated and unsupported features

| Feature | State | What sift does | Cost |
|---|---|---|---|
| Multi-select facets, ranges, stats | Emulated | Extra queries: one per selected facet, `facetStats`, and one count per range | Sent in the same multi-search request |
| Facet value search | Emulated | Checks word starts among the `max_values_per_facet` most frequent values. If there are more, also asks the engine for values that start with the text. | One request, or two |
| Pinned results | Emulated | Fetches the pinned documents that pass the filters beside the search | One extra request |
| `match()` on nested fields | Emulated | Stores each element by position, and filters every position. See [Nested fields](#nested-fields). | One extra request, before the search. A larger index, and a filter that grows with the longest document. |
| Histograms | Emulated | Gets the bounds with the search, then counts each bucket | A second request. At most 100 buckets. |
| "Did you mean" | Emulated | Runs a typo-tolerant search per word, and reads which words the hits matched | One request |
| More like this | Emulated | Reads the documents, and searches for their most frequent words | One extra request |
| Text variants | Emulated | Copies the value when indexing | Larger documents |
| Custom analyzers | Emulated | Stores tokens in a filterable `sift_tokens_<field>` attribute and finds them with a filter. [What that means for matching](../../guides/fields.md#text-fields). Rebuild when adding an analyzer. | One or two extra requests |
| Keyword fields in text searches | Emulated | Finds the normalized value with a filter and puts those documents first | One extra request, and another for values that start with the text |
| Cursors over relevance, distance or pinned results | Emulated | The cursor holds the hit's position, and sift fetches the pages that cover it within `max_total_hits` | Extra requests when the position falls mid-page or near the limit |
| Hybrid search | Emulated | Fuses a text search and a vector search | [Two searches, sometimes a third](../../guides/vectors.md) |

On nested fields, one value must be within both edges of a bucket. Empty lists and nulls don't count even when both ends are open.

These features are native: text matching, typo tolerance, search box syntax (without `or`), per-field `language`, filters, geo filters, `boost_if()` and `boost_exact()` (see [Boosts](#boosts)), synonyms, stopwords, collapsing (`distinct`), cursors over field sorts, typo rules per index, dropping words when nothing matches and vector search (cosine only). A field's `language` changes how its words are split, but the words aren't stemmed.

Facets of a collapsed search count documents, not groups. Grouping and facets use the same [string comparisons](#string-filters).

You can pin fewer than `max_total_hits` documents. Pinned documents that pass the filters count in facets, even if they don't match the words.

For `nearest()` and `nearest_text()` with facets or `collapse()`, sift reads the ids of the `k` neighbours and counts those, because Meilisearch's own counts include documents beyond `k`. This takes two or three requests, and two more per multi-select facet with a selection. `k` can be at most `max_total_hits`.

These features are unsupported:

- `boost()` and `boost_distance()`;
- `Match(at_least=...)`, and text queries combined with `&`, `|` or `~`;
- phrases in a field with an analyzer;
- snapshots;
- typo rules for one search (`Fuzzy(typos=...)`): Meilisearch keeps them per index;
- sorting vector searches.

## Engine features

| Feature | How to use it |
|---|---|
| Ranking rules, custom ranking | `index_settings={"rankingRules": [...]}` |
| Typo tolerance, separators, dictionary, proximity precision, search cutoff | `index_settings` |
| The `frequency` matching strategy, ranking score threshold, score details, match positions | `native()`, adding the parameter |
| AI embedders: Hugging Face, OpenAI, Ollama, REST | `options={"meilisearch": {"embedder": ...}}` on a `VectorField`. See [Vectors](../../guides/vectors.md#2-the-engine-embeds). |
| Federated multi-search | Not used. `MultiSearch` merges results with rank fusion on every backend. |
| Tenant tokens, keys, dumps, snapshots | `backend.client`, the official `meilisearch` client |

This hook asks Meilisearch for the positions of the matches:

```python
def with_positions(params):
    return {**params, "showMatchesPosition": True}


ProductIndex.search("kettle").native(with_positions)
```

## See also

- [Features per backend](index.md)
- [Typesense](typesense.md)
