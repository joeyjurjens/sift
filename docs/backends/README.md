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

`manage.py check` reports configuration problems, such as a PostgreSQL backend pointed at a SQLite database; `manage.py check --deploy` also asks each engine whether it answers.

## What each backend supports

✓ native · **E** emulated by sift (correct, but costs extra queries or work) · blank: unsupported, the search raises `UnsupportedFeature`.

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch / OpenSearch | Meilisearch | Typesense | Solr |
|---|---|---|---|---|---|---|---|
| Text: match, phrase, field boosts | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Combined text queries (`a \| b`) | ✓ | ✓ | ✓ | ✓ | | | ✓ |
| Autocomplete | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Custom analyzers (`analyzer=`, admin Analyzers) | | | | ✓ | | | ✓ field types |
| Per-field language (`language=`) | | ✓ a configuration per field | | ✓ analyzers | tokenization only | ✓ locale, stemming | ✓ `text_<lang>` |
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
| Variants (`variant_of=`) | E | E | E | ✓ text variants: multi-fields; E others | E | E | ✓ text variants: `copyField`; E others |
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
    sift.Feature.RANKING_PINNED
)  # Support.NATIVE, Support.EMULATED or None
backend.features.as_dict()  # everything, grouped: {"text": {"fuzzy": ...}, ...}
```

The admin shows the same per backend on each index's page.

## Catching unsupported features before production

An unsupported feature fails loudly, but at the moment a search uses it: in production, on a page nobody tried against that engine, it's a visitor who finds out. Two things move that earlier.

**Checks over the searches you run.** `manage.py check` (a system check, tag `search`) and `manage.py sift check` make the searches the project is known to run and ask each backend an index is routed to whether it would take them. Nothing is sent: the backend validates each search and builds its request where it can without connecting. The searches are:

- each index's text search, each [search profile](../searching.md) and autocomplete;
- every search page, with nothing typed and with text: the managed forms (the default form included, with the admin's adjustments when the database can be read);
- every search view in the URLconf (Django's and DRF's), built as the view builds it for a request from an anonymous visitor: its form, filterset, what `get_base_search()` adds (scoping, a boost, a collapse), the fields a JSON view returns. Views whose search needs more than a URL can give (a customer from the session) are skipped;
- the console's search preview, which highlights matches.

Errors (`django_sift.E101`: a search the backend would refuse) fail the command; warnings (`W101`, `W102`: an analyzer or a field language the engine can't honour, so it's ignored) are worth reading. `sift check` exits non-zero on errors (`--strict`: on warnings too), so it fits CI:

```bash
# CI with production's settings, so each index is checked on its real engines:
DJANGO_SETTINGS_MODULE=project.settings.production python manage.py sift check
# Or without production's settings: every backend checked as if it were that engine.
python manage.py sift check --like sift.backends.elasticsearch.ElasticsearchBackend
```

**A development backend that behaves like production's.** Give the backend you develop and test on (memory, SQLite) `behave_like`, and it refuses what production's engine can't do, as well as what it can't itself, at runtime, in tests, and in the checks:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {
            "database": "default",
            # Production runs Meilisearch: refuse what it can't do.
            "behave_like": "sift.backends.meilisearch.MeilisearchBackend",
        },
    },
}
```

`behave_like` takes a backend's dotted path, or `{"BACKEND": ..., "OPTIONS": {...}}` when options change what the engine can do (PostgreSQL's `fuzzy`). Its features become what both engines offer: one either emulates counts as emulated, and limits are the stricter of the two. The engine named is never connected to.

Neither replaces running your tests against the production engine (the [shared conformance suite](../writing-a-backend.md) does that for sift itself): an engine can accept a request and still rank or analyse differently. Python's types can't do this either, since which backend a search meets is settled by settings at runtime.

## Errors

| Error | Means |
|---|---|
| `UnsupportedFeature` | The backend can't do what the search asks; the message names the feature and usually a way out. Raised before anything is sent. |
| `FieldError` | An unknown field, a field used for something it isn't declared for, or an unknown lookup |
| `InvalidBackend` | An alias isn't configured, or its `BACKEND` can't be imported |
| `ConfigurationError` | Invalid options, or storage that can't be changed in place (rebuild) |
| `RegistryError` | Two indexes claim the same name |
| `InvalidCursor` | A cursor from another sort, or a forged one |
| `InvalidSearch` | A search combines things that can't run together, such as `order_by()` or `after()` on a hybrid search. Raised as the search is built. |
| `InvalidRule` | A synonym rule that can't be read |
