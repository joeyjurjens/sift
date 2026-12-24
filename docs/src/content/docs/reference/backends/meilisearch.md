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

Meilisearch keeps both limits with the index, so run `sift setup` after changing them. Until then the index has its old limits. To verify a nonzero total below the configured limit, sift makes an extra request for the index's live pagination settings. Batches of a combined search share that read. A total at either limit has `total_is_exact=False`. If the server refuses access to settings (HTTP 403), ordinary searches still return hits with unverified totals. Grant `settings.get` for features that require exact counts.

If a selected value is missing from a facet, sift checks the server's facet limit once for the search. A shorter list means the value has no matches. At the limit, sift checks the server's paging limit too and fetches the field to count the missing values, one request per affected facet. This needs at most 10,000 documents and fewer than `max_total_hits` per request, or sift raises `UnsupportedFeature`. A default `Match` can drop words when filtered, so the recount may need every matching document, not just those with the selected value.

## How your index is stored

`sift setup` creates the index with the primary key `sift_key`, and sets these index settings:

| Setting | Value |
|---|---|
| `searchableAttributes` | The searchable fields, ordered by boost, highest first |
| `filterableAttributes` | The filterable and facetable fields, searchable keyword fields, plus `sift_key`, `_geo`, `_geojson` and, for nested fields, `sift_c_<field>`, `sift_v_<field>` and `sift_e_<field>.<sub-field>` |
| `sortableAttributes` | The sortable fields, plus `sift_key` and `_geo` |
| `rankingRules` | The default rules, with `sort` moved to the front and `exactness` moved before `wordPosition` |
| `synonyms`, `stopWords` | Your synonym and stopword rules |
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

[`boost_if()`](../../guides/conditional-ranking.md) promotes or demotes matches of a filter. Like `boost()`, it needs every match to rank the page.

Meilisearch doesn't compute a score with a formula. It ranks with a list of ranking rules: words, typo, proximity, attribute, sort and exactness. Each rule breaks ties left by the rule before it.

sift maps its ranking onto these rules:

- A field with a higher `boost` comes earlier in `searchableAttributes`, so matches in that field rank higher.
- `sort` is the first rule, so `order_by()` takes precedence over relevance, as on other backends. Relevance can only come last in an `order_by()`. `order_by(price.asc(), sift.score.desc())` works. Putting `score` before a field raises an exception.
- `Match` with any word uses `matchingStrategy: "last"`. When not every word matches, Meilisearch drops words from the end of the query.
- `Match` with all words, and `Autocomplete`, use `matchingStrategy: "all"`.
- Meilisearch always matches the last word of a query as a prefix. For `Match`, sift adds a trailing space to turn this off, so "sea" doesn't match "seaside". `Autocomplete` and `Match(prefix_last=True)` keep the prefix match.
- `exactness` comes before `wordPosition`, so a whole word ranks above words it only starts, wherever it stands in the field. Meilisearch's default ranks by word position first, so "Training runs" would come before "The night train" for "train". Servers with a single `attribute` rule instead of `attributeRank` and `wordPosition` keep their default order.
- Typo tolerance is always on. To tune or disable it, set `typoTolerance` in `index_settings`.

