---
title: Solr
description: The Solr backend's options, schema and ranking, and which features are native or emulated.
---

The Solr backend supports Apache Solr 9 in SolrCloud mode. Solr has native multi-select facets, boosts with function queries, vector search and spatial filters.

Install it with the `solr` extra, for example `pip install "python-sift[solr]"`. The backend talks to Solr over HTTP with `httpx`, both sync and async.

SolrCloud is required. Start Solr with `solr -c`, or use any SolrCloud cluster. Standalone cores aren't supported.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.solr.SolrBackend",
        "OPTIONS": {"url": "http://localhost:8983/solr", "index_prefix": "myproject_"},
    },
}
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:8983/solr"` | Solr's base URL. |
| `index_prefix` | `""` | A prefix for alias and collection names. |
| `configset` | `"_default"` | The configset that new collections start from. See [Configsets](#configsets). |
| `num_shards` | `1` | The number of shards for new collections. |
| `replication_factor` | `1` | The replication factor for new collections. |
| `commit_within` | `1000` | The number of milliseconds within which writes become searchable. `WriteResult.wait()` commits straight away. |
| `client` | `{"timeout": 30}` | Extra `httpx.Client` options, such as `auth`, `headers` and `verify`. |

### Configsets

With the default, `_default`, each collection gets its own copy of the configset. sift's schema changes then don't affect any other collection.

The `_default` configset's update chain guesses a field type for any unknown value, and drops empty strings. Setting `update.autoCreateFields` doesn't turn this off on Solr 9.8. So when sift creates a collection, it redefines the `remove-blank` and `add-schema-fields` processors as no-ops, through the Config API. As a result, documents are indexed as sent. Empty strings can be filtered and faceted by, and a field that the schema lacks is an error.

A configset that you name is used as it is. Give each index its own configset, without a schemaless update chain. A schemaless update chain would drop empty strings.

## How your index is stored

Each sift index is an alias, `<prefix><name>`, that points at a collection named `<alias>__<random>`. A rebuild fills a new collection, then moves the alias in one call. While a rebuild runs, a second alias, `<alias>__rebuilding`, marks it, so that every process writes to both collections.

`sift setup` adds the index's fields through the Schema API, and replaces fields whose definition changed.

Each document is also stored whole, as JSON, in a stored-only `sift_source` field. Values therefore come back exactly as they were indexed.

A text variant gets a `copyField` from its source field, so the value is sent only once.

The sub-fields of object and nested fields are named with `__`. For example, `author.name` becomes the Solr field `author__name`. Fields named like Solr's own fields (`id`, `score`, `_version_`, `_root_`, `_nest_path_` and `_text_`) are renamed to `sift_f_<name>`, such as `sift_f_id`.

Nested fields are indexed twice: flat on the document, and as one child document per element. The child documents let `match()` use a block join. A child's id joins the document's id, the field and the element's position with NUL characters, so it can't clash with any document's id.

Document ids can't contain the NUL character. An id with one raises `DocumentError`.

A keyword value longer than 32766 bytes in UTF-8 is kept in `sift_source` but left out of its field, because Lucene refuses longer terms and would reject the whole document. You can't filter, facet or sort by such a value.

Fields are mapped to these Solr types:

| Field | Solr type |
|---|---|
| `TextField` | `sift_text`: the standard tokenizer and lowercasing, with managed stopwords and synonyms at query time |
| `KeywordField` | `string` |
| `IntegerField` | `plong` |
| `FloatField`, `DecimalField` | `pdouble`. Decimals keep their exact value in `sift_source`. |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `pdate` |
| `GeoPointField` | `location`, plus a Geo3D field for polygon filters |
| `VectorField` | A `DenseVectorField` type for each combination of size and similarity |
| `ListField` | The inner field's type, with `multiValued` |

A field's `options={"solr": {...}}` is merged into its field definition. The `_default` configset has a `text_<language>` type for many languages:

```python
import python_sift as sift

body = sift.TextField(options={"solr": {"type": "text_nl"}})
```

A field with another `type` doesn't use sift's managed synonyms and stopwords.

## Text matching and ranking

Solr ranks with BM25. Text queries use the `edismax` parser, combined through the JSON Query DSL, so `a | b`, `a & b` and `~a` all work.

| Query | Compiled to |
|---|---|
| Every text query | `edismax`, with `qf` set to the fields and their boosts |
| `Match` | `q.op=OR` or `q.op=AND` |
| `Phrase` | A quoted query |
| `Fuzzy` | `word~N` for each word, with N from the [typo rules](../../guides/searching.md#typo-rules), or one typo from 3 letters and two from 6 without them. Solr allows at most 2. |
| `Autocomplete` | Every word required, with the last as a prefix |
| `UserQuery` | edismax's own syntax |
| `boost()` | The `boost` query parser, with the same function that sift uses on other backends |

Synonyms and stopwords are native. The query analyzer of `sift_text` reads Solr's managed synonym and stopword lists. sift fills those lists on setup and rebuild. `set_synonyms()` and `set_stopwords()` update the lists and reload the collection.

Custom analyzers become field types. A field with an `analyzer` gets its own type, named `sift_an_<name>_<digest>`. When you edit the analyzer, it becomes a new type, which the next rebuild picks up. Analyzer previews use a small scratch collection, `<prefix>sift_analysis`, so they don't touch any index.

## Facets, filters and sorting

- Facets use JSON Facets. Multi-select is native: each selection is a tagged filter, and the facet's own counts exclude that tag.
- Histograms take two requests: the field's minimum and maximum, then a `range` facet.
- Cursors use Solr's `cursorMark`, carried inside sift's signed cursors. They work for every sort order, including relevance and distance.
- Collapsing uses the `collapse` post-filter. Facets exclude it, so they count documents.
- Vector search uses the `knn` query parser, and applies filters first. Solr doesn't embed text in this setup, so use a Python embedder.
- "Did you mean" uses the terms component. It suggests indexed words that start with the same letter.

## Native, emulated and unsupported features

| Feature | State | What sift does | Cost |
|---|---|---|---|
| Pinned results | Emulated | Gives each pinned id a constant score above any relevance score | None |
| Histograms | Emulated | Gets the minimum and maximum, then uses a range facet | A second request. Numeric histograms have at most 100 buckets. |
| Facet value search | Emulated | Filters pages of counts in descending frequency | One request per 1,000 values examined |
| More like this | Emulated | Reads the documents, and searches for their most frequent words | One extra request |
| Hybrid search | Emulated | Runs two searches and fuses them | Two searches |
| Snapshots | Emulated | Stores ordered hits in the backend instance | Fetches up to 10,000 hits up front |

Every other feature is native.

## Engine features

| Feature | How to use it |
|---|---|
| Field types, analysis chains | Field `options={"solr": {"type": ...}}`, or your own configset |
| Similarity | In a custom configset's schema |
| Other JSON Query DSL queries, function queries, nested facets | `native()`. The hook receives the JSON request body. The results are in `results.raw`. |
| Query elevation, the `mlt` parser | `native()`, with a configset that includes them |
| Text-to-vector update processors | Not used. Use a Python embedder. |
| The Collections API, configsets, backups | `backend.client`, an `httpx.Client` on Solr's base URL |

## See also

- [Features per backend](index.md)
- [Elasticsearch and OpenSearch](elasticsearch.md)
