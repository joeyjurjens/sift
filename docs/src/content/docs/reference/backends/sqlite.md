---
title: SQLite
description: Full-text search with SQLite FTS5 - options, storage, ranking, and what's native or emulated.
---

Real full-text search (FTS5) in a file, for small sites, development and tests.

```python
# Django
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"database": "default"},
    },
}

# Without Django: pip install "python-sift[sql]"
sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": "sqlite:///search.db"},
        }
    }
)
```

## Options

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | Django: the `DATABASES` alias |
| `url`, `engine` | | Without Django: a SQLAlchemy URL or `Engine` |
| `table` | `"sift_documents"` | The documents table. The FTS tables are named after it. |
| `tokenize` | `"unicode61 remove_diacritics 2"` | The [FTS5 tokenizer](https://www.sqlite.org/fts5.html#tokenizers). `"porter unicode61"` adds English stemming. |

Your Python's SQLite needs FTS5. Most builds have it, and `sift setup` says so if yours doesn't. In Django, the backend runs on Django's connection, like [PostgreSQL](postgres.md#how-it-runs-in-django).

## How your index is stored

- A documents table: `index_name`, `doc_id`, `data` (JSON).
- An FTS5 table with one row per searchable field per document, so matches can be ranked per field.
- An `fts5vocab` table over it, for "did you mean".

## Text matching and ranking

| Query | Compiled to |
|---|---|
| `Match` | The words (letters, digits and combining marks) quoted, joined with `OR`. With `Operator.AND`, one lookup per word, intersected (`INTERSECT`), so every word is found in any of the fields and long queries stay within SQLite's 64 joins. |
| `Phrase` | An FTS5 phrase |
| `Autocomplete` | All words, the last as a prefix (`"pol"*`), intersected like `Operator.AND` |
| `Fuzzy` | Unsupported |

- **Ranking** is FTS5's BM25 with its default parameters, multiplied per field by the field's `boost`, and summed. BM25's parameters aren't configurable.
- **Language analysis** comes from `tokenize`, for the whole backend.
- **Highlighting** uses FTS5's `highlight()`; sift cuts snippets itself.

## Filters, facets, sorting

- JSON values are read with `json_extract`. Those reads aren't indexed, so filters and sorts scan the index's rows. That's fine at the sizes SQLite search is used for.
- `startswith` is case-sensitive.
- Geo distance, histogram buckets and vector scores are computed by small Python functions registered on the connection.
- At most 64 searchable fields per index.

## Native, emulated, unsupported

| | |
|---|---|
| **Emulated** | Synonyms and stopwords (in the query), search box syntax, more like this (one extra request), facet value search (from the 1,000 most common values), hybrid search (two searches fused) |
| **Limited** | "Did you mean" only considers words with the same first letter. Vectors are scored exactly, by a scan within the filters. |
| **Unsupported** | `Fuzzy`, per-field `language`, custom analyzers, `analyze()`, snapshots |
| **Native** | Everything else |

## Engine features and how to reach them

| Feature | How |
|---|---|
| FTS5 tokenizers: `unicode61`, `porter`, `trigram` | `tokenize` option |
| BM25 column weights | Not used: field boosts multiply each field's score |
| `spellfix1`, `sqlite-vec` | Not used: suggestions and vector scoring work without extensions |
| Anything SQL | [`native()`](../../guides/engine-features.md#native-hooks): SQLAlchemy conditions on `request.table` |

```python
import sqlalchemy as sa


def only_cabins(request):
    request.where.append(
        sa.func.json_extract(request.table.c.data, "$.kind") == "cabin"
    )
```

## Next

- [Features per backend](index.md)
- [PostgreSQL](postgres.md)
