---
title: Elasticsearch and OpenSearch
description: The Elasticsearch 9 and OpenSearch 2 and 3 backends' options, mappings, analyzers and ranking, and which features are native or emulated.
---

The Elasticsearch and OpenSearch backends support Elasticsearch 9 and OpenSearch 2 and 3. The two engines share a query language, so the backends share most of their code. Each backend uses its engine's own client.

Install the client with the `elasticsearch` or `opensearch` extra, for example `pip install "python-sift[elasticsearch]"` or `pip install "django-sift[opensearch]"`.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",
        "OPTIONS": {
            "hosts": ["http://localhost:9200"],
            "index_prefix": "myproject-",
            "index_settings": {"number_of_replicas": 1},
            "client": {"api_key": "..."},
        },
    },
}
```

For OpenSearch, use `python_sift.backends.opensearch.OpenSearchBackend`.

## Options

| Option | Default | Meaning |
|---|---|---|
| `hosts` | `["http://localhost:9200"]` | The node URLs. |
| `index_prefix` | `""` | A prefix for every index name, so several projects can share a cluster. |
| `index_settings` | `{}` | Settings for the indexes sift creates, such as shards, replicas, `max_result_window` and `analysis`. |
| `client` | `{}` | Extra arguments for the client, such as `api_key`, `basic_auth` and TLS settings. For AWS SigV4 authentication on OpenSearch, pass `http_auth` and `connection_class`. |
| `model_timeout` | `600` | OpenSearch only: how many seconds to wait for an embedding model to deploy. |

## How your index is stored

Each sift index is an alias, `<prefix><index name>`. The alias points at a physical index named `<alias>-<random>`. A rebuild fills a new physical index, moves the alias to it in one atomic step, and deletes the old index.

Fields are mapped like this:

| Field | Mapping |
|---|---|
| `TextField` | `text`, with the `standard` analyzer. With `autocomplete=True`, `search_as_you_type`. |
| `KeywordField` | `keyword`, with `ignore_above: 8191` |
| `IntegerField` | `long` |
| `FloatField`, `DecimalField` | `double` |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `date` |
| `GeoPointField` | `geo_point` |
| `VectorField` | Elasticsearch: `dense_vector`. OpenSearch: `knn_vector` (Lucene HNSW), with `index.knn: true`. |
| `NestedField` | `nested`, with `include_in_root`, so plain filters and facets work without `match()` |

The mapping is `dynamic: false`, so only declared fields are indexed.

A document id can be at most 512 bytes in UTF-8. A longer id raises `DocumentError` before any document of the batch is written. Deleting a document with a longer id does nothing.

A keyword value longer than 8191 characters is kept in the document, but isn't indexed. You can't filter, facet or sort by it. Without this limit, Lucene would reject the whole document, because it refuses terms longer than 32766 bytes.

A text variant, such as `title_words = TextField(variant_of="title")`, is stored as a multi-field of its source field, plus an `alias` field. Documents therefore carry the title only once.

`sift setup` adds new fields to an existing index. Changing a field's type or analyzer isn't possible on an existing index. In that case `setup` raises `ConfigurationError` and says to rebuild.

Elasticsearch 9 leaves vectors out of `_source` by default. sift sets `index.mapping.exclude_source_vectors: false` to keep them, so that `hit.doc` is complete. To save space, override the setting in `index_settings`.

## Text analysis

By default, text fields use the `standard` analyzer. It splits text into words by Unicode rules and lowercases them. It doesn't stem words or remove stopwords. There are three ways to change this.

Set `language` on the field, such as `language="nl"`. The field then uses the engine's built-in analyzer for that language.

Give the field an `analyzer` from `python_sift.text.analysis`, or pick one in the search console. sift turns it into a custom analyzer named `sift_<name>`. When searches skip some of its steps, sift also creates `sift_<name>_search`.

Set the analyzer in the field's engine `options`. You can define the analyzer with the client's DSL helpers, and sift adds the definition to the index's `analysis` settings:

```python
from elasticsearch.dsl import analyzer, token_filter

import python_sift as sift

dutch_text = analyzer(
    "dutch_text",
    tokenizer="standard",
    filter=[
        "lowercase",
        "asciifolding",
        token_filter("nl_stem", "stemmer", language="dutch"),
    ],
)


class ArticleIndex(sift.Index):
    body = sift.TextField(options={"elasticsearch": {"analyzer": dutch_text}})

    class Meta:
        name = "articles"
