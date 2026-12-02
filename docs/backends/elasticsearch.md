# Elasticsearch and OpenSearch

The two share their query language, and sift's implementation (`sift.backends.esfamily`). Each backend only adds its own client.

## Configure

```python
{
    "BACKEND": "sift.backends.elasticsearch.ElasticsearchBackend",  # or ...opensearch.OpenSearchBackend
    "OPTIONS": {
        "hosts": ["http://localhost:9200"],
        "index_prefix": "myproject-",
        "index_settings": {"number_of_replicas": 1},
        "client": {"api_key": "..."},
    },
}
```

| Option | Default | Meaning |
|---|---|---|
| `hosts` | `["http://localhost:9200"]` | Node URLs |
| `index_prefix` | `""` | Prefix for every index name, to share a cluster between projects or environments |
| `index_settings` | `{}` | Index settings for created indexes: shards, replicas, `max_result_window`, and **`analysis`**, which defines custom analyzers (see below) |
| `client` | `{}` | Extra client arguments: `api_key`, `basic_auth`, TLS settings. For AWS SigV4 on OpenSearch, `http_auth` plus `connection_class`. |

Install `django-sift[elasticsearch]` / `[opensearch]`, or `py-sift[...]` without Django.

## How your index is stored

Each sift index is an **alias** (`<prefix><index name>`) pointing at a physical index (`<alias>-<random>`). Rebuilds fill a new physical index and move the alias atomically, then delete the old one.

The mapping is generated from your fields:

| Field | Mapping |
|---|---|
| `TextField` | `text` (the `standard` analyzer), or `search_as_you_type` with `autocomplete=True` |
| `KeywordField` | `keyword` |
| `IntegerField` | `long` |
| `FloatField`, `DecimalField` | `double`, so decimals filter and sort as doubles |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `date` |
| `GeoPointField` | `geo_point` |
| `VectorField` | Elasticsearch: `dense_vector` (indexed, with the field's similarity). OpenSearch: `knn_vector` (Lucene HNSW), plus `index.knn: true`. |

The mapping is `dynamic: false`, so only declared fields are indexed. A hidden `sift_id` keyword is the tiebreak for cursors.

**Changing fields.** `setup` adds new fields in place. Changing a field's type or analyzer can't be done to an existing index; `setup` raises a `ConfigurationError` that says to run `manage.py sift rebuild`.

## Text analysis: analyzers

sift doesn't pick analyzers. Text fields use the cluster's default, the `standard` analyzer: Unicode tokenising and lowercasing, with no stemming and no stopwords.

To change that, give the field its mapping through `options`. They're merged into what sift generates:

```python
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(options={"elasticsearch": {"analyzer": "dutch"}})
    body = sift.TextField(
        options={
            "elasticsearch": {"analyzer": "my_text", "search_analyzer": "my_search"},
            "opensearch": {"analyzer": "my_text"},
        }
    )
```

Define custom analyzers in `index_settings`:

```python
"OPTIONS": {
    "index_settings": {
        "analysis": {
            "analyzer": {
                "my_text": {
                    "tokenizer": "standard",
                    "filter": ["lowercase", "asciifolding", "dutch_stem"],
                }
            },
            "filter": {"dutch_stem": {"type": "stemmer", "language": "dutch"}},
        }
    }
}
```

Anything a mapping allows works in `options`: `analyzer`, `search_analyzer`, `similarity`, `copy_to`, `fields` (multi-fields), `index_options`, `norms` and so on. The keys are `"elasticsearch"` and `"opensearch"`, so one index can carry settings for both engines.

## Ranking

**BM25 is the engine's own default**, and sift doesn't change it.

- **Per field:** choose another similarity with `options={"elasticsearch": {"similarity": "boolean"}}`, or a custom one defined in `index_settings["similarity"]`.
- **For the whole index:** `index_settings={"index.similarity.default": {...}}`.

How sift builds the queries:

| Query | Compiled to |
|---|---|
| `Match` | `multi_match`, type `most_fields` (the field scores are summed, as in the SQL backends), with `operator` OR/AND and the fields' boosts (`title^3`) |
| `Phrase` | `multi_match`, type `phrase` |
| `Fuzzy` | `multi_match` `most_fields` with `fuzziness: "AUTO"`, or the node's `distance` |
| `Autocomplete` | `multi_match`, type `bool_prefix`, over the `search_as_you_type` subfields |
| `Pinned` | Elasticsearch: the native `pinned` query. OpenSearch: emulated with constant-score clauses that outrank everything. |
| `boost()` | `function_score`: `field_value_factor` (`ln1p`) for numbers, `exp` decay for dates |
| `nearest()` | the `knn` query, with the search's filters inside it, so it picks among the filtered documents |

For scoring sift's API doesn't cover, use `FunctionScore`, `decay()` and `field_value_factor()` from `sift.backends.esfamily.query`, or `RawQuery` for any query JSON; see [Escape hatches](../escape-hatches.md).

## Filters, facets and highlighting

- **Filters** go in the `bool` query's `filter` context, so they never affect scores.
- **Multi-select facets** use `post_filter` plus a filtered aggregation per facet.
- **Facets** map to `terms`, `histogram`/`date_histogram`, `range` and `stats` aggregations.
- **Highlighting** uses the default highlighter over whole fields (`number_of_fragments: 0`). sift cuts snippets itself.
- **Collapse** uses `collapse`, with a `cardinality` aggregation for the group count, which is approximate. Documents without a value form one group.
- **"Did you mean"** uses the term suggester.

## Limits and visibility

- **Paging depth:** `max_result_window`, 10,000 by default; raise it in `index_settings`. Deeper pages raise `UnsupportedFeature`. Cursors use `search_after` and have no limit.
- **Visibility:** writes are searchable after a refresh, normally within a second. `WriteResult.wait()` refreshes.
- **Vectors in `_source`:** Elasticsearch 9 leaves them out by default. sift keeps them (`index.mapping.exclude_source_vectors: false`), so `hit.doc` is complete. Set it in `index_settings` to save space.

## Escape hatches

`search.native(hook)` receives the DSL `Search` (`elasticsearch.dsl.Search` or `opensearchpy.helpers.search.Search`), with everything sift built, and returns a modified copy:

```python
def tweak(s):
    return s.extra(track_total_hits=1000).params(request_cache=True)


ArticleIndex.search("climate").native(tweak)
```

`backend.client` is the native client, for anything else.
