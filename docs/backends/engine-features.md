# Engine features and how to reach them

sift's API covers what engines have in common. Each engine can do more, and the aim is that every engine feature is either supported or reachable. This page lists, per engine, its notable features and how to get at each from sift:

| Mark | Means |
|---|---|
| **API** | in sift's API |
| **option** | through field `options`, backend `OPTIONS` or `index_settings` |
| **native()** | through a [`native()` hook](../escape-hatches.md) on one search, the engine's own query nodes, `results.raw`, or `backend.client` |
| **not yet** | not reachable through sift; the reason, and what to do meanwhile |

## Elasticsearch and OpenSearch

| Feature | How |
|---|---|
| Analyzers, tokenizers, token filters, normalizers | **option**: `options={"elasticsearch": {"analyzer": ...}}`, as DSL objects or names; definitions in `index_settings["analysis"]`. See [analyzers](elasticsearch.md#text-analysis-analyzers). |
| Similarity (BM25 parameters, boolean, custom) | **option**: per field `{"similarity": ...}`, or `index_settings` |
| Multi-fields, `copy_to`, `index_options`, `norms` | **option**: mapping keys in field `options`. Querying a sub-field: **native()** or `RawQuery`. |
| Shards, replicas, refresh interval, `max_result_window` | **option**: `index_settings` |
| Function score, decay, field value factor | **API** (`boost()`), plus `FunctionScore`, `decay()`, `field_value_factor()` in `sift.backends.esfamily.query` |
| Script score, rescoring, runtime fields, `min_score` | **native()**: `search.extra(...)`, `RawQuery` |
| Pinned query | **API** (`Pinned`, curations) |
| kNN, `dense_vector`/`knn_vector` | **API** (`nearest()`, `VectorField`); `num_candidates` is derived from `k` |
| RRF retriever (native hybrid) | not used: sift fuses with RRF itself. A native retriever query is possible through **native()**. |
| `semantic_text`, inference endpoints | **not used**: they need a paid licence. sift's Python embedders fill vector fields instead |
| OpenSearch ML Commons (ingest `text_embedding`, `neural` queries) | **API** (`options={"opensearch": {"model": ...}}`); see [embedding in the engine](../vectors.md#embedding-in-the-engine) |
| OpenSearch `hybrid` query with a normalization search pipeline | **API** (`hybrid()`), the pipeline sent with the request |
| More like this | **API** (`similar_to()`) |
| Term suggester | **API** (`suggest()`); completion and phrase suggesters: **native()** |
| `terms` aggregation `include` patterns | **API** for searching within facet values (`facet_values()`); other patterns: **native()** |
| Aggregations beyond facets (sum, avg, cardinality, nested and pipeline aggregations) | **native()**: `search.aggs...`, results in `results.raw` |
| Collapse with `inner_hits` | `collapse()` is **API**; `inner_hits`: **native()** |
| Highlighter options (type, fragmenter, order) | sift highlights whole fields and cuts snippets itself; other options: **native()** |
| `track_total_hits` | sift asks for exact totals; lower it for speed with **native()** |
| Point in time (consistent deep paging) | **API** (`snapshot()`, `scan()`): the point-in-time id travels in signed cursors |
| Object and nested fields | **API** (`ObjectField`, `NestedField`, `match()` as a `nested` query); [how they're mapped](../indexes.md#how-backends-store-them) |
| Nested aggregations, `inner_hits` | **native()** |
| Parent/child joins (`join` field, `has_child`) | **not yet**: index each child's data on its parent with a `NestedField` |
| Geo polygons (`geo_shape` queries on points) | **API** (`within_polygon()`) |
| Geo shape fields (indexing areas, not points) | **not yet**: sift indexes points. Meanwhile, keep areas in an index of their own, outside sift. |
| Percolator, search templates, index lifecycle (ILM/ISM) | **native()**: `backend.client` |

## Meilisearch

| Feature | How |
|---|---|
| Ranking rules, custom ranking (e.g. `popularity:desc`) | **option**: `index_settings={"rankingRules": [...]}`; keep `sort` first |
| Typo tolerance, separator tokens, dictionary, proximity precision, localized attributes, search cutoff | **option**: `index_settings` |
| Synonyms, stopwords | **API** (admin rules, `synonyms.rules.use()`, `stopwords.rules.use()`), pushed to the engine |
| Distinct attribute | **API** (`collapse()`) |
| Filters, geo radius, bounding box and polygon (`_geoPolygon`), `_geoPoint` sorting | **API** |
| Facet distribution and stats | **API** (`terms()`, `stats()`, `ranges()`, `histogram()`) |
| Matching strategy `frequency`, ranking score threshold, ranking score details, matches position | **native()**: add the parameter in a hook |
| User-provided vectors | **API** (`VectorField`, `nearest()`) |
| AI embedders (Hugging Face, OpenAI, Ollama, REST) | **API** (`options={"meilisearch": {"embedder": ...}}`); see [embedding in the engine](../vectors.md#embedding-in-the-engine) |
| Native hybrid (`semanticRatio`) | **API** (`hybrid()`) |
| Federated multi-search | not used: [`MultiSearch`](../searching.md#several-indexes-at-once) merges with RRF on any backend |
| Nested attributes (objects, arrays of objects) | **API** (`ObjectField`, `NestedField`); Meilisearch has no filter within one array element, so `match()` is unsupported |
| Facet search (searching within facet values) | **API** (`facet_values()`); Meilisearch's typo-tolerant matches are narrowed to word prefixes, like other backends |
| Tenant tokens, keys, dumps, snapshots | **native()**: `backend.client` |

## Typesense

| Feature | How |
|---|---|
| Per-field `locale`, `stem`, `infix`, `token_separators`, `symbols_to_index` | **option**: field `options={"typesense": {...}}`, or `collection_settings` |
| Synonym sets, stopword sets | **API**, pushed to the engine |
| Pinned hits | **API** (`Pinned`, curations) |
| Override rules (curation by rule, dynamic filters) | **not yet**: use sift curations, or **native()** |
| Group by | **API** (`collapse()`) |
| Facets, range facets, facet stats | **API** |
| `facet_query` (searching within facet values) | **API** (`facet_values()`) |
| Typo settings (`num_typos`, `typo_tokens_threshold`), drop tokens, exhaustive search, `prioritize_*` | **native()**; sift sets some for `Fuzzy`, `Match` AND and `Autocomplete` |
| Sorting by `_text_match` buckets, `_eval` (score boosting by conditions) | **native()**: `sort_by` in a hook |
| Vector search (`float[]`, `vec_dist`) | **API** |
| Auto-embedding (built-in or remote models) | **API** (`options={"typesense": {"embed": ...}}`); see [embedding in the engine](../vectors.md#embedding-in-the-engine) |
| Hybrid search (`q` with an embedding field, `alpha`) | **API** (`hybrid()`) for engine-embedded fields |
| Nested objects (`enable_nested_fields`, `object[]`, filters within one element) | **API** (`ObjectField`, `NestedField`, `match()`) |
| Geo radius, bounding box and polygons | **API** |
| Conversational search, natural-language search, analytics rules, presets, scoped API keys | **native()**: `backend.client` |

## Solr

| Feature | How |
|---|---|
| Field types, analysis chains (tokenizers, filters, `text_<language>`) | **option**: `options={"solr": {"type": "text_en"}}`; custom types through your own configset (`configset`) |
| Similarity (BM25 parameters, others) | **option**: in a custom configset's schema |
| edismax, JSON Query DSL | **API** for text queries; any other DSL query: **native()** (the request body) |
| Function queries (boosts) | **API** (`boost()`); other functions: **native()** |
| JSON Facets (terms, ranges, stats, nested facets, `excludeTags`) | **API** for terms, multi-select, ranges, stats, histograms; nested facets and other aggregations: **native()**, results in `results.raw` |
| Spatial: `geofilt`, bounding boxes, polygons, `geodist()` | **API** |
| Dense vectors (`knn`) | **API** (`VectorField`, `nearest()`) |
| Text-to-vector update processors (LLM module) | **not yet**: use [Python embedders](../vectors.md#embedders) |
| More like this (`mlt` parser) | emulated by sift (`similar_to()`); the `mlt` parser itself: **native()** |
| Query elevation | not used: pinning is emulated with constant scores; the component itself: **native()** with a configset that has it |
| Managed synonyms and stopwords | **API** (admin rules, `synonyms.rules.use()`, `stopwords.rules.use()`), pushed to the collection's managed lists |
| Block join (nested child documents) | **API** (`NestedField`, `match()`): elements are child documents |
| `cursorMark` | **API** (cursors, `scan()`): Solr's cursor mark travels in sift's signed cursors |
| Collections API, configsets, backups | **native()**: `backend.client` |

## PostgreSQL

| Feature | How |
|---|---|
| Text search configuration (language, stemming, stopwords, `unaccent` through a custom configuration) | **option**: `config`. A custom configuration created with `CREATE TEXT SEARCH CONFIGURATION` works too. |
| `ts_rank` or `ts_rank_cd` | **option**: `rank` |
| Rank normalisation | **option**: `rank_normalization` |
| `tsvector` weight classes (A–D) | not used: field boosts (any number, not 4 classes) multiply each field's rank, from a `tsvector` per field |
| `websearch_to_tsquery` (quotes, `-exclude`, `or` typed by users) | **API**: `sift.UserQuery`, parsed by sift into `tsquery` matches, on every backend |
| Trigram similarity (`pg_trgm`) and its threshold | **option**: `fuzzy`; threshold as a PostgreSQL setting |
| pgvector HNSW with iterative scans | **API** (`vectors: True`); `m`, `ef_construction`, `ef_search`: **option** (`vector_index`). IVFFlat: not used, as HNSW with iterative scans keeps filtered searches complete |
| PostGIS | **not yet**: geo (radius, box, polygon, distance sort) is computed in SQL from the JSON points, without PostGIS |
| Anything SQL | **native()**: SQLAlchemy conditions on `request.table` |

## SQLite

| Feature | How |
|---|---|
| FTS5 tokenizers: `unicode61`, `porter` (stemming), `trigram` (substring matching) | **option**: `tokenize` |
| BM25 column weights | not used: field boosts multiply each field's BM25 score instead (one FTS row per field) |
| BM25 parameters (`k1`, `b`) | not available: FTS5 fixes them |
| Spelling (`spellfix1`), vectors (`sqlite-vec`) | not used: sift's suggestions and exact vector scoring work without extensions |
| Anything SQL | **native()** |

## How to reach "not yet" items today

- **Search-time features** can almost always be reached with `native()`, `RawQuery` (Elasticsearch and OpenSearch), or by searching through `backend.client` directly.
- **Index-time features** (PostGIS columns, parent/child joins) need storage sift doesn't create yet. They're tracked as planned work.

Tell us which ones you need first.
