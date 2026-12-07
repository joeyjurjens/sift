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
| `KeywordField` | `keyword`, with `ignore_above: 8191` |
| `IntegerField` | `long` |
| `FloatField`, `DecimalField` | `double`, so decimals filter and sort as doubles |
| `BooleanField` | `boolean` |
| `DateField`, `DateTimeField` | `date` |
| `GeoPointField` | `geo_point` |
| `VectorField` | Elasticsearch: `dense_vector` (indexed, with the field's similarity). OpenSearch: `knn_vector` (Lucene HNSW), plus `index.knn: true`. |

The mapping is `dynamic: false`, so only declared fields are indexed. A hidden `sift_id` keyword is the tiebreak for cursors.

**Limits.** Document ids are at most 512 bytes (UTF-8): a longer one raises `DocumentError` before any document of the batch is written, and deleting one does nothing. Keyword values longer than 8191 characters are kept in the document but not indexed (`ignore_above`; Lucene refuses terms over 32766 bytes, which would reject the whole document), so they can't be filtered, faceted or sorted by.

**Variants the engine fills.** A text variant (`title_words = TextField(variant_of="title")`) is a multi-field of its source (`title.title_words`, with its own analyzer), plus an `alias` named `title_words`, so searches, highlights and profiles name it as usual and documents carry the title once; hits get its value back from the title's. Keyword variants (an empty value would become `""`), normalized ones (the engine folds case and accents unlike Python) and "as you type" ones (their shingle subfields can't be reached by an alias) are filled by sift. Moving an existing index to this storage needs a `rebuild`.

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

The easiest way to define a custom analyzer is with the client's own analysis helpers: `elasticsearch.dsl.analyzer()`, `tokenizer()`, `token_filter()`, `char_filter()` and `normalizer()`, or their equivalents in `opensearchpy.helpers.analysis`. Put the object in `options`: sift uses its name in the mapping and adds its definition to the index's `analysis` settings itself.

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
```

This works for `analyzer`, `search_analyzer`, `search_quote_analyzer` and `normalizer`, including in multi-fields (`fields={...}`).

You can also write the definitions as plain JSON in `index_settings["analysis"]` and refer to them by name. Definitions there win when both define the same name.

```python
"OPTIONS": {
    "index_settings": {
        "analysis": {
            "analyzer": {"my_text": {"tokenizer": "standard", "filter": ["lowercase", "asciifolding"]}},
        }
    }
}
```

**Seeing what an analyzer does:** `backend.analyze(ArticleIndex, "body", "De huizen")` returns the tokens Elasticsearch makes of the text, through its analyze API. The admin index page has an **Analyze text** form for the same.

**Changing an analyzer** needs a rebuild: engines can't change it on an existing index, and `setup` says so.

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
