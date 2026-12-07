---
title: Solr
description: Apache Solr 9 in SolrCloud mode - options, schema, ranking, and what's native or emulated.
---

Mature full-text search with native multi-select facets, function-query boosts, vectors and spatial filters.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "python_sift.backends.solr.SolrBackend",
        "OPTIONS": {"url": "http://localhost:8983/solr", "index_prefix": "myproject_"},
    },
}
```

Install `django-sift[solr]` or `python-sift[solr]`. It talks to Solr over HTTP with `httpx`, sync and async. SolrCloud is required (`solr -c`, or any SolrCloud cluster); standalone cores aren't supported.

## Options

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:8983/solr"` | Solr's base URL |
| `index_prefix` | `""` | Prefix for alias and collection names |
| `configset` | `"_default"` | The configset new collections start from. With `_default`, each collection gets its own copy, so sift's schema changes touch nothing else, and sift switches off its schemaless processors (below). A configset you name is used as is: give each index its own, without a schemaless update chain (it would drop empty strings). |
| `num_shards`, `replication_factor` | `1`, `1` | For new collections |
| `commit_within` | `1000` | Milliseconds within which writes become searchable. `WriteResult.wait()` commits at once. |
| `client` | `{"timeout": 30}` | Extra `httpx.Client` options: `auth=`, `headers=`, `verify=` |

## How your index is stored

Each sift index is an alias (`<prefix><name>`) pointing at a collection (`<alias>__<random>`). A rebuild fills a new collection, then moves the alias in one call. A second alias, `<alias>__rebuilding`, marks a running rebuild so every process writes to both.

- `sift setup` adds the index's fields through the Schema API, and replaces fields whose definition changed.
- Documents are indexed as sent. The `_default` configset's update chain guesses a field for any unknown value and drops empty strings, and `update.autoCreateFields` doesn't turn that off on Solr 9.8. So on a new collection, sift redefines its `remove-blank` and `add-schema-fields` processors as no-ops (Config API). Empty strings can be filtered and faceted by, and a field the schema lacks is an error.
- Documents are also kept whole as JSON in a stored-only `sift_source` field, so values come back exactly as indexed.
- A text variant gets a `copyField` from its source, so the value is sent once.
- Sub-fields of object and nested fields are named with `__`: `author.name` is the Solr field `author__name`. Fields named like Solr's own (`id`, `score`, `_version_`, `_root_`, `_nest_path_`, `_text_`) are `sift_f_<name>`: `sift_f_id`.
- Nested fields are indexed twice: flat on the document, and as one child document per element, for `match()` (a block join). A child's id is its document's id, the field and the element's place, joined by NUL characters, so it can't be any document's id.
- Document ids can't contain the NUL character: it raises `DocumentError`.
- A keyword value over 32766 bytes (UTF-8) is kept in `sift_source` but left out of its field, as Lucene refuses longer terms (and the document with them). It can't be filtered, faceted or sorted by.

| Field | Solr type |
|---|---|
| `TextField` | `sift_text`: standard tokenizer and lowercasing, with managed stopwords and synonyms at query time |
| `KeywordField` | `string` |
| `IntegerField` | `plong` |
| `FloatField`, `DecimalField` | `pdouble` (decimals keep their exact value in `sift_source`) |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `pdate` |
| `GeoPointField` | `location`, plus a Geo3D field for polygons |
| `VectorField` | A `DenseVectorField` type per size and similarity |
| `ListField` | The inner type, `multiValued` |

Per field, `options={"solr": {...}}` is merged into the field definition. The `_default` configset has a `text_<language>` type for many languages:

```python
body = sift.TextField(options={"solr": {"type": "text_nl"}})
```

Fields given another `type` don't use sift's managed synonyms and stopwords.

## Text matching and ranking

Solr ranks with BM25. Text queries use `edismax`, combined with the JSON Query DSL, so `a | b`, `a & b` and `~a` all work.

| Query | Compiled to |
|---|---|
| Any | `edismax` with `qf` = the fields and their boosts |
| `Match` | `q.op=OR` or `q.op=AND` |
| `Phrase` | A quoted query |
| `Fuzzy` | `word~2` per word (at most 2 edits) |
| `Autocomplete` | Every word required, the last as a prefix |
| `UserQuery` | Native edismax syntax |
| `boost()` | The `boost` query parser with the same function sift uses elsewhere |

- **Synonyms and stopwords are native.** `sift_text`'s query analyzer reads Solr's managed lists. sift fills them on setup and rebuild, and `set_synonyms()` and `set_stopwords()` update them and reload the collection.
- **Custom analyzers are field types.** A field with an `analyzer` gets its own type, `sift_an_<name>_<digest>`. An edited analyzer is a new type, and a rebuild picks it up. Previews use a small scratch collection, `<prefix>sift_analysis`, so no index is touched.

## Facets, filters, sorting

- Facets use JSON Facets. Multi-select is native: each selection is a tagged filter, and its own facet excludes the tag.
- Histograms take two requests: the field's min and max, then a `range` facet.
- Cursors are Solr's `cursorMark`, carried in sift's signed cursors, so they work for every sort: fields, relevance and distance.
- Collapsing uses the `collapse` post-filter. Facets exclude it, so they count documents.
- Vectors use the `knn` query parser, with filters applied first. Solr doesn't embed text in this setup; use a Python embedder.
- "Did you mean" uses the terms component: indexed words starting with the same letter.

## Native, emulated, unsupported

| | What sift does | Cost |
|---|---|---|
| **Pinned results** | Each pinned id with a constant score above any relevance score | None |
| **Histograms** | Min and max, then a range facet | A second request; numeric ones at most 100 buckets |
| **Facet value search** | Filters the 1,000 most common values | One request |
| **More like this** | Reads the documents, searches their frequent words | One extra request |
| **Hybrid search** | Two searches fused by sift | Two searches |
| **Unsupported** | Snapshots | |
| **Native** | Everything else | |

## Engine features and how to reach them

| Feature | How |
|---|---|
| Field types, analysis chains | Field `options={"solr": {"type": ...}}`, or your own configset |
| Similarity | In a custom configset's schema |
| Other JSON Query DSL queries, function queries, nested facets | `native()`: the hook gets the JSON request body; results in `results.raw` |
| Query elevation, the `mlt` parser | `native()`, with a configset that has them |
| Text-to-vector update processors | Not used: use a Python embedder |
| Collections API, configsets, backups | `backend.client`, an `httpx.Client` on Solr's base URL |

## Next

- [Features per backend](index.md)
- [Elasticsearch and OpenSearch](elasticsearch.md)
