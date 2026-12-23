---
title: SQLite
description: The SQLite backend's options, storage, text matching and ranking, and which features are native or emulated.
---

The SQLite backend runs full-text search in a SQLite database file, using SQLite's FTS5 extension. It suits small sites, development and tests.

There are two backend classes. `django_sift.backends.sqlite.SQLiteBackend` runs on a Django database connection:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"database": "default"},
    },
}
```

`python_sift.backends.sqlite.SQLiteBackend` connects through SQLAlchemy, without Django. Install it with `pip install "python-sift[sql]"`:

```python
import python_sift as sift

sift.search_backends.configure(
    {
        "default": {
            "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
            "OPTIONS": {"url": "sqlite:///search.db"},
        }
    }
)
```

The SQLite library that your Python uses must include FTS5. Most builds do. If yours doesn't, `sift setup` says so.

In Django, the backend runs on Django's own connection, the same way as the [PostgreSQL backend](postgres.md#how-it-runs-in-django).

## Options

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | With Django: the `DATABASES` alias to use. |
| `url`, `engine` | None | Without Django: a SQLAlchemy URL, or an `Engine`. |
| `table` | `"sift_documents"` | The documents table. The FTS tables are named after it. |
| `tokenize` | `"unicode61 remove_diacritics 2"` | The [FTS5 tokenizer](https://www.sqlite.org/fts5.html#tokenizers). `"porter unicode61"` adds English stemming. It can't contain quotes. |

## How your index is stored

`sift setup` creates four tables:

| Table | Holds |
|---|---|
| The documents table | One row per document, with `index_name`, `doc_id` and `data` (the document as JSON). |
| An FTS5 table | One row per searchable field of each document, plus one extra row for a field's stems or custom analyzer tokens. |
| Two `fts5vocab` tables over the FTS5 table | Every occurrence of each word, for "did you mean", and each distinct word, for typo matching. |

## Text matching and ranking

| Query | Compiled to |
|---|---|
| `Match`, any word | The words, each quoted, joined with `OR`. A word is a run of letters, digits and combining marks. |
| `Match`, all words (`Operator.AND`) | One lookup per word, combined with `INTERSECT`. Each word must occur in at least one of the fields. This keeps long queries within SQLite's limit of 64 joins. |
| `Phrase` | An FTS5 phrase, or an FTS5 lookup with a position check for [custom analyzers](#custom-analyzers) that change token positions |
| `Autocomplete` | All the words, with the last as a prefix (`"pol"*`), combined like `Operator.AND` |
| `Fuzzy` | The indexed words within each typed word's typos, found in FTS5's vocabulary (`fts5vocab`) and counted by a Python function on the connection. A word spelled right counts fully, one with typos half. Follows the [typo rules](../../guides/searching.md#typo-rules). |

Ranking uses FTS5's BM25 with its default parameters. If a field matches through both the original words and their stems, sift keeps the better score. Each field's score is multiplied by the field's boost, and the scores are summed. The BM25 parameters can't be configured.

For a multiword `Match`, FTS5's `NEAR` gives a field extra score when all the search words occur in any order with at most three other tokens between them. Consecutive words get a second bonus. For example, a search for "blue jacket" ranks "Blue jacket, size medium" above "Jacket, size medium, blue", all else equal. Words farther apart or in different fields still match as usual. Distance is measured in indexed tokens. With custom analyzers or the `trigram` tokenizer, even neighboring words can be too many tokens apart for the bonus.

Set `TextField(language="nl")` to match Dutch word forms: "katten" finds "kat". For each [supported language](../../guides/fields.md#text-fields), sift uses Snowball in Python when indexing and searching. This costs an extra FTS5 row per field with a language. Rebuild after changing the language. A language doesn't add a stopword list.

`Match`, `Phrase` and the complete words in `Autocomplete` search both the original words and their stems. This keeps accent-insensitive matching and lets you search existing documents before you rebuild to add word forms. Prefixes, `Fuzzy` and spelling suggestions use the original words.

The `tokenize` option applies to every row, including fields without a known language. With `porter unicode61`, SQLite stems English itself, even for prefixes and spelling suggestions. Use the default tokenizer for mixed languages, so English stemming doesn't apply to other languages. When `behave_like` names an engine without stemming, sift leaves `porter` out when creating the table. SQLite can't change the tokenizer of an existing FTS5 table.

Highlighting uses FTS5's `highlight()` function. sift puts the marks on the original words and cuts the snippets itself.

### Custom analyzers

With `TextField(analyzer=...)`, sift runs the [analyzer](../../guides/fields.md#analyzers) in Python when indexing and searching. It takes the place of `language`. Rebuild after adding or changing one. Use `backend.explain(analyzer, text)` to inspect its steps, or pass `searching=True` to see the search tokens.

`Match`, `Phrase` and `Autocomplete` search only the analyzer's tokens, encoded so FTS5 won't change their case, accents or punctuation. For example, a whitespace tokenizer keeps `AB-12` together. A keyword tokenizer keeps a whole value, including spaces, together. For a list, each item is analyzed separately. The original text stays available for results, highlights, `Fuzzy` and spelling suggestions.

`AND` and `at_least` can match words across fields. A word the analyzer drops, such as a stopword, doesn't count towards that field's minimum.

For `Phrase`, prefixes of a word share its position, and a stopword leaves a gap. For example, with `search_as_you_type`, `"desk lamp"` matches "Desk lamp" but not "Lamp desk" or "Desk reading lamp". When an analyzer adds or drops tokens, FTS5 finds candidates and sift checks the word positions in the original text.

## Filters, facets and sorting

- Values are read from the JSON with `json_extract`. These reads aren't indexed, so filters and sorting scan the rows of the index. At the sizes SQLite search is used for, this is fast enough.
- The `startswith` lookup is case-sensitive.
- Geo distances, histogram buckets and vector scores are computed by small Python functions registered on the connection.
- An index can have at most 64 searchable fields.

## Native, emulated and unsupported features

| State | Features |
|---|---|
| Emulated | Custom analyzers, per-field `language` and stemming (except English with `porter`), `Fuzzy` and typo rules (through FTS5's vocabulary), synonyms and stopwords (applied to the query), search box syntax, more like this (one extra request), facet value search (from the 1,000 most common values), hybrid search (two searches, fused) |
| Limited | "Did you mean" only suggests words with the same first letter. Vector search is exact: it scans the rows that pass the filters. |
| [Snapshots](../../guides/searching.md#snapshots) | Keeps up to 10,000 ordered hits in the backend instance |
| Unsupported | `analyze()` |
| Native | Everything else |

## Engine features

| Feature | How to use it |
|---|---|
| The FTS5 tokenizers `unicode61`, `porter` and `trigram` | The `tokenize` option |
| BM25 column weights | Not used. Field boosts multiply each field's score instead. |
| The `spellfix1` and `sqlite-vec` extensions | Not used. Suggestions and vector scoring work without extensions. |
| Any SQL | [`native()`](../../guides/engine-features.md#native-hooks), with SQLAlchemy conditions on `request.table` |

This hook keeps only documents whose `kind` is `"cabin"`:

```python
import sqlalchemy as sa


def only_cabins(request):
    request.where.append(
        sa.func.json_extract(request.table.c.data, "$.kind") == "cabin"
    )
```

## See also

- [Features per backend](index.md)
- [PostgreSQL](postgres.md)
