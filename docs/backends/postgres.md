# PostgreSQL

Full-text search in the database you already have: no extra service, writes that join your transactions, and stemming and stopwords for many languages.

## Configure

In Django, the backend runs on Django's own connection: SQLAlchemy only builds the SQL. See [PostgreSQL and SQLite in Django](../django/database-backends.md), which also covers filtering with querysets.

```python
# Django: runs on a Django database
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default", "config": "english"},
    },
}

# Without Django: a SQLAlchemy URL or engine (pip install py-sift[sql] psycopg)
{
    "BACKEND": "sift.backends.postgres.PostgresBackend",
    "OPTIONS": {"url": "postgresql+psycopg://user:pass@host/db"},
}  # or {"engine": engine}
```

| Option | Default | Meaning |
|---|---|---|
| `database` | `"default"` | Django only: the `DATABASES` alias to use |
| `url` / `engine` | | Without Django: a SQLAlchemy URL, or an existing `Engine` |
| `async_url` / `async_engine` | | Without Django: an async SQLAlchemy URL (e.g. `postgresql+psycopg://...` or `postgresql+asyncpg://...`), or an `AsyncEngine`, for `aexecute()` that doesn't block the event loop. sift's search code runs on it through `run_sync`; from `async_url`, sift keeps an engine per event loop. Without it, async searches run in a worker thread |
| `table` | `"sift_documents"` | The table every index is stored in |
| `config` | `"english"` | The [text search configuration](https://www.postgresql.org/docs/current/textsearch-configuration.html): stemming and stopwords, e.g. `"dutch"`, `"german"`, `"simple"` (no stemming) |
| `rank` | `"ts_rank"` | The ranking function: `"ts_rank"` (how often the words occur) or `"ts_rank_cd"` (cover density: also how close together) |
| `rank_normalization` | `0` | PostgreSQL's [normalization flags](https://www.postgresql.org/docs/current/textsearch-controls.html#TEXTSEARCH-RANKING), summed: `1` divides by 1 + the log of the document length, `2` by its length, `32` scales to 0–1, ... `0` ignores length, so long documents rank higher |
| `fuzzy` | `False` | `True` enables `Fuzzy` queries and "did you mean", through the `pg_trgm` extension |
| `vectors` | `False` | `True` enables vector search, through the `pgvector` extension |
| `vector_index` | `{}` | HNSW tuning: `m` and `ef_construction` (when the index is built; rebuild to change them) and `ef_search` (per search), e.g. `{"m": 24, "ef_construction": 128, "ef_search": 100}`. pgvector's defaults otherwise |

`setup` creates the extensions it needs, which takes the privilege to do so. Alternatively, have a superuser run `CREATE EXTENSION pg_trgm` / `vector` beforehand.

## How your index is stored

One table holds every index: `index_name`, `doc_id`, `data` (the document as JSONB) and `search` (a `tsvector` over all searchable fields). `setup` creates:

- a GIN index on `search`, for text matching;
- a GIN index on `data` (`jsonb_path_ops`), for equality filters;
- per index, partial expression indexes for each `sortable` field and each `filterable` number or date field, for ranges and sorting;
- with `vectors`, a partial HNSW index per vector field.

PostgreSQL's `text` and `jsonb` can't hold the NUL character (`\x00`): a document with one in its id or any value raises `DocumentError`, naming the field, before any document of the batch is written. Remove it in `prepare()` (or wherever your documents come from).

## Text matching and ranking

| Query | Compiled to |
|---|---|
| `Match`, any word (default) | one `plainto_tsquery` per word, OR-ed (`\|\|`) |
| `Match(operator=AND)` | `plainto_tsquery(text)` |
| `Phrase` | `phraseto_tsquery` |
| `Autocomplete` | `to_tsquery` with the last word as a prefix (`'pol':*`) |
| `Fuzzy` (with `fuzzy`) | `pg_trgm` word similarity (`<%`), ranked by `word_similarity` |

**What sift chooses, and what you can change:**

- **Language analysis.** Each text field is analysed in its own `language`, with PostgreSQL's configuration for it (`"nl"` uses `dutch`); fields without one, or in a language PostgreSQL ships no configuration for, use `config`. The stored vector holds each field's words stemmed its own way, and searches are analysed the same way per field. Stemmers differ per engine: PostgreSQL's Dutch keeps "fietsen" and "fiets" apart, where Elasticsearch's doesn't.
- **Ranking.** The score is the sum, over the searched fields, of `boost × rank(field, query)`, with `rank` being `ts_rank` or `ts_rank_cd`. sift uses no length normalisation (PostgreSQL's default). That isn't configurable, nor are the `tsvector` weight classes (A–D).
- **Typo tolerance.** `Fuzzy` matches words with a trigram word similarity above `pg_trgm.word_similarity_threshold` (PostgreSQL's default is 0.6). Change it with `SET` or `ALTER DATABASE ... SET pg_trgm.word_similarity_threshold = 0.5`. `Fuzzy`'s `distance` has no trigram equivalent and is ignored.
- **Matching uses the `search` column**, which the GIN index serves. With `fields=`, sift builds `to_tsvector` per field at query time; that's still exact, but not index-backed, so it's slower on big tables.
- **Highlighting** uses `ts_headline` over the whole field; sift cuts snippets itself.
- **Seeing the analysis:** `backend.analyze(index, field, text)` returns the lexemes `config` makes of some text (through `ts_debug`), e.g. `["run", "cottag"]` for "The running cottages" in English. The admin's **Analyze text** form shows the same.

## Filters, facets and sorting

- **Equality** compiles to JSONB containment (`data @> ...`), served by the GIN index.
- **Ranges and sorting** cast the JSON value per field type, matching the expression indexes.
- **List fields** use `jsonb_array_elements_text`.
- **Facets** run one `GROUP BY` query each. Histograms use `date_trunc`, or `floor` for numbers.
- **Geo filters and distance sorting** compute the haversine distance in SQL. There's no spatial index, so they're scans within the other filters.
- **Totals are exact**: a `count(*)` per search.

## Native, emulated, unsupported

- **Native:** everything in the [support table](README.md#what-each-backend-supports) except the two below.
- **Emulated:** synonyms (query expansion) and stopwords (removed from queries, on top of `config`'s own), and [facet value search](../searching.md#searching-within-a-facets-values) (filtered from the 1,000 most common values).
- **Vectors.** `nearest()` picks the `k` closest among the filtered documents. With pgvector 0.8+, it uses iterative index scans, so filtered searches still return `k` hits.

## Escape hatches

`search.native(hook)` gets the `SqlRequest`: SQLAlchemy conditions over `request.table` that you can extend; they narrow hits, totals and facets. With Django, querysets go in through [`sift.in_queryset()`](../django/database-backends.md#using-querysets-in-a-search):

```python
import sqlalchemy as sa


def in_stock(request):
    stock = request.table.c.data["stock"].astext.cast(sa.Integer)
    request.where.append(stock > 0)


ArticleIndex.search("boots").native(in_stock)
```

## Operations

- **Django.** Search writes run on Django's connection and join its transactions: a rolled-back save leaves no index change.
- **Rebuilds** write the new documents under a staging name, then swap them in within one transaction.
