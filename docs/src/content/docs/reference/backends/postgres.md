---
title: PostgreSQL
description: The PostgreSQL backend's options, storage, text matching and ranking, and which features are native or emulated.
---

The PostgreSQL backend runs full-text search in a PostgreSQL database. It needs no separate search service. In Django, its writes take part in your transactions. It stems text in the many languages that PostgreSQL has text search configurations for.

There are two backend classes. `django_sift.backends.postgres.PostgresBackend` runs on a Django database connection:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default", "config": "english", "fuzzy": True},
    },
}
```

`python_sift.backends.postgres.PostgresBackend` connects through SQLAlchemy, without Django. Install it with `pip install "python-sift[sql]" psycopg`:

```python
import python_sift as sift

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
| `database` | `"default"` | With Django: the `DATABASES` alias to use. |
| `url`, `engine` | None | Without Django: a SQLAlchemy URL, or an existing `Engine`. |
| `async_url`, `async_engine` | None | Without Django: an async URL, such as `postgresql+psycopg://...` or `postgresql+asyncpg://...`, or an `AsyncEngine`. Without one, async searches run in a worker thread. |
| `table` | `"sift_documents"` | The table that stores every index. |
| `config` | `"english"` | The [text search configuration](https://www.postgresql.org/docs/current/textsearch-configuration.html) for fields without a `language`, such as `"dutch"` or `"german"`. `"simple"` doesn't stem. |
| `rank` | `"ts_rank"` | The ranking function. `"ts_rank"` ranks by how often the words occur. `"ts_rank_cd"` also considers how close together they are. |
| `rank_normalization` | `0` | PostgreSQL's [normalization flags](https://www.postgresql.org/docs/current/textsearch-controls.html#TEXTSEARCH-RANKING), summed, from 0 to 63. `0` ignores the document's length. |
| `fuzzy` | `False` | Uses `pg_trgm` for `Fuzzy` queries and "did you mean" instead of checking the vocabulary in sift. |
| `vectors` | `False` | Uses `pgvector` and HNSW indexes instead of comparing every candidate's vector. |
| `vector_index` | `{}` | HNSW index tuning. `m` and `ef_construction` apply when the index is built, so changing them needs a rebuild. `ef_search` applies to each search. |

`sift setup` creates the extensions that the enabled options need. The database user needs the privilege to create extensions. Alternatively, have a superuser run `CREATE EXTENSION pg_trgm` and `CREATE EXTENSION vector` first.

## How it runs in Django

sift builds the search SQL with SQLAlchemy Core and runs it on Django's own database connection. SQLAlchemy never opens a connection of its own. This has some consequences:

- The backend uses your `DATABASES` settings. There's no second connection pool to configure.
- Search writes take part in Django transactions. When you save a model, the model and its search document are committed or rolled back together.
- Search queries appear in `connection.queries`, in the Django Debug Toolbar, and in `django.db.backends` logging.
- `TestCase` rolls back search writes along with everything else.
- Async views run searches through `sync_to_async`.

## How your index is stored

A single table holds every index. It isn't a Django model and has no migrations. `sift setup` creates it. The table has these columns:

| Column | Holds |
|---|---|
| `index_name` | The name of the index the document belongs to. |
| `doc_id` | The document's id. |
| `data` | The document, as JSONB. |
| `search` | A `tsvector` over the document's searchable fields, including the tokens of fields with an [analyzer](#analyzers). |

`sift setup` also creates these indexes:

- a GIN index on `search`, for text matching;
- a GIN index on `data`, with `jsonb_path_ops`, for equality filters;
- for each sift index, partial expression indexes on each `sortable` field and on each `filterable` number or date field;
- with `vectors` enabled, a partial HNSW index for each vector field.

A rebuild writes the new documents under a staging name. It then swaps them in within one transaction.

PostgreSQL's `text` and `jsonb` types can't hold the NUL character (`\x00`). A document with a NUL in its id or in any value raises `DocumentError`, which names the field. sift raises it before it writes any document of the batch. Remove the character in `prepare()`.

## Text matching and ranking

| Query | Compiled to |
|---|---|
| `Match`, any word | One `plainto_tsquery` per word, combined with OR |
| `Match`, all words | `plainto_tsquery(text)` |
| `Phrase` | `phraseto_tsquery` |
| `Autocomplete` | `to_tsquery`, with the last word as a prefix (`'pol':*`) |
| `Fuzzy`, by default | sift counts typos against the words in the index |
| `Fuzzy`, with `fuzzy` enabled | `pg_trgm` word similarity (`<%`), ranked by `word_similarity` |

### Languages

Each text field is analysed with the PostgreSQL configuration for its `language`. For example, `"nl"` uses `dutch`. Fields without a `language` use the `config` option.

Stemmers differ between engines. For example, PostgreSQL's Dutch stemmer keeps "fietsen" and "fiets" apart, while Elasticsearch's Dutch stemmer reduces them to the same word.

### Analyzers

A text field with an [`analyzer`](../../guides/fields.md#analyzers) uses its steps instead of a `language` or `config`. sift runs them in Python when a document is written and when someone searches. Rebuild after adding or changing an analyzer.

The tokens are stored in the `search` column, each marked with its field's name, so the same GIN index serves them. The document in `data`, the hits and the highlights keep the original text.

- Each field reads the query its own way. A field with the `exact_insensitive` preset compares the whole query, spaces included. Without a `lowercase` step, case matters.
- With `Operator.AND` and `at_least`, each word may match in a different field. A word that a field leaves out, such as a stopword, isn't required of documents that match that field on another word.
- A word split by the `word_parts` step matches as written, joined, or as its parts next to each other.
- A prefix is compared with the stored tokens. Where the field stems, an unfinished word that is already longer than its stem, such as "runni" for "running", finds nothing.
- `Fuzzy` counts typos between the field's own tokens. With the `fuzzy` option, `pg_trgm` compares the original text and ignores the analyzer.
- "Did you mean" suggests lowercase words, so it can't correct a word that a case-sensitive field only has with capitals.

Every distinct token is stored, so a `prefixes` step makes the column and its index larger. PostgreSQL refuses a document whose `search` value is over 1 MB. Positions stop at 16,383, so phrases aren't reliable after that many words in a document. The stopword lists are short lists of sift's own, and stems come from Snowball in Python, so a few words can differ from a field with the same `language`.

With `word_parts`, a phrase tries at most 64 alternative spellings. A joined word followed by another word can cover up to eight parts. The joined spelling includes all the parts: "desklamp40w" finds "DeskLamp-40W", but "desklamp 40W" doesn't.

### Ranking

A document's score is the sum, over the searched fields, of the field's boost times `rank(field, query)`. sift doesn't use the `tsvector` weight classes A to D, so a boost can be any number.

### Typo tolerance

By default, sift keeps the original words (up to 255 characters) in a separate `<table>_words` table. Rebuild existing indexes to fill it. Checking typos costs more as the vocabulary grows. Words from deleted documents can stay in the vocabulary until you clear or rebuild the index.

With `fuzzy` enabled, a word matches when its similarity is above `pg_trgm.word_similarity_threshold`, which is 0.6 by default. To change the threshold, run `ALTER DATABASE ... SET pg_trgm.word_similarity_threshold = 0.5`. Trigram similarity counts no typos, so [typo rules](../../guides/searching.md#typo-rules) are approximated: a word that may have no typos (too short, kept exact, or with digits) must match as typed, and the others match by similarity.

### Other details

A search limited with `fields=` builds a `to_tsvector` for each field when the query runs. The GIN index first finds the documents with the words in any field, so this costs more the more documents that is. A search of only fields with an analyzer skips this step, because their tokens are stored per field.

Highlighting uses `ts_headline`. sift cuts the snippets itself.

`backend.analyze(index, field, text)` returns the lexemes that PostgreSQL makes of the text, using `ts_debug`, or the tokens of the field's analyzer.

## Filters, facets and sorting

- Equality filters compile to JSONB containment (`data @> ...`). The GIN index on `data` serves them.
- Range filters and sorting cast the JSON value, the same way the expression indexes do, so they can use those indexes.
- Each facet runs one `GROUP BY` query.
- Geo filters and sorting by distance compute the haversine distance in SQL. PostGIS isn't used. There's no spatial index, so these scan the rows that the other filters leave.
- Totals are exact. Each search runs a `count(*)`.

The backend performs well into the hundreds of thousands of documents.

## Native, emulated and unsupported features

| State | Features |
|---|---|
| Emulated | [Custom analyzers](#analyzers), synonyms (added to the query), stopwords (removed from the query, in addition to `config`'s own), search box syntax (parsed by sift), more like this (one extra request), facet value search (from the 1,000 most common values), hybrid search (two searches, fused) |
| Emulated by default | `Fuzzy` and "did you mean". Set `fuzzy` to use `pg_trgm` instead. |
| Vector search | Exact in SQL by default. Set `vectors` to use `pgvector`. |
| [Snapshots](../../guides/searching.md#snapshots) | Keeps up to 10,000 ordered hits in the backend instance |
| Native | Everything else |

By default, PostgreSQL compares the query with the JSONB vector of every document that passes the filters. This needs no extension or rebuild. The cost grows with the number of candidates and dimensions.

With pgvector 0.8 or later, filtered vector searches use iterative index scans. They still return `k` hits when the filters exclude many of the nearest vectors.

## Engine features

| Feature | How to use it |
|---|---|
| A text search configuration, such as one with `unaccent` or one made with `CREATE TEXT SEARCH CONFIGURATION` | The `config` option |
| `ts_rank` or `ts_rank_cd`, and normalization | The `rank` and `rank_normalization` options |
| The trigram similarity threshold | The `pg_trgm.word_similarity_threshold` PostgreSQL setting |
| pgvector HNSW parameters | The `vector_index` option |
| `websearch_to_tsquery`-style input | `sift.UserQuery`, which sift parses itself |
| Any SQL | [`native()`](../../guides/engine-features.md#native-hooks), with SQLAlchemy conditions on `request.table` |
| Filtering by a Django queryset | [`sift.in_queryset()`](../../django/security.md#permissions-in-other-tables), run as a subquery |
| PostGIS | Not used |

## See also

- [Features per backend](index.md)
- [SQLite](sqlite.md)
- [Choosing a backend](../../start/choosing-a-backend.md)