```

This works for `analyzer`, `search_analyzer`, `search_quote_analyzer` and `normalizer`, including inside multi-fields. You can also define analyzers as JSON in `index_settings["analysis"]` and refer to them by name. A definition in `index_settings` takes precedence over one from a field.

Changing an analyzer needs a rebuild.

`backend.analyze(ArticleIndex, "body", "De huizen")` returns the tokens that the engine makes of the text, using its analyze API.

## Ranking

Ranking uses BM25, the engine's default. sift doesn't change it. To use another similarity for one field, set it in the field's options, such as `options={"elasticsearch": {"similarity": "boolean"}}`. For the whole index, set `index.similarity.default` in `index_settings`.

| Query | Compiled to |
|---|---|
| `Match` | `multi_match` of type `most_fields`, with the operator and the fields' boosts (`title^3`) |
| `Phrase` | `multi_match` of type `phrase` |
| `Fuzzy` | `multi_match` of type `most_fields`, with `fuzziness: "AUTO"`. With [typo rules](../../guides/searching.md#typo-rules), one clause per word with the typos sift allows that word. |
| `Autocomplete` | `multi_match` of type `bool_prefix`, over the `search_as_you_type` subfields |
| `Pinned` | Elasticsearch: the native `pinned` query. OpenSearch: constant-score clauses that rank above everything else. |
| `boost()` | `function_score`, with `field_value_factor` (`ln1p`) for numbers and an `exp` decay for dates |
| `nearest()` | The `knn` query, with the search's filters inside it |

## OpenSearch embeddings

For a vector field that OpenSearch embeds, sift creates an ingest pipeline per index. It embeds each document's text with the field's model.

From OpenSearch 3 on, a document that is written again with the same text keeps its vector, as when [popularity](../../django/popularity.md#refreshing-documents) refreshes documents. sift compares the text, not the model, so it only turns this on for an index that has recorded the model that made its vectors. A rebuild records it, and `sift setup` then updates the pipeline. Until then, and on OpenSearch 2, every written document is embedded again.

After you change the model, everything is embedded again until a rebuild has made an index with vectors of the new model alone.

## Filters, facets and highlighting

- Filters go in the `filter` context of the `bool` query, so they never affect scores.
- Multi-select facets use `post_filter` and a filtered aggregation per facet.
- Facets map to `terms`, `histogram`, `date_histogram`, `range` and `stats` aggregations.
- Highlighting uses the default highlighter over whole fields. sift cuts the snippets itself.
- Collapsing uses `collapse`. The number of groups comes from a `cardinality` aggregation, so it is approximate. A document without a value is a group of its own. On a field that can be empty, sift finds those with a second request, `results.raw` holds both responses, and deep pages cost more, because both requests read from the first hit.
- "Did you mean" uses the term suggester.

## Limits and visibility

Paging by page number reaches at most `max_result_window` results, which is 10,000 by default. You can raise it in `index_settings`. A deeper page raises `UnsupportedFeature`. Cursors use `search_after` and have no depth limit.

Writes become searchable after the next refresh, normally within a second. `WriteResult.wait()` triggers a refresh.

## Native, emulated and unsupported features

| State | Features |
|---|---|
| Emulated | Synonyms and stopwords (applied to the query), search box syntax, hybrid search on Elasticsearch (two searches, fused), pinned results on OpenSearch (constant scores), keyword and normalized variants (copied when indexing) |
| Native hybrid search on OpenSearch | A `hybrid` query with a normalization pipeline in the request, when `semantic_ratio` is strictly between 0 and 1, and the search has no sorting, cursor, collapsing or boosts. The candidate depth stays at `max_result_window` (default 10,000) so paging doesn't change the scores. |
| Unsupported | Embedding text in the engine, on Elasticsearch. Its inference API needs a paid licence. Use a Python embedder instead. |
| Native | Everything else, including snapshots (point in time), more like this, facet value search and `match()` |

## Engine features

| Feature | How to use it |
|---|---|
| Analyzers, tokenizers, normalizers | Field `options`, `index_settings["analysis"]`, or `analyzer=` |
| Similarity, such as BM25 parameters or boolean | Field `options` or `index_settings` |
| Multi-fields, `copy_to`, `index_options`, `norms` | Field `options`. Query a sub-field with `native()` or `RawQuery`. |
| Shards, replicas, refresh interval | `index_settings` |
| Function score, decay, field value factor | `boost()`, or `FunctionScore`, `decay()` and `field_value_factor()` from `python_sift.backends.esfamily.query` |
| Script score, rescoring, runtime fields, `min_score` | `native()` or `RawQuery` |
| Aggregations other than facets | `native()`. The results are in `results.raw`. |
| `inner_hits` for collapse or nested fields | `native()` |
| `track_total_hits` | sift asks for exact totals. Lower it with `native()`. |
| Completion and phrase suggesters | `native()` |
| The RRF retriever | Not used, because sift fuses results itself. You can use it with `native()`. |
| Parent/child joins, geo shapes | Not available. Index children on their parent with a `NestedField`. |
| Percolator, search templates, ILM and ISM | `backend.client` |

This hook limits the total count to 1,000 and turns on the request cache:

```python
def tweak(search):
    return search.extra(track_total_hits=1000).params(request_cache=True)


ArticleIndex.search("climate").native(tweak)
```

## See also

- [Features per backend](index.md)
- [Using engine-specific features](../../guides/engine-features.md)
- [Vectors](../../guides/vectors.md)
