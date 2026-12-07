---
title: PostgreSQL
description: Full-text search in your PostgreSQL database - options, storage, ranking, and what's native or emulated.
---

Full-text search in the database you already have: no extra service, writes that join your transactions, and stemming for many languages.

```python
# Django: runs on a Django database connection
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default", "config": "english", "fuzzy": True},
    },
}

# Without Django: pip install "python-sift[sql]" psycopg
sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {"url": "postgresql+psycopg://user:pass@host/db"},
        }
    }
)
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | Django: the `DATABASES` alias |
| `url`, `engine` | | Without Django: a SQLAlchemy URL, or an existing `Engine` |
| `async_url`, `async_engine` | | Without Django: an async URL (`postgresql+psycopg://...`, `postgresql+asyncpg://...`) or `AsyncEngine`. Without it, async searches run in a worker thread. |
| `table` | `"sift_documents"` | The table every index is stored in |
| `config` | `"english"` | The [text search configuration](https://www.postgresql.org/docs/current/textsearch-configuration.html) for fields without a `language`: `"dutch"`, `"german"`, `"simple"` (no stemming) |
| `rank` | `"ts_rank"` | `"ts_rank"` (how often words occur) or `"ts_rank_cd"` (also how close together) |
| `rank_normalization` | `0` | PostgreSQL's [normalization flags](https://www.postgresql.org/docs/current/textsearch-controls.html#TEXTSEARCH-RANKING), summed. `0` ignores document length. |
| `fuzzy` | `False` | `Fuzzy` queries and "did you mean", through `pg_trgm` |
| `vectors` | `False` | Vector search, through `pgvector` |
| `vector_index` | `{}` | HNSW tuning: `m` and `ef_construction` (rebuild to change), `ef_search` (per search) |

`sift setup` creates the extensions it needs, which takes the privilege to do so. Or have a superuser run `CREATE EXTENSION pg_trgm` and `CREATE EXTENSION vector` first.

## How it runs in Django

The search SQL is built with SQLAlchemy Core and run on Django's own connection. SQLAlchemy never connects by itself.

- Your `DATABASES` settings are used. There's no second pool to configure.
- Search writes join Django transactions. Saving a model and updating its document commit or roll back together.
- Queries appear in `connection.queries`, the debug toolbar and `django.db.backends` logging.
- `TestCase` rollbacks undo search writes too.
- Async views run searches through `sync_to_async`.

## How your index is stored

One table holds every index: `index_name`, `doc_id`, `data` (the document as JSONB) and `search` (a `tsvector` over the searchable fields). It isn't a Django model and has no migrations; `sift setup` creates it, with:

- a GIN index on `search`, for text matching;
- a GIN index on `data` (`jsonb_path_ops`), for equality filters;
- per index, partial expression indexes for each `sortable` field and each `filterable` number or date field;
- with `vectors`, a partial HNSW index per vector field.

Rebuilds write the new documents under a staging name, then swap them in within one transaction.

PostgreSQL's `text` and `jsonb` can't hold the NUL character (`\x00`). A document with one in its id or any value raises `DocumentError`, naming the field, before any document of the batch is written. Remove it in `prepare()`.

## Text matching and ranking

| Query | Compiled to |
|---|---|
| `Match`, any word | One `plainto_tsquery` per word, OR-ed |
| `Match`, all words | `plainto_tsquery(text)` |
| `Phrase` | `phraseto_tsquery` |
| `Autocomplete` | `to_tsquery` with the last word as a prefix (`'pol':*`) |
| `Fuzzy` (with `fuzzy`) | `pg_trgm` word similarity (`<%`), ranked by `word_similarity` |

- **Languages.** Each text field is analysed in its own `language` with PostgreSQL's configuration for it (`"nl"` uses `dutch`). Fields without one use `config`. Stemmers differ per engine: PostgreSQL's Dutch keeps "fietsen" and "fiets" apart, where Elasticsearch's doesn't.
- **Ranking.** The score is the sum over the searched fields of `boost × rank(field, query)`. `tsvector` weight classes (A–D) aren't used: boosts can be any number.
- **Typo tolerance** matches words above `pg_trgm.word_similarity_threshold` (0.6 by default). Change it with `ALTER DATABASE ... SET pg_trgm.word_similarity_threshold = 0.5`. `Fuzzy`'s `distance` is ignored.
- **`fields=`** builds `to_tsvector` per field at query time. That's exact, but not index-backed, so it's slower on big tables.
- **Highlighting** uses `ts_headline`; sift cuts snippets itself.
- **`backend.analyze(index, field, text)`** returns the lexemes, through `ts_debug`.

## Filters, facets, sorting

- Equality compiles to JSONB containment (`data @> ...`), served by the GIN index.
- Ranges and sorting cast the JSON value, matching the expression indexes.
- Facets run one `GROUP BY` query each.
- Geo filters and distance sorting compute the haversine distance in SQL, without PostGIS. There's no spatial index, so they scan within the other filters.
- Totals are exact, with a `count(*)` per search.
- Fine into the hundreds of thousands of documents.

## Native, emulated, unsupported

| | |
|---|---|
| **Emulated** | Synonyms (query expansion), stopwords (removed from queries, on top of `config`'s own), search box syntax (parsed by sift), more like this (one extra request), facet value search (from the 1,000 most common values), hybrid search (two searches fused) |
| **Needs an option** | `Fuzzy` and "did you mean": `fuzzy`. Vectors: `vectors`. |
| **Unsupported** | Snapshots, custom analyzers |
| **Native** | Everything else |

With pgvector 0.8+, filtered vector searches use iterative index scans, so they still return `k` hits.

## Engine features and how to reach them

| Feature | How |
|---|---|
| Text search configuration (`unaccent`, a custom `CREATE TEXT SEARCH CONFIGURATION`) | `config` option |
| `ts_rank` or `ts_rank_cd`, normalization | `rank`, `rank_normalization` options |
| Trigram threshold | A PostgreSQL setting |
| pgvector HNSW parameters | `vector_index` option |
| `websearch_to_tsquery`-style input | `sift.UserQuery`, parsed by sift |
| Anything SQL | [`native()`](../../guides/engine-features.md#native-hooks): SQLAlchemy conditions on `request.table` |
| Django querysets | [`sift.in_queryset()`](../../guides/security.md#permissions-in-other-tables), as a subquery |
| PostGIS | Not used |

## Next

- [Features per backend](index.md)
- [SQLite](sqlite.md)
- [Choosing a backend](../../start/choosing-a-backend.md)
