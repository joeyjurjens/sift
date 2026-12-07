# Apache Solr

Solr 9 in SolrCloud mode. Mature full-text search with native multi-select facets, function-query boosts, vectors and spatial filters. A common choice in existing Django stacks.

## Configure

```python
{
    "BACKEND": "sift.backends.solr.SolrBackend",
    "OPTIONS": {"url": "http://localhost:8983/solr", "index_prefix": "myproject_"},
}
```

Install with `pip install py-sift[solr]` (or `django-sift[solr]`). It talks to Solr over HTTP with `httpx`, sync and async.

| Option | Default | Meaning |
|---|---|---|
| `url` | `"http://localhost:8983/solr"` | Solr's base URL |
| `index_prefix` | `""` | Prefix for alias and collection names |
| `configset` | `"_default"` | The configset new collections start from. With `_default`, SolrCloud gives every collection its own copy (`<collection>.AUTOCREATED`, deleted with it), so sift's schema changes touch nothing else, and sift switches off its schemaless processors (below). A configset you name is used as is: give each index its own, without a schemaless update chain (it would drop empty strings) |
| `num_shards`, `replication_factor` | `1`, `1` | For new collections |
| `commit_within` | `1000` | Milliseconds within which writes become searchable; `WriteResult.wait()` commits at once |
| `client` | `{"timeout": 30}` | Extra `httpx.Client` options: `auth=`, `headers=`, `verify=`, ... |

`backend.client` is the `httpx.Client`, on Solr's base URL, for anything sift doesn't cover.

**SolrCloud** is needed: sift uses the Collections API for collections and aliases (`solr -c`, or any SolrCloud cluster). Standalone cores aren't supported.

## How your index is stored

Each sift index is an **alias** (`<prefix><name>`) pointing at a collection (`<alias>__<random>`). Rebuilds fill a new collection, then move the alias in one call. A second alias, `<alias>__rebuilding`, marks a running rebuild, so writes from every process reach the new collection too.