Meilisearch has no boosts per query, so sift ranks all matches for `boost()` (see [Ranking boosts](../../guides/relevance.md#ranking-boosts)). To rank by a sortable field such as popularity on the engine, add a ranking rule instead:

```python
"OPTIONS": {
    "index_settings": {
        "rankingRules": ["sort", "words", "typo", "proximity", "attribute", "popularity:desc", "exactness"],
    },
}
```

Take care when you override the settings that sift generates: `searchableAttributes`, `filterableAttributes`, `sortableAttributes` and `rankingRules`. Searches can fail if they don't match what sift expects. Keep `sort` as the first ranking rule.

## Native, emulated and unsupported features

| Feature | State | What sift does | Cost |
|---|---|---|---|
| Multi-select facets, ranges, stats | Emulated | Extra queries: one per selected facet, `facetStats`, and one count per range | Sent in the same multi-search request. Ranges also check the live paging limit. |
| Facet value search | Emulated | Reads the index's facet limit, then checks word starts against the distribution. If that is capped, counts the values in the matching documents. [Limits](../../guides/facets.md#searching-within-a-facets-values). | Up to three requests. Four when capped, fetching every match, up to 10,000 and below `max_total_hits`. If documents change meanwhile, it searches once more, then raises `UnsupportedFeature`. |
| Pinned results | Emulated | Fetches the pinned documents that pass the filters, then searches | One extra request, before the search |
| `match()` on nested fields | Emulated | Stores each element by position, and filters every position. See [Nested fields](#nested-fields). | One extra request, before the search. A larger index, and a filter that grows with the longest document. |
| Histograms | Emulated | Gets the bounds with the search, then counts each bucket | A second request and a check of the live paging limit. At most 100 buckets. |
| "Did you mean" | Emulated | Runs a typo-tolerant search per word, and reads which words the hits matched | One request |
| More like this | Emulated | Reads the documents, and searches for their most frequent words | One extra request |
| Text variants | Emulated | Copies the value when indexing | Larger documents |
| Custom analyzers | Emulated | Stores tokens in a filterable `sift_tokens_<field>` attribute. [Rebuild when adding an analyzer](../../guides/fields.md#text-fields). | Filter searches per field and sometimes per word, each fetching every match. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). |
| Keyword fields in text searches | Emulated | Filters by normalized value, checking the results in Python, and combines them with the word matches | One search per keyword field, fetching every match. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). |
| Snapshots | Emulated | Keeps ordered hits in the backend instance | Fetches all hits up front, below `max_total_hits` and at most 10,000 hits |
| Ranking boosts | Emulated | Ranks all matches by boosted score | Fetches up to 10,000 hits. Requires fewer than `max_total_hits` matches (999 or fewer by default). |
| Cursors over relevance, distance or pinned results | Emulated | The cursor holds the hit's position, and sift fetches the pages that cover it within `max_total_hits` | Extra requests when the position falls mid-page or near the limit |
| A number or share of the words (`Match(at_least=...)`) | Emulated | Searches each word separately and combines every match. Refuses the search when too many matches qualify on common words alone. [Limits](../../guides/searching.md#how-many-of-the-words-a-result-needs). | One request per 1,000 matches of a word, plus a search per 1,000 results for facets or field sorting. Words need fewer than `max_total_hits` matches (999 or fewer by default), or are looked up among those of the other words. |
| Combined text queries (`a \| b`, `a & b`, `~a`) | Emulated | Searches each query separately, then intersects, adds up or leaves out their matches. Looks up a query with too many matches among those of the others. [Limits](../../guides/searching.md#combining-text-queries). | One or more requests per query, and per word where any of several words may match, plus a search per 1,000 results for facets or field sorting. More than 10 words that must all match also take a request each, because Meilisearch ignores the words after the tenth. |
| Hybrid search | Native or emulated | Native (`hybrid.semanticRatio`) for text plus a vector, without `order_by()` or a cursor. Otherwise sift fuses two searches. | Native searches request the full ranking window (see below). When fused, two searches. |

Meilisearch caps range and histogram counts at the index's paging limit. If a bucket reaches that limit, sift raises `UnsupportedFeature`. Use narrower buckets or raise `max_total_hits` and run `sift setup`. The whole search can exceed the limit as long as each bucket stays below it. On nested fields, one value must be within both edges of a bucket. Empty lists and nulls don't count even when both ends are open.

Meilisearch can leave out semantic matches when asked for fewer hits. Native hybrid searches therefore request `max_total_hits` hits from the first page, even for a short page. Separate facet queries use the same window and return only ids.

When semantic search runs, Meilisearch counts candidates across the filtered documents, even beyond the page. A search with 1,200 candidates can therefore have three exact range counts of 400 each with the default `max_total_hits` of 1,000. Stats and ranges go with the search. Histogram buckets follow once their bounds are known.

For these numeric facets sift checks the server's paging limit. It raises `UnsupportedFeature` if a bucket reaches the limit, or if a full window contains no semantic hits: Meilisearch may have skipped semantic search because it already had enough good text matches. A bucket filter could then bring back semantic matches the search didn't count. This second check doesn't apply to `semantic_ratio=0`. With an engine embedder, sift also needs confirmation that embedding succeeded, since Meilisearch can fall back to text matches.

With `native()` the hook can change which documents match. In that case sift counts numeric facets over the actual matching ids in a follow-up request instead. This needs every match before collapsing: at most 10,000, fewer than `max_total_hits`, and an id filter of at most 500,000 bytes.

These features are native: text matching, typo tolerance, search box syntax (without `or`), per-field `language`, filters, geo filters, synonyms, stopwords, collapsing (`distinct`), cursors over field sorts, typo rules per index, dropping words when nothing matches and vector search (cosine only). A field's `language` changes how its words are split, but the words aren't stemmed.

When you combine `collapse()` with pins, sift groups the merged ranking so a pinned document and another from the same group never occupy two slots. This needs every match, up to 10,000 and fewer than the live `max_total_hits`. Facets still count the uncollapsed search. Grouping and facet lookups use the same [string comparisons](#string-filters) when sift combines several rankings or counts values from documents.

The pinned documents themselves must fit in the live result window. If Meilisearch returns fewer pins than requested and the lookup reaches that limit, sift raises `UnsupportedFeature`: a missing pin might belong at the front of the page.

On a pinned text search, facets include pins that pass the filters even if they don't match the words. sift counts the merged result ids, once per document. This needs fewer than 10,000 results and fewer than `max_total_hits`, including when each multi-select facet leaves out its own selection. The id filter must fit in 500,000 bytes. Pinning on a page without text doesn't need this extra count.

For `nearest()` and `nearest_text()` with facets or `collapse()`, sift reads the top `k` hits before grouping. It counts facets using those IDs because Meilisearch's semantic facet counts include documents beyond `k`. Each selected multi-select facet needs a separate ranking without its own selection. These searches require the neighbours to fit within `max_total_hits` and 10,000 hits, and the ID filter within 500,000 bytes.

These features are unsupported:

- text queries combined with vector queries, except through `hybrid()`;
- typo rules for one search (`Fuzzy(typos=...)`): Meilisearch keeps them per index;
- pinning vector search results, and sorting vector searches.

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
