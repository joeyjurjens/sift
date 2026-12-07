---
title: Elasticsearch and OpenSearch
description: Elasticsearch 9 and OpenSearch 2/3 - options, mappings, analyzers, ranking, and what's native or emulated.
---

The two share a query language and most of sift's implementation. Each backend adds its own client.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",  # or ...opensearch.OpenSearchBackend
        "OPTIONS": {
            "hosts": ["http://localhost:9200"],
            "index_prefix": "myproject-",
            "index_settings": {"number_of_replicas": 1},
            "client": {"api_key": "..."},
        },
    },
}
```

Install `django-sift[elasticsearch]` or `[opensearch]` (`python-sift[...]` without Django).

## Options

| Option | Default | Meaning |
|---|---|---|
| `hosts` | `["http://localhost:9200"]` | Node URLs |
| `index_prefix` | `""` | Prefix for every index name, to share a cluster |
| `index_settings` | `{}` | Settings for created indexes: shards, replicas, `max_result_window`, `analysis` |
| `client` | `{}` | Extra client arguments: `api_key`, `basic_auth`, TLS. For AWS SigV4 on OpenSearch: `http_auth` and `connection_class`. |
| `model_timeout` | `600` | OpenSearch: seconds to wait for an embedding model to deploy |

## How your index is stored

Each sift index is an alias (`<prefix><index name>`) pointing at a physical index (`<alias>-<random>`). A rebuild fills a new physical index, moves the alias atomically, and deletes the old one.

| Field | Mapping |
|---|---|
| `TextField` | `text` (the `standard` analyzer), or `search_as_you_type` with `autocomplete=True` |
| `KeywordField` | `keyword`, with `ignore_above: 8191` |
| `IntegerField` | `long` |
| `FloatField`, `DecimalField` | `double` |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `date` |
| `GeoPointField` | `geo_point` |
| `VectorField` | Elasticsearch: `dense_vector`. OpenSearch: `knn_vector` (Lucene HNSW), with `index.knn: true`. |
| `NestedField` | `nested`, with `include_in_root` so plain filters and facets work without `match()` |

- The mapping is `dynamic: false`, so only declared fields are indexed.
- Document ids are at most 512 bytes (UTF-8). A longer one raises `DocumentError` before any document of the batch is written; deleting one does nothing.
- Keyword values longer than 8191 characters are kept in the document but not indexed, so they can't be filtered, faceted or sorted by. (Lucene refuses terms over 32766 bytes, which would reject the whole document.)
- A text variant (`title_words = TextField(variant_of="title")`) is a multi-field of its source, plus an `alias` field, so documents carry the title once.
- `sift setup` adds new fields in place. Changing a field's type or analyzer can't be done to an existing index; `setup` raises `ConfigurationError` and says to rebuild.
- Elasticsearch 9 leaves vectors out of `_source` by default. sift keeps them (`index.mapping.exclude_source_vectors: false`) so `hit.doc` is complete. Override it in `index_settings` to save space.

## Text analysis

Text fields use the `standard` analyzer: Unicode tokenizing and lowercasing, no stemming, no stopwords. Three ways to change that:

1. `language="nl"` on the field uses the language's built-in analyzer.
2. An `analyzer` from `python_sift.text.analysis`, or one picked in the search console, becomes a custom analyzer named `sift_<name>` (plus `sift_<name>_search` when searches skip steps).
3. Engine `options`, with the client's DSL helpers. sift adds their definitions to the index's `analysis` settings:

```python
from elasticsearch.dsl import analyzer, token_filter

dutch_text = analyzer(
    "dutch_text",
    tokenizer="standard",
    filter=[
        "lowercase",
        "asciifolding",
        token_filter("nl_stem", "stemmer", language="dutch"),
    ],
)


class ArticleIndex(sift.ModelIndex):
    body = sift.TextField(options={"elasticsearch": {"analyzer": dutch_text}})

    class Meta:
        model = Article
