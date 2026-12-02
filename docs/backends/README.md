# Backends

- [Choosing a backend](#choosing-a-backend)
- [Configuring backends](#configuring-backends)
- [What each backend supports](#what-each-backend-supports)
- [Checking support in code](#checking-support-in-code)
- [Errors](#errors)

[Engine features and how to reach them](engine-features.md) lists, per engine, what's in sift's API, reachable through options or `native()`, or not yet reachable.

Per backend: [PostgreSQL](postgres.md) · [SQLite](sqlite.md) · [Elasticsearch and OpenSearch](elasticsearch.md) · [Meilisearch](meilisearch.md) · [Typesense](typesense.md) · [Solr](solr.md) · [Memory](memory.md). Each page covers the options, what sift chooses by default (ranking, text analysis) and how to change it, and what's native, emulated or unsupported.

## Choosing a backend

| Backend | Good for | Watch out for |
|---|---|---|
| **PostgreSQL** | Search inside your existing database: no extra service, transactional writes, solid full-text search with stemming | Ranking is simpler than BM25; facets and geo are SQL scans, fine into the hundreds of thousands of documents |
| **SQLite** | Small sites, development, tests that need real full-text search | No typo tolerance; JSON filters aren't indexed |
| **Elasticsearch / OpenSearch** | Large indexes, the richest query language, analyzers per field, aggregations | A cluster to run; writes become visible after a refresh |
| **Meilisearch** | Instant, typo-tolerant search with little tuning; great for search-as-you-type | One query string per search; no per-query numeric boosts; writes are tasks |
| **Typesense** | Similar to Meilisearch, with native pinning, range facets and grouping | One query string per search; no cursors; filters have no NOT |
| **Solr** | Mature full-text search already in many stacks: BM25, rich facets, function-query boosts, spatial and vectors | Needs SolrCloud; writes become visible after a commit |
| **Memory** | Unit tests and prototypes | Everything in one process's memory |

An index can live on several backends at once, e.g. PostgreSQL for the admin and Meilisearch for the site. Set `Meta.backends = ("default", "site")`: writes go to all of them, and searches pick one with `.using()`.

## Configuring backends

Backends are configured like Django's `DATABASES`: a dict of aliases.

**Django** reads `settings.SEARCH_BACKENDS`:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default", "config": "english"},
    },
    "site": {
        "BACKEND": "sift.backends.meilisearch.MeilisearchBackend",
        "OPTIONS": {"url": "http://localhost:7700", "api_key": env("MEILI_KEY")},
        "CACHE": {"TIMEOUT": 60},  # optional result cache, see Caching
    },
}
```

**Without Django**, configure once at startup:

```python
sift.search_backends.configure({"default": {...}})  # or a callable returning the dict
```

| Backend | `BACKEND` | Install |
|---|---|---|
| PostgreSQL | `django_sift.backends.postgres.PostgresBackend` (Django), `sift.backends.postgres.PostgresBackend` (SQLAlchemy) | included in django-sift; `py-sift[sql]` plus a driver |
| SQLite | `django_sift.backends.sqlite.SQLiteBackend`, `sift.backends.sqlite.SQLiteBackend` | included in django-sift; `py-sift[sql]` |
| Elasticsearch 9 | `sift.backends.elasticsearch.ElasticsearchBackend` | `[elasticsearch]` |
| OpenSearch 2/3 | `sift.backends.opensearch.OpenSearchBackend` | `[opensearch]` |
| Meilisearch 1.x | `sift.backends.meilisearch.MeilisearchBackend` | `[meilisearch]` |
| Typesense 30+ | `sift.backends.typesense.TypesenseBackend` | `[typesense]` |
| Solr 9 (SolrCloud) | `sift.backends.solr.SolrBackend` | `[solr]` |
| Memory | `sift.backends.memory.MemoryBackend` | included |

Each backend's `OPTIONS` are listed on its page; [Settings](../settings.md) has everything in one place.

**Storage is created by sift**, like a search engine creates its index: run `manage.py sift setup` (or let the first update or rebuild do it). Index changes never need Django migrations. When you add fields, `setup` applies them in place where the engine can. When it can't, it tells you to run `sift rebuild`.

`manage.py check` reports configuration problems, such as a PostgreSQL backend pointed at a SQLite database.

## What each backend supports

✓ native · **E** emulated by sift (correct, but costs extra queries or work) · blank: unsupported, the search raises `UnsupportedFeature`.

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch / OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|
| Text: match, phrase, field boosts | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Combined text queries (`a \| b`) | ✓ | ✓ | ✓ | ✓ | | | ✓ |
| Autocomplete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Custom analyzers (`analyzer=`, admin Analyzers) | | | | ✓ | | | ✓ field types |
| Per-field language (`language=`) | | one per backend (`config`) | | ✓ analyzers | tokenization only | ✓ locale, stemming | ✓ `text_<lang>` |
| Typo tolerance (`Fuzzy`) | | with `fuzzy: True` | | ✓ | ✓ always on | ✓ | ✓ |
| Filters, `startswith` | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ (no excluding by `startswith`) | ✓ |
| Object and nested fields | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| One nested element matching several conditions (`match()`) | ✓ | ✓ | ✓ | ✓ | | ✓ (no negation inside) | ✓ block join |
| Geo: radius, bounding box, polygon | ✓ | ✓ | ✓ | ✓ | ✓ one geo field | ✓ (no excluding) | ✓ |
| Sort by distance | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Terms facets | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Multi-select facets | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Histograms | ✓ | ✓ | ✓ | ✓ | E (≤ 100 buckets) | E (≤ 100 buckets) | E (two requests) |
| Range facets, stats | ✓ | ✓ | ✓ | ✓ | E | E | ✓ |
| Facet value search (`facet_values()`) | E | E | E | ✓ | ✓ | ✓ | E |
| Highlighting, snippets | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Analyze text (`analyze()`) | | ✓ | | ✓ | | | ✓ |
| Ranking boosts (`boost()`) | ✓ | ✓ | ✓ | ✓ | | | ✓ |
| Pinned results | ✓ | ✓ | ✓ | ✓ (OpenSearch: E) | E | ✓ | E |
| Synonyms | E (query expansion) | E | E | E | ✓ | ✓ | ✓ managed |
| Stopwords | E (removed from queries) | E, plus `config`'s own | E | E | ✓ | ✓ | ✓ managed |
| Collapse (`collapse()`) | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| More like this (`similar_to()`) | E | E | E | ✓ | E | E | E |
| "Did you mean" (`suggest()`) | ✓ | with `fuzzy: True` | ✓ | ✓ | E | E | ✓ |
| Snapshots (`snapshot()`, consistent paging) | | | | ✓ point in time | | | |
| `scan()` (every hit) | ✓ | ✓ | ✓ | ✓ over a snapshot | ✓ (text searches need `order_by()`) | | ✓ |
| Cursors | ✓ | ✓ | ✓ | ✓ | ✓ (not by relevance) | | ✓ `cursorMark` |
| Embedding in the engine | | | | OpenSearch | ✓ | ✓ | |
| Vector search | ✓ exact | with `vectors: True` | ✓ exact | ✓ | ✓ cosine only | ✓ cosine, inner product | ✓ |
| Hybrid search | E (rank fusion) | E | E | E (OpenSearch: ✓ `hybrid` query) | ✓ native | ✓ for engine-embedded fields, else E | E |
| Atomic rebuilds | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Writes visible | at once | at once | at once | after refresh | after the task | at once | after a commit (`commit_within`) |
| Max page size | | | | | | 250 | |
| Max paging depth (page × size) | | | | 10,000 (`max_result_window`) | `max_total_hits` (1,000) | | |

## Checking support in code

```python
backend = sift.search_backends["default"]
backend.features.has(sift.Feature.TEXT_FUZZY)  # True / False
backend.features.support(
    sift.Feature.PINNED
)  # Support.NATIVE, Support.EMULATED or None
backend.features.as_dict()  # everything, grouped: {"text": {"fuzzy": ...}, ...}
```

The admin shows the same per backend on each index's page.

## Errors

| Error | Means |
|---|---|
| `UnsupportedFeature` | The backend can't do what the search asks; the message names the feature and usually a way out. Raised before anything is sent. |
| `FieldError` | An unknown field, a field used for something it isn't declared for, or an unknown lookup |
| `InvalidBackend` | An alias isn't configured, or its `BACKEND` can't be imported |
| `ConfigurationError` | Invalid options, or storage that can't be changed in place (rebuild) |
| `RegistryError` | Two indexes claim the same name |
| `InvalidCursor` | A cursor from another sort, or a forged one |
