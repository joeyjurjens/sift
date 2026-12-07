# SQLite

Real full-text search (FTS5) in a file, for small sites, development and tests.

## Configure

In Django, the backend runs on Django's own connection: SQLAlchemy only builds the SQL. See [PostgreSQL and SQLite in Django](../django/database-backends.md), which also covers filtering with querysets.

```python
# Django
{
    "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
    "OPTIONS": {"database": "default"},
}

# Without Django (pip install py-sift[sql])
{
    "BACKEND": "sift.backends.sqlite.SQLiteBackend",
    "OPTIONS": {"url": "sqlite:///search.db"},
}
```

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | Django only: the `DATABASES` alias |
| `url` / `engine` | | Without Django: a SQLAlchemy URL or `Engine` |
| `table` | `"sift_documents"` | The documents table; the FTS tables are named after it |
| `tokenize` | `"unicode61 remove_diacritics 2"` | The [FTS5 tokenizer](https://www.sqlite.org/fts5.html#tokenizers). `"porter unicode61"` adds English stemming. |

Your Python's SQLite needs FTS5. Most builds have it, and `setup` says so if yours doesn't.

## How your index is stored

- **A documents table:** `index_name`, `doc_id`, `data` (JSON).
- **An FTS5 table,** with one row per searchable field per document, so matches can be ranked per field.
- **An `fts5vocab` table** over it, for "did you mean".

## Text matching and ranking

| Query | Compiled to |
|---|---|
| `Match` | the words (letters, digits and combining marks) quoted, joined with `OR`; with `Operator.AND`, one lookup per word, intersected (`INTERSECT`), so every word is found in any of the fields and long queries stay within SQLite's 64 joins |
| `Phrase` | an FTS5 phrase `"…"` |
| `Autocomplete` | all words, the last as a prefix (`"pol"*`), intersected like `Operator.AND` |
| `Fuzzy` | unsupported |

**What sift chooses, and what you can change:**

- **Ranking** is FTS5's BM25, through its `rank` column, with FTS5's default parameters. For each field, the BM25 score is multiplied by the field's `boost`, and the fields are summed. BM25's parameters and per-column weights aren't configurable.
- **Language analysis** comes from `tokenize`, for the whole backend: case folding, diacritics, and stemming with `porter`.
- **Highlighting** uses FTS5's `highlight()`; sift cuts snippets itself.

## Filters, facets and sorting

- **JSON values** are read with `json_extract`. Those reads aren't indexed, so filters and sorts scan the index's rows. That's fine at the sizes SQLite search is used for.
- **`startswith`** is case-sensitive.
- **Geo distance, histogram buckets and vector scores** are computed by small Python functions registered on the connection.
- **Deletes** are chunked under SQLite's parameter limit.
- **Searchable fields:** at most 64 per index.

## Native, emulated, unsupported

- **Unsupported:** `Fuzzy`.
- **Emulated:** synonyms and stopwords, through the query; [facet value search](../searching.md#searching-within-a-facets-values), filtered from the 1,000 most common values.
- **"Did you mean"** only considers words with the same first letter as the typed one.
- **Vectors** are scored exactly, by a full scan within the filters.
- Everything else is native.

## Escape hatches

`search.native(hook)` gets the `SqlRequest`, as with [PostgreSQL](postgres.md#escape-hatches):

```python
import sqlalchemy as sa


def only_cabins(request):
    request.where.append(
        sa.func.json_extract(request.table.c.data, "$.kind") == "cabin"
    )
```