```

This works for `analyzer`, `search_analyzer`, `search_quote_analyzer` and `normalizer`, also inside multi-fields. You can also define analyzers as JSON in `index_settings["analysis"]` and name them; definitions there win. Changing an analyzer needs a rebuild.

`backend.analyze(ArticleIndex, "body", "De huizen")` returns the tokens Elasticsearch makes, through its analyze API.

## Ranking

BM25, the engine's default. sift doesn't change it. Per field, `options={"elasticsearch": {"similarity": "boolean"}}`; for the whole index, `index_settings={"index.similarity.default": {...}}`.

| Query | Compiled to |
|---|---|
| `Match` | `multi_match`, type `most_fields`, with the operator and the fields' boosts (`title^3`) |
| `Phrase` | `multi_match`, type `phrase` |
| `Fuzzy` | `multi_match` `most_fields` with `fuzziness: "AUTO"`, or the node's `distance` |
| `Autocomplete` | `multi_match`, type `bool_prefix`, over the `search_as_you_type` subfields |
| `Pinned` | Elasticsearch: the native `pinned` query. OpenSearch: constant-score clauses that outrank everything. |
| `boost()` | `function_score`: `field_value_factor` (`ln1p`) for numbers, `exp` decay for dates |
| `nearest()` | The `knn` query, with the search's filters inside it |

## Filters, facets, highlighting

- Filters go in the `bool` query's `filter` context, so they never affect scores.
- Multi-select facets use `post_filter` and a filtered aggregation per facet.
- Facets map to `terms`, `histogram`/`date_histogram`, `range` and `stats` aggregations.
- Highlighting uses the default highlighter over whole fields; sift cuts snippets itself.
- Collapse uses `collapse`, with a `cardinality` aggregation for the group count, which is approximate. Documents without a value form one group.
- "Did you mean" uses the term suggester.

## Limits and visibility

- **Paging depth:** `max_result_window`, 10,000 by default. Raise it in `index_settings`. Deeper pages raise `UnsupportedFeature`. Cursors use `search_after` and have no limit.
- **Visibility:** writes are searchable after a refresh, normally within a second. `WriteResult.wait()` refreshes.

## Native, emulated, unsupported

| | |
|---|---|
| **Emulated** | Synonyms and stopwords (in the query), search box syntax, hybrid search on Elasticsearch (two searches fused), pinned results on OpenSearch (constant scores), keyword and normalized variants (copied when indexing) |
| **OpenSearch native hybrid** | A `hybrid` query with a normalization pipeline in the request, when `semantic_ratio` is strictly between 0 and 1 and there's no sorting, cursor, collapsing or boost |
| **Unsupported** | Engine-embedded vectors on Elasticsearch (its inference API needs a paid licence; use a Python embedder) |
| **Native** | Everything else, including snapshots (point in time), more like this, facet value search and `match()` |

## Engine features and how to reach them

| Feature | How |
|---|---|
| Analyzers, tokenizers, normalizers | Field `options`, `index_settings["analysis"]`, or `analyzer=` |
| Similarity (BM25 parameters, boolean) | Field `options` or `index_settings` |
| Multi-fields, `copy_to`, `index_options`, `norms` | Field `options`. Query a sub-field with `native()` or `RawQuery`. |
| Shards, replicas, refresh interval | `index_settings` |
| Function score, decay, field value factor | `boost()`, or `FunctionScore`, `decay()`, `field_value_factor()` from `python_sift.backends.esfamily.query` |
| Script score, rescoring, runtime fields, `min_score` | `native()` or `RawQuery` |
| Aggregations beyond facets | `native()`; results in `results.raw` |
| Collapse `inner_hits`, nested `inner_hits` | `native()` |
| `track_total_hits` | sift asks for exact totals; lower it with `native()` |
| Completion and phrase suggesters | `native()` |
| RRF retriever | Not used: sift fuses itself. Reachable with `native()`. |
| Parent/child joins, geo shapes | Not available. Index children on their parent with a `NestedField`. |
| Percolator, search templates, ILM/ISM | `backend.client` |

```python
def tweak(search):
    return search.extra(track_total_hits=1000).params(request_cache=True)


ArticleIndex.search("climate").native(tweak)
```

## Next

- [Features per backend](index.md)
- [Using engine-specific features](../../guides/engine-features.md)
- [Vectors](../../guides/vectors.md)