- **Fields come from the index.** `setup` adds the index's fields through the Schema API, and replaces fields whose definition changed.
- **Documents are indexed as sent.** The `_default` configset's update chain is schemaless: it guesses a field for any unknown value and drops empty strings. Its `update.autoCreateFields` switch doesn't turn that off on Solr 9.8, so on a new collection sift redefines the chain's `remove-blank` and `add-schema-fields` processors (Config API, `update-updateprocessor`) as processors that do nothing. Empty strings are values you can filter and facet by, and a field the schema lacks is an error, never a guessed field.
- **Documents are kept whole** as JSON in a stored-only `sift_source` field, so values come back exactly as indexed (decimals keep their precision). The typed fields next to it are for searching, filtering, faceting and sorting.
- **Variants Solr fills.** A text variant (`title_words = TextField(variant_of="title")`) gets a `copyField` from its source, and is left out of documents and `sift_source`: the value is sent once, and hits get the variant back from the title's. Keyword variants (an empty value would become `""`) and normalized ones (Solr folds case and accents unlike Python) are sent by sift. Existing documents get it at the next `rebuild`.
- **Limits.** A keyword value over 32766 bytes (UTF-8) is kept in `sift_source` but left out of its field, as Lucene refuses longer terms (and the document with them): it can't be filtered, faceted or sorted by. Document ids can't contain the NUL character (`DocumentError`): it joins elements' ids to their document's.
- **Names.** Sub-fields of [object and nested fields](../indexes.md#object-and-nested-fields) are named with `__`: `author.name` is the Solr field `author__name`.
- **Nested fields** are indexed twice: flat on the document (`variants__color` holds every element's color), and as one child document per element (`sift_el_variants__color`, ...), for `match()`. A child's id is its document's id, the field and the element's place, joined by NUL characters, so it can't be any document's id. Searches keep to top-level documents (`-_nest_path_:*`), and `match()` is a `parent` block-join query. Deleting a document deletes its elements.

| sift field | Solr field type |
|---|---|
| `TextField` | `sift_text`: standard tokenizer and lowercasing, plus managed stopwords and synonyms at query time (stored, for highlighting) |
| `KeywordField` | `string` |
| `IntegerField` | `plong` |
| `FloatField`, `DecimalField` | `pdouble` (decimals keep their exact value in `sift_source`) |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `pdate` |
| `GeoPointField` | `location`, plus a Geo3D field `sift_poly_<field>` for polygon filters |
| `VectorField` | a `DenseVectorField` type per size and similarity |
| `ListField` | the inner type, `multiValued` |

Non-text fields get `docValues` and `sortMissingLast`. **Per field**, `options={"solr": {...}}` is merged into the field definition, e.g. another analysis chain:

```python
title = sift.TextField(options={"solr": {"type": "text_en"}})
body = sift.TextField(options={"solr": {"type": "text_nl"}})
```

The `_default` configset has a `text_<language>` type for many languages (with stemming); a custom configset can define your own. Fields with another type don't use sift's managed synonyms and stopwords.

## Text matching and ranking

Solr ranks with BM25. Text queries use `edismax` over the searched fields, combined with the JSON Query DSL, so `a | b`, `a & b` and `~a` all work.

| Query | Compiled to |
|---|---|
| any query | `edismax` with `qf` = the fields and their boosts (`title^3 body^1`) |
| `Match` OR / AND | `q.op=OR` / `q.op=AND` |
| `Phrase` | a quoted query |
| `Fuzzy` | `word~2` per word (Solr allows at most 2 edits) |
| `Autocomplete` | every word required, the last as a prefix (`sea vi*`) |
| `UserQuery` | native edismax syntax: phrases, `-exclusions`, `OR` |
| `Pinned` | emulated: each pinned id with a constant score above any relevance score |
| `boost()` | native: the `boost` query parser with a function query, `1 + weight × ln(1 + value)` for numbers and `1 + weight × 0.5^(age / half_life)` for dates |

**Synonyms and stopwords are native**: text fields use sift's `sift_text` type, whose query analyzer reads Solr's managed lists (`ManagedStopFilter`, `ManagedSynonymGraphFilter`, named `sift`). sift fills them on setup and rebuild, `set_synonyms()` and `set_stopwords()` (Django's admin rules call these) update them, and the collection is reloaded so they apply. A field given another `type` through its options doesn't use them.

**Custom analyzers are field types.** A text field with an `analyzer` gets its own type, `sift_an_<name>_<digest>` (the digest changes with the steps, so an edited analyzer is a new type and a rebuild picks it up). The steps become Solr filters: lowercase, ASCII folding, the language's stopword file, Snowball stemming, edge n-grams for prefixes (stored side only), the word delimiter graph for word parts, length and duplicate removal. The search side puts the managed stopwords and synonyms before the first language-dependent step. `explain()`, and the console's analyzer try-out, add a preview type to a small scratch collection, `<prefix>sift_analysis`, and ask its field analysis handler, so no index is touched.

## Facets, filters, sorting

- **Facets** use JSON Facets: `terms`, `query` facets for ranges, `min()`/`max()` for stats. Multi-select facets are native: each selection is a tagged filter, and its own facet excludes the tag.
- **Histograms** take two requests: the field's min and max, then a `range` facet (Solr's range facets need both ends).
- **Filters** are JSON Query DSL objects (`term`, ranges, `prefix`, `geofilt`, bounding boxes). Polygons use a Geo3D field, oriented counter-clockwise by sift.
- **Sorting** by fields and by distance (`geodist()`), with missing values last.
- **Cursors** are Solr's own `cursorMark`, carried (signed) in sift's cursors, so they work for every sort: fields, relevance and distance. First pages ask Solr for a cursor mark, which `next_cursor` then holds.
- **Collapsing** uses the `collapse` post-filter; facets exclude it, so they count documents.

## Vectors

`VectorField`s are `DenseVectorField`s, searched with the `knn` query parser as the main query, so filters apply before the `k` nearest are picked. Hybrid search is fused by sift. Solr doesn't embed text in this setup: use a [Python embedder](../vectors.md#embedders).

## "Did you mean" and analysis

- **Suggestions** come from the terms component: indexed words starting with the same letter as each typed word, with their document counts.
- **`analyze()`** uses the field analysis handler.

## Native, emulated, unsupported

| | |
|---|---|
| **Native** | text queries and their combinations, user syntax, filters, geo (radius, box, polygon, distance sort), facets (terms, multi-select, ranges, stats), boosts, highlighting, collapse, vectors, cursors (`cursorMark`, any sort), `match()` on nested fields (block join), atomic rebuilds, "did you mean", `analyze()` |
| **Emulated** | pinned results, histograms (two requests; numeric ones ≤ 100 buckets), facet value search, hybrid search, more like this |
| **Unsupported** | snapshots |
