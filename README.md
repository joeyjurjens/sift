# django-sift

Backend-agnostic search for Python, with first-class Django integration. You describe what to index once, search it through one typed API, and choose the engine per index: Elasticsearch, OpenSearch, Meilisearch, Typesense, PostgreSQL, SQLite or an in-memory backend.

This repository is a uv workspace with two packages, released together with the same version:

| Package | Import | What |
|---|---|---|
| [`py-sift`](packages/py-sift) | `sift` | The framework-agnostic core: fields, indexes, the query API, rewrites, vectors, result caching, and every backend (memory, PostgreSQL, SQLite, Elasticsearch, OpenSearch, Meilisearch, Typesense). No Django needed. |
| [`django-sift`](packages/django-sift) | `django_sift` | Django integration: `ModelIndex`, change tracking, admin, forms, views, DRF, django-filter, and the PostgreSQL/SQLite backends on Django's connections. `import django_sift as sift` gives you everything from `sift` as well. |

Integrations for Wagtail, FastAPI and Flask are planned as further packages.

> **Status:** early development. The API is not stable yet.

The goals:
- **One clean API** for text search, filters, facets, sorting, highlighting and indexing, on any backend.
- **Never limit the engine.** Engine-specific features stay reachable through escape hatches, and anything a backend can't do fails loudly instead of being silently ignored.
- **Typed.** Field references and results are typed, so your type checker catches misspelled fields, wrong value types and operations a field doesn't support.

## Contents

1. [Installation](#installation)
2. [Configuring backends](#configuring-backends)
3. [Defining an index](#defining-an-index)
4. [Keeping indexes up to date](#keeping-indexes-up-to-date)
5. [Searching](#searching) (including [vector search](#vector-search))
6. [Results](#results)
7. [Forms, views and REST framework](#forms-views-and-rest-framework)
8. [Sync and async](#sync-and-async)
9. [Admin](#admin)
10. [Synonyms and curations](#synonyms-and-curations)
11. [Caching results](#caching-results)
12. [Security and limits](#security-and-limits)
13. [What backends support](#what-backends-support)
14. [Escape hatches](#escape-hatches)
15. [Writing a backend](#writing-a-backend)
16. [Package layout](#package-layout)
17. [Development](#development)

## Installation

```bash
pip install django-sift                    # Django
pip install django-sift[elasticsearch]     # plus an engine client: elasticsearch, opensearch, meilisearch, typesense
pip install py-sift[meilisearch]           # without Django
```

Without Django, configure backends on `sift.search_backends` directly:

```python
import sift

sift.search_backends.configure(
    {"default": {"BACKEND": "sift.backends.memory.MemoryBackend"}}
)
```

With Django, add the app:

```python
INSTALLED_APPS = [
    ...
    "django_sift",
]
```

## Configuring backends

Backends are configured like Django's `DATABASES` or `CACHES`: a dict of aliases. You can configure several and give each index its own.

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"database": "default", "config": "english"},
    },
}
```

| Backend | `BACKEND` | `OPTIONS` |
|---|---|---|
| PostgreSQL | `django_sift.backends.postgres.PostgresBackend` | `database`: Django database alias (default `"default"`); `table` (default `"sift_documents"`); `config`: text search configuration, e.g. `"english"`, `"dutch"`, `"simple"` (default `"english"`); `fuzzy`: `True` enables typo tolerance via `pg_trgm`; `vectors`: `True` enables vector search via `pgvector` (creating either extension needs privileges) |
| SQLite (FTS5) | `django_sift.backends.sqlite.SQLiteBackend` | `database`; `table`; `tokenize`: FTS5 tokenizer (default `"unicode61 remove_diacritics 2"`, use `"porter unicode61"` for English stemming) |
| Elasticsearch 9 | `sift.backends.elasticsearch.ElasticsearchBackend` | `hosts` (default `["http://localhost:9200"]`); `index_prefix`; `index_settings`, e.g. `{"number_of_replicas": 1}`; `client`: extra client arguments such as `api_key` or TLS settings. Install with `django-sift[elasticsearch]`. |
| OpenSearch 2/3 | `sift.backends.opensearch.OpenSearchBackend` | Same as Elasticsearch; pass AWS SigV4 auth through `client`. Install with `django-sift[opensearch]`. |
| Meilisearch 1.x | `sift.backends.meilisearch.MeilisearchBackend` | `url` (default `"http://localhost:7700"`); `api_key`; `index_prefix`; `max_total_hits`: how deep paging can go (default 1000); `max_values_per_facet` (default 100); `index_settings`: extra index settings, e.g. `{"typoTolerance": {...}}`; `task_timeout`: seconds `wait()` blocks per write (default 30). Install with `django-sift[meilisearch]`. |
| Typesense | `sift.backends.typesense.TypesenseBackend` | `nodes` (default `["http://localhost:8108"]`); `api_key`; `index_prefix`; `collection_settings`: extra collection schema options, e.g. `{"token_separators": ["-"]}`; `client`: extra client configuration, e.g. `{"connection_timeout_seconds": 5}`. Install with `django-sift[typesense]`. |
| In-memory | `sift.backends.memory.MemoryBackend` | none. For tests and as the reference implementation. |

The database backends store every index in one shared table that they create themselves, so your indexes never need migrations. They build their SQL with SQLAlchemy Core:

- **With Django,** `django_sift.backends.postgres` and `.sqlite` run that SQL on Django's own connection for `OPTIONS["database"]`. No SQLAlchemy engine or second connection is involved, and your `DATABASES` settings are all they use. Search writes join Django transactions, and the queries show up in `connection.queries` and the debug toolbar.
- **Without Django,** use `sift.backends.postgres.PostgresBackend` and `sift.backends.sqlite.SQLiteBackend` with `OPTIONS={"url": "postgresql+psycopg://..."}` or `{"engine": engine}`, with the same other options. Install with `pip install py-sift[sql]`. The search engines get one index per sift index, behind an alias. Run `manage.py sift setup` once, or let `rebuild`/`update` do it.

Engine mappings are generated from your fields; per-field engine settings go in `options`, e.g. `sift.TextField(options={"elasticsearch": {"analyzer": "dutch"}})`. Adding fields applies in place; changing a field's type needs `manage.py sift rebuild`, and `setup` says so.

`manage.py check` reports configuration problems, e.g. a Postgres backend pointed at a non-Postgres database.

## Defining an index

An index describes *what* gets indexed and *how*, independent of any engine. It's a separate class from your model: one model can feed several indexes.

Put indexes in a `search.py` module in your app; django-sift imports these automatically, like the admin does with `admin.py`.

```python
# blog/search.py
import django_sift as sift

from .models import Article, Author, Topic


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    topics = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    author_name = sift.KeywordField(null=True, source="author.name", filterable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)
    rating = sift.FloatField(null=True, filterable=True, sortable=True)
    views = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    location = sift.GeoPointField(null=True, filterable=True)

    class Meta:
        model = Article
        description = "Published blog articles"
        related = {Author: "author", Topic: "topics"}

    @classmethod
    def get_queryset(cls):
        return (
            Article.objects.filter(status="published")
            .select_related("author")
            .prefetch_related("topics")
        )

    def prepare_topics(self, obj: Article) -> list[str]:
        return [topic.name for topic in obj.topics.all()]
```

### Fields

| Field | Python type | Extra operations |
|---|---|---|
| `TextField(boost=1.0)` | `str` | Full text; searchable by default. Not filterable: use a `KeywordField` for exact values. |
| `KeywordField` | `str` | `==`, `!=`, `.any_of()`, `.startswith()`, `.terms()` facet |
| `IntegerField`, `FloatField`, `DecimalField` | `int`, `float`, `Decimal` | plus `<`, `<=`, `>`, `>=`, `.range()`, `.histogram(interval=10)` |
| `DateField`, `DateTimeField` | `date`, `datetime` | plus comparisons, `.range()`, `.histogram(interval=CalendarInterval.MONTH)` |
| `BooleanField` | `bool` | `==`, `!=`, `.terms()` |
| `GeoPointField` | `GeoPoint(lat, lon)` | `.within(point, km=5)` |
| `ListField(inner)` | `list[inner type]` | The inner field's filters, matching when *any* element matches. Never null: missing becomes `[]`. |

Every field has `.boosted(n)`; filterable and geo fields have `.exists()`; filterable fields have `.asc()` and `.desc()` for sorting.

**What a field is used for** is declared explicitly, and backends build their schema from it:

| Flag | Meaning |
|---|---|
| `searchable=True` | Matched by text queries (default for `TextField`) |
| `filterable=True` | Usable in `filter()`/`exclude()` |
| `facetable=True` | Usable in `facet()` |
| `sortable=True` | Usable in `order_by()` |

Using a field for something it isn't declared for fails immediately with a hint, e.g. `'category' is not sortable on blog.article; declare it with sortable=True.`

**Other field options:**
- `null=True` allows missing values and types the field as `V | None`. Fields are non-null by default, and indexing a `None` into a non-null field raises, so the types can be trusted.
- `source="author.name"` reads a dotted attribute path (callables are called). The default is the field's own name.
- `description` documents the field for the admin and future MCP tools.
- `options={"elasticsearch": {...}}` holds engine-specific settings; they never leak into the common API.

**`prepare_<field>(self, obj)`** methods compute a value instead of reading an attribute. They run on the document being built, so they can use fields prepared before them (`self.title`).

### Meta options

| Option | Meaning |
|---|---|
| `model` | The model (`ModelIndex` only) |
| `name` | The index name; defaults to the model label, e.g. `"blog.article"` |
| `description` | Human description, shown in `manage.py sift status` |
| `backends` | Backend aliases this index lives on, default `("default",)`. Writes go to all of them; searches use the first unless you say `.using(alias)`. |
| `related` | `{Model: "lookup__path"}`: other models whose data your documents include. Changing them re-indexes the affected documents. Override `get_related_objects()` for relations a lookup can't express. |

### Indexes without a model

Subclass `sift.Index` and provide the documents yourself, e.g. from an API or a file:

```python
class ProductFeedIndex(sift.Index):
    title = sift.TextField()
    sku = sift.KeywordField(filterable=True)

    class Meta:
        name = "feed.products"

    @classmethod
    def get_documents(cls):
        return fetch_feed()  # dicts or objects with these attributes

    @classmethod
    def get_document_id(cls, obj):
        return obj["sku"]
```

### Reusable apps and overriding indexes

A reusable app can ship an index; a project customizes it by subclassing and swapping it in. The subclass keeps the original name:

```python
from shop.search import ProductIndex


class MyProductIndex(ProductIndex):
    brand = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyProductIndex)
```

Plain `register()` refuses to silently overwrite an existing name. `class Base(sift.Index, abstract=True)` declares a base class that can't be registered itself.

## Keeping indexes up to date

### Automatically

Saves and deletes of indexed models, of models listed in `Meta.related`, and many-to-many changes update the index. How and when is set with `SEARCH_INDEXING`:

```python
SEARCH_INDEXING = {"mode": "on_commit"}
```

| Mode | Behaviour |
|---|---|
| `"on_commit"` (default) | After the transaction commits, with all of its changes batched into one write |
| `"task"` | Through an outbox table and a Django task (`django.tasks` on Django 6+, or the `django-tasks` backport), with retries; see below. Optional `"task_backend"` and `"queue_name"` keys. |
| `"inline"` | Immediately, during the save |
| `"off"` | Nothing; you index manually |

Changes are re-read through `get_queryset()` before writing. An object that's no longer in it (deleted, unpublished, filtered out) is removed from the index, and a rolled-back transaction can't leave stale documents behind. If the search backend is down, the error is logged and your save still succeeds.

**Bursts are coalesced automatically.** Saving objects one by one (an import, a loop, an N+1 save) would otherwise send one write per save. With `"batch_window"` (seconds, default 0.5) the first change is written immediately and opens a window; changes during the window are written together when it ends, which opens the next one. A single save is still indexed right away, a loop of 1,000 saves becomes one write plus one batch per half second, and saving the same object repeatedly within a window is one upsert, since flushes re-read the database. `0` writes every change as it comes. It applies to the `on_commit` and `inline` modes; the batch is written by a timer thread, which a short-lived process waits for before exiting.

```python
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}
```

**Task mode is lossless and retries.** Run `manage.py migrate` for its table. Changed objects go to an outbox (`PendingChange`) in the *same transaction* as your save, so a rolled-back save leaves nothing and a committed one survives restarts and search outages. A task then syncs the outbox in batches:
- A failed sync keeps its rows, records the attempt and error, and retries with exponential backoff (5 s, 10 s, 20 s … up to an hour). The task re-schedules itself where the task backend can defer (`run_after`).
- A row is only removed if it didn't change while it was being synced, so updates that arrive mid-flush aren't lost.
- With a task backend that can defer (a real worker), commits within `batch_window` share one flush.
- `manage.py sift flush` (`--include-waiting` to skip the backoff) drains it too; run it from cron as a safety net, especially with task backends that can't defer.
- The admin shows each index's backlog and failures on the overview, and lists pending changes with their errors and a "Retry now" action.

`QuerySet.update()`, `bulk_create()` and raw SQL send no Django signals, so re-index those objects yourself:

```python
from sift import indexing

indexing.update(ArticleIndex, Article.objects.filter(pk__in=changed_ids))
```

### Manually

```
manage.py sift status    # each index, its backends and document counts
manage.py sift setup     # create tables/mappings (idempotent)
manage.py sift update    # index everything, overwriting existing documents
manage.py sift rebuild   # replace everything
manage.py sift clear     # remove all documents
manage.py sift flush     # sync task mode's pending changes now
```

Each action takes `--index NAME` and `--backend ALIAS` (both repeatable); `update` and `rebuild` take `--batch-size`.

`rebuild` builds the new documents alongside the old ones and swaps them in at once on backends that support it (all current ones), so search never shows a half-built index. The same is available in code:

```python
indexing.update(ArticleIndex)  # all documents, or pass an iterable
indexing.rebuild(ArticleIndex)  # atomic replace where supported
indexing.delete(ArticleIndex, ["12", "13"])  # by document id
indexing.clear(ArticleIndex)
```

## Searching

```python
from django_sift import CalendarInterval, score

results = (
    ArticleIndex.search("climate policy")
    .filter(ArticleIndex.category == "news", ArticleIndex.published_at >= last_month)
    .exclude(ArticleIndex.topics.any_of(["opinion", "sponsored"]))
    .facet(
        ArticleIndex.category.terms(size=20, multi=True).select("news"),
        ArticleIndex.published_at.histogram(interval=CalendarInterval.MONTH),
    )
    .order_by(score.desc(), ArticleIndex.published_at.desc())
    .highlight(ArticleIndex.title)
    .page(2, size=20)
    .execute()
)
```

A search is immutable: every method returns a new one, and nothing runs until `.execute()` (or `await .aexecute()`). That makes it easy to build a base search and vary it.

### Text

```python
ArticleIndex.search("climate")  # all searchable fields
ArticleIndex.search(
    "climate", fields=[ArticleIndex.title.boosted(3), ArticleIndex.body]
)
ArticleIndex.search(sift.Phrase("climate policy"))  # exact phrase
ArticleIndex.search(sift.Fuzzy("climte"))  # typo tolerant
ArticleIndex.search(sift.Autocomplete("climate pol"))  # search as you type
ArticleIndex.search(sift.Match("climate policy", operator=sift.Operator.AND))
ArticleIndex.search(sift.Phrase("climate policy") | sift.Fuzzy("klimate"))
```

`Autocomplete` requires every word, treating the last as a prefix, so `"climate pol"` matches "Climate policy". It uses the fields declared `TextField(autocomplete=True)`, or all searchable fields if none are. On Elasticsearch and OpenSearch those fields are mapped as `search_as_you_type`, which is fastest for prefixes.

Plain text matches any of its words by default (`Operator.OR`), ranked by relevance; `Operator.AND` requires all of them. Without `fields=`, every searchable field is used with its declared boost. Text expressions combine with `&`, `|` and `~`.

### Filters

Filters are expressions on the index's fields:

```python
.filter(ArticleIndex.category == "news")
.filter(ArticleIndex.rating >= 4.5, ArticleIndex.views < 1000)       # several = AND
.filter((ArticleIndex.category == "news") | (ArticleIndex.rating > 4))
.filter(~ArticleIndex.author_name.exists())                          # missing values
.filter(ArticleIndex.published_at.range(start, end))                 # inclusive; None = open
.filter(ArticleIndex.category.any_of(["news", "blog"]))
.filter(ArticleIndex.category.startswith("tech-"))
.filter(ArticleIndex.location.within(GeoPoint(52.37, 4.90), km=5))
.filter(ArticleIndex.location.within_box(GeoPoint(52.5, 4.7), GeoPoint(52.2, 5.1)))  # a map's view
.exclude(ArticleIndex.category == "draft")
```

For field names that only arrive at runtime (forms, URL parameters, admin configuration), the same filters can be written as keyword lookups. They use Django's lookup names and are validated against the index:

```python
.filter(category="news", rating__gte=4.5)
.filter(sift.Q(category="news") | sift.Q(rating__gt=4))
```

Lookups: `exact` (the default), `in`, `gt`, `gte`, `lt`, `lte`, `range`, `isnull`, `startswith`. `sift.register_lookup(name)` adds your own.

`!=` matches documents where the field is missing, like the search engines do.

### Facets

```python
.facet(ArticleIndex.category.terms(size=20))                         # value counts
.facet(ArticleIndex.category.terms(multi=True).select("news", "blog"))
.facet(ArticleIndex.views.histogram(interval=1000))
.facet(ArticleIndex.published_at.histogram(interval=CalendarInterval.WEEK))
.facet(ArticleIndex.price.ranges([(None, 50), (50, 100), (100, None)]))  # custom buckets
.facet(ArticleIndex.price.ranges([(None, 50), (50, None)], stats=True))  # ...plus min and max
.facet(ArticleIndex.price.stats())                                  # min and max, for a slider
```

`.select(...)` narrows the hits to the selected values. With `multi=True` the facet is *disjunctive*: its own counts ignore its own selection, so users can tick several values, as in a typical shop sidebar. Selections still narrow the counts of the other facets.

Range bounds are `(lower, upper)` pairs: lower is inclusive, upper exclusive, and `None` means open-ended. A range bucket's `value` is its pair. Stats come back as `results.facets[ArticleIndex.price].stats`, a `Stats(min, max)` over the matching documents. Both work on numbers and dates.

### Sorting, highlighting, paging

```python
.order_by(ArticleIndex.published_at.desc(), score.desc())   # score = relevance
.order_by(ArticleIndex.location.by_distance(GeoPoint(52.37, 4.90)))  # nearest first
.highlight(ArticleIndex.title, ArticleIndex.body)            # wraps matches in <mark>
.page(3, size=50)                                            # pages start at 1
.using("other_backend")                                      # search another alias
```

With text and no `order_by()`, results are sorted by relevance.

**Boosts** let a number (popularity, sales, rating) or a date (recency) lift the relevance score:

```python
.query("tent").boost(ProductIndex.sales)  # score x (1 + ln(1 + sales))
.query("news").boost(ArticleIndex.published_at, half_life=timedelta(days=30))
.boost(ProductIndex.sales, weight=0.5)  # no text: boosts alone order the results
```

- **Numbers:** the score is multiplied by `1 + weight × ln(1 + value)`.
- **Dates:** by `1 + weight × 0.5^(age / half_life)`, so the lift halves every `half_life`.
- Several boosts add up. Documents without a value aren't lifted.

Boost fields must be declared `filterable` or `sortable`. Elasticsearch and OpenSearch use `function_score`; the SQL and memory backends compute the same formula.

Meilisearch and Typesense have no per-query numeric scoring, so boosts raise `UnsupportedFeature` there. Use their own ranking settings instead: Meilisearch custom ranking rules (`index_settings={"rankingRules": [...]}`), or Typesense `sort_by` with `_text_match(buckets: ...)` through `native()`.

Highlighted fields come back whole by default. For result pages showing long text, ask for snippets: fragments of about `size` characters around the matches, at most `count` per field. They're cut at word boundaries, with `…` where text was left out:

```python
.highlight(ArticleIndex.body, snippets=True)  # Snippets(size=150, count=3)
.highlight(ArticleIndex.body, snippets=sift.Snippets(size=80, count=1))
```

`hit.highlights["body"]` is then a tuple of safe HTML fragments. sift cuts the snippets itself, so they look the same on every backend.

### One hit per group

```python
ProductIndex.search("shirt").collapse(ProductIndex.family)
```

`collapse()` keeps the best hit per value of a field, in the search's own order. Use it, for example, for one product per family or one article per story.

- `total` counts groups; facets still count documents.
- Documents without a value are groups of their own.
- The field must be facetable and single-valued.
- Collapsed results page by number, not with cursors.

On Elasticsearch and OpenSearch, `total` comes from a cardinality aggregation: it's approximate on large sets (`total_is_exact` is `False`), and documents without a value form one group.

### "Did you mean"

```python
results = ArticleIndex.search("cotage by the sea").execute()
if not results.total:
    suggestion = (
        results.suggest()
    )  # Suggestion("cottage by the sea", {"cotage": "cottage"})

ArticleIndex.search().suggest("cotage")  # or directly, without searching first
```

Each word that isn't in the index becomes the closest indexed word:
- at most 1 edit for words up to 4 letters, 2 for longer ones;
- ties go to the word in the most documents;
- words that are indexed stay as typed.

`None` means there's nothing to correct, or nothing close enough.

`SearchParams.to_json()` and the Django search and JSON views add the suggestion by themselves when a search finds nothing: `suggestion` in the template context and in the JSON. A suggestion costs an extra request, so it isn't computed otherwise.

| Backend | Candidates come from |
|---|---|
| Elasticsearch / OpenSearch | the term suggester |
| Meilisearch / Typesense | a typo-tolerant search for each word, reading which words matched |
| SQLite | FTS5's vocabulary table (words starting with the same letter) |
| PostgreSQL | trigram similarity (needs `fuzzy: True`); reads the index's documents, so use it for searches that found little |
| Memory | the documents |

### Deep pagination with cursors

Page numbers get slower the deeper you go: the engine has to find and skip every earlier hit, which is why `max_results` caps them. For "load more", infinite scroll or exports, use cursors (keyset pagination) instead. They cost the same at any depth:

```python
results = (
    ArticleIndex.search("climate")
    .order_by(ArticleIndex.published_at.desc())
    .page(1, size=20)
    .execute()
)
more = (
    ArticleIndex.search("climate")
    .order_by(ArticleIndex.published_at.desc())
    .page(1, size=20)
    .after(results.next_cursor)
    .execute()
)
```

`results.next_cursor` is an opaque string (None after the last page). The order always ends with the document id, so it's total and nothing is skipped or repeated, even with ties. A cursor only works with the sort it came from; anything else raises `InvalidCursor` instead of silently returning the wrong results. Elasticsearch and OpenSearch use `search_after` (indexes created before cursors existed need a `sift rebuild` for the tiebreak field); the database backends use keyset `WHERE` clauses.

In the views: the JSON views accept `?cursor=` and return `next_cursor`, and DRF gets `SearchCursorPagination`, which works like DRF's own cursor pagination (forward `next` links).

### Vector search

A `VectorField` stores an embedding, and `nearest()` finds the documents closest to a query vector:

```python
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField()
    category = sift.KeywordField(filterable=True)
    embedding = sift.VectorField(dims=384)  # similarity=sift.Similarity.COSINE

    def prepare_embedding(self, article):
        return model.encode(article.title + "\n" + article.body)


query_vector = model.encode("quiet place by the sea")
ArticleIndex.search().query(ArticleIndex.embedding.nearest(query_vector, k=20))
ArticleIndex.search().query(ArticleIndex.embedding.nearest(query_vector, k=20)).filter(
    ArticleIndex.category == "travel"
)
```

You bring the embeddings, from any model or API, in a `prepare_<field>()` hook and at query time. sift doesn't pick a model for you.

- **Filters first.** Filters are applied before the `k` nearest are picked, so a filtered search still finds up to `k` hits instead of fewer.
- **Results.** You get at most `k` hits, closest first, and `total` is at most `k`. Pages go through those `k` hits.
- **Scores.** Higher is closer, with Elasticsearch's scale on every backend: cosine `(1 + cos) / 2`, dot product `(1 + dot) / 2`, L2 `1 / (1 + distance²)`.
- **Similarity.** It is part of the field, because engines build their vector indexes for one metric. Changing it needs a rebuild.

| Backend | How |
|---|---|
| Memory, SQLite | exact, by scanning (fine for small indexes) |
| PostgreSQL | `pgvector`, with an HNSW index per index and vector field; set `OPTIONS["vectors"] = True`. With pgvector 0.8+, filtered searches use iterative index scans, so they still find `k` hits. |
| Elasticsearch | `dense_vector` + `knn` query (vectors are kept in `_source`) |
| OpenSearch | `knn_vector` (Lucene HNSW) + `knn` query |
| Meilisearch | a `userProvided` embedder per vector field; cosine only |
| Typesense | `float[]` field with `num_dim`; cosine or inner product |

**Hybrid search** combines text relevance and vector nearness:

```python
ArticleIndex.search().hybrid(
    "quiet place by the sea",
    ArticleIndex.embedding.nearest(query_vector, k=50),
    semantic_ratio=0.5,  # 0 = text only, 1 = vector only
).filter(ArticleIndex.category == "travel")
```

It works on every backend with both text and vector search. sift runs the text search and the vector search with the same filters, then fuses the two rankings with reciprocal rank fusion. RRF only looks at positions, so the incomparable scores of the two sides don't matter.

- Hybrid searches always rank by relevance, so `order_by()` and cursors raise.
- Facets and highlights come from the text side.
- `total` counts the text matches plus the vector hits the text didn't find.
- Synonyms expand the text side, and curations can pin results on top.

## Results

```python
results.total  # number of matches
results.total_is_exact  # False where an engine only estimates
for hit in results:  # Hit[ArticleIndex]
    hit.id  # document id (the pk for model indexes)
    hit.doc.title  # typed: str
    hit.doc.rating  # typed: float | None
    hit.score  # relevance, or None without text
    hit.highlights  # {"title": ("Climate <mark>policy</mark>",)}, safe HTML

results.facets[ArticleIndex.category].buckets  # (Bucket(value, count, selected), ...)
results.objects()  # the model instances, in hit order
results.raw  # the backend's native response or request
```

## Search parameters, in any framework

`sift.SearchParams` declares what a search page or endpoint accepts. It turns untrusted query parameters into a `Search`, and works with any framework:

```python
import sift


class ArticleSearch(sift.SearchParams):
    q = sift.params.Text()  # ?q=
    category = sift.params.Facet(ArticleIndex.category, labels={"dev": "Development"})
    views = sift.params.Range(ArticleIndex.views)  # ?views_min=&views_max=
    sort = sift.params.Sort(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "newest": ("Newest", ArticleIndex.published_at.desc()),
        }
    )
    page = sift.params.Page(size=20, size_param="size", max_size=100)

    class Meta:
        index = ArticleIndex


parsed = ArticleSearch.parse(
    request.args
)  # Flask, Starlette/FastAPI, Django's QueryDict, a dict
results = parsed.search().execute()
return parsed.to_json(
    results, fields=["title", "category"]
)  # hits, total, labelled facets, errors
```

**What it accepts.** `parse()` reads only the declared parameters. Values are converted to their field's type: integer facets get integers, and ranges get dates or `Decimal`s.

**Limits.** It enforces the limits that keep requests cheap:
- text length: 200 characters
- facet values selected at once: 20
- page size: `max_size`
- paging depth: `max_results` (default 10,000)

**Invalid values.** Invalid parameters land in `parsed.errors` (as `ParamError`s with a `code`) and are left out of the search, so one bad filter never breaks the page. Use `parse(data, strict=True)` to raise `InvalidParams` instead, e.g. for a 400 response.

| Parameter | Query keys | Applies |
|---|---|---|
| `Text(fields=..., max_length=200)` | `name` | `search.query(...)` |
| `Facet(field, multi=True, size=10, max_selected=20, labels=...)` | `name`, repeated | a terms facet with those values selected |
| `Range(field)` | `name_min`, `name_max` | `field.range(min, max)` |
| `Sort({key: (label, sort)})` | `name` | `order_by(...)`; the first option is the default |
| `Page(size=20, size_param=None, max_size=100, max_results=10_000)` | `name`, plus `size_param` | `page(number, size=...)` |
| `Cursor(size=20)` | `name` | keyset pagination with `next_cursor` |

Other useful methods:
- `ArticleSearch.openapi()` returns OpenAPI parameter objects for every parameter.
- `sift.SearchParams.for_index(ArticleIndex)` generates parameters from an index's fields.

Django forms are built on these parameters, so a Django page and, say, a FastAPI endpoint can share one definition.

## Forms, views and REST framework

### Search forms

A `SearchForm` turns request parameters into a search. Each search field applies its own value, and facet fields fill their choices (with counts) from the results:

```python
from django_sift.forms import FacetField, QueryField, RangeField, SearchForm, SortField


class ArticleSearchForm(SearchForm):
    q = QueryField()
    category = FacetField(ArticleIndex.category, labels={"dev": "Development"})
    topics = FacetField(ArticleIndex.topics, size=20)
    views = RangeField(ArticleIndex.views)  # inputs views_min / views_max
    sort = SortField(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "newest": ("Newest", ArticleIndex.published_at.desc()),
        }
    )

    class Meta:
        index = ArticleIndex
```

| Field | Renders | Applies |
|---|---|---|
| `QueryField(fields=...)` | a search input | text search, optionally on given fields |
| `FacetField(index_field, multi=True, size=10, labels=..., show_counts=True)` | checkboxes, choices from the results | a terms facet with the ticked values selected |
| `RangeField(index_field)` | `<name>_min` / `<name>_max` inputs, typed from the field | `index_field.range(min, max)` |
| `SortField({key: (label, sort)})` | a select; the first option is the default | `order_by(...)` |

`FacetField` only accepts fields that can be faceted, and `RangeField` only numbers and dates, so the type checker catches e.g. a facet on a `TextField`. Choice values are converted to the index field's type, so an integer facet gets integers.

Invalid fields are left out of the search and show their errors, instead of failing the whole page. After a search, a facet field's `buckets` holds the raw counts for custom rendering.

**Custom fields** mix in `SearchInput` and implement `apply()` (and optionally `update_from()`):

```python
from django import forms
from django_sift.forms import SearchInput


class InStockField(SearchInput, forms.BooleanField):
    def apply(self, search, value):
        return search.filter(ProductIndex.stock > 0) if value else search
```

The form fields wrap `sift.params`: `QueryField` wraps `Text`, `FacetField` wraps `Facet`, `RangeField` wraps `Range`, and `SortField` wraps `Sort`. Conversion, validation and limits come from there, and Django adds widgets, labels and error messages. To reuse a `SearchParams` definition, generate the form from it:

```python
from django_sift.forms import form_for

ArticleSearchForm = form_for(ArticleSearch)
ArticleSearchForm.params()  # and back: the form's fields as SearchParams
```

Outside views, use a form directly:

```python
form = ArticleSearchForm(data=request.GET)
results = form.get_search().execute()
form.update_from(results)
```

### Views

```python
from django_sift.views import SearchView


class ArticleSearchView(SearchView):
    form_class = ArticleSearchForm
    template_name = "blog/search.html"
    paginate_by = 20
    load_objects = True  # also put the model instances in the context

    def get_base_search(self, form):
        return (
            super()
            .get_base_search(form)
            .filter(ArticleIndex.site == self.request.site.pk)
        )
```

The template gets `form`, `results`, `hits`, `page_obj`, `paginator`, `is_paginated`, and `object_list` with `load_objects = True`. `page_obj` and `paginator` are real Django `Page` and `Paginator` objects, so existing pagination templates work. Invalid or out-of-range page numbers are a 404.

The views build on Django's own mixins, so the usual hooks apply: `FormMixin`'s `get_form_class()`, `get_form_kwargs()`, `get_initial()` and `prefix`, and `ListView`-style `paginate_by`, `get_paginate_by()`, `paginator_class` and `page_kwarg`. `max_results` (default 10,000) caps how deep paging can go.

| View | Responds with |
|---|---|
| `SearchView` / `AsyncSearchView` | a rendered template |
| `AutocompleteView` / `AsyncAutocompleteView` | JSON suggestions: `{"results": [{"id", "label"}]}` |
| `SearchJsonView` / `AsyncSearchJsonView` | JSON: hits, totals, paging, facets with labels, form errors. Set `document_fields` to a list of fields, or `"__all__"`. |

### Autocomplete

```python
from django_sift.views import AutocompleteView


class ArticleAutocomplete(AutocompleteView):
    index = ArticleIndex
    label_field = ArticleIndex.title
    document_fields = ["category"]  # optional extra fields per suggestion
```

`GET ?q=climate pol` returns `{"results": [{"id": "7", "label": "Climate policy", "document": {"category": "news"}}]}`. Queries shorter than `min_length` (2) return no suggestions, longer than `max_length` (100) are a 400, and `limit` (10) caps the suggestions. They're limited by `Index.restrict()` like every other search; override `get_base_search()` for more scoping. `QueryField(autocomplete_url=reverse_lazy("article-autocomplete"))` renders the URL as `data-autocomplete-url` on the input for your front-end code.

### JavaScript

`django_sift/static/django_sift/sift.js` is a small ES module with no dependencies and no build step:

```html
{% load static %}
<script type="module">
  import { searchForm, autocomplete } from "{% static 'django_sift/sift.js' %}";

  const form = document.querySelector("#search");
  searchForm(form, { mode: "html", targets: ["[data-sift-results]", "[data-sift-facets]"] });
  autocomplete(form.querySelector("[data-autocomplete-url]"));
</script>
```

**`searchForm(form, options)`** runs searches without page reloads. `mode` is required:
- `"html"` fetches your normal `SearchView` page and swaps the elements matching `targets`. Your templates stay the single source of markup, and the page also works without JavaScript.
- `"json"` fetches `url` (a `SearchJsonView` or the DRF `SearchAPIView`) and calls `render(data, {form, url})`, so you render however you like.

Typing is debounced (`debounce`, 300 ms), outdated requests are cancelled, pagination links inside the targets load in place, and the URL stays shareable (`history`, with back/forward working). The form gets a `sift-loading` class while loading and dispatches `sift:loading`, `sift:loaded` and `sift:error` events. It returns `{refresh(), load(params), destroy()}`.

**`autocomplete(input, options)`** turns an input into an accessible combobox (ARIA roles, arrow keys, Enter, Escape) fed by an `AutocompleteView`. It reads `data-autocomplete-url` (set by `QueryField(autocomplete_url=...)`) unless you pass `url`. By default each suggestion shows the server's `highlighted` label. Pass `render(item, query)` to build your own: return a DOM node, or an HTML string (escape what you add yourself). For example, an image from a field listed in `document_fields`:

```js
autocomplete(input, {
  render(item) {
    const row = document.createElement("span");
    row.innerHTML = item.highlighted;  // already escaped by the server
    const image = Object.assign(document.createElement("img"), { src: item.document.image_url, alt: "" });
    row.prepend(image);
    return row;
  },
  onSelect(item) { location.href = `/products/${item.id}/`; },  // default: fill in and submit
});
```

Options: `minLength` (2), `debounce` (150 ms), `param` (`"q"`). The list is a `ul.sift-autocomplete` placed after the input with `li.sift-autocomplete__option` items (`aria-selected` marks the active one); style it as you like.

### django-filter

`pip install django-sift[filters]` and add `"django_filters"` to `INSTALLED_APPS` (django-filter needs it for its widget templates). A `SearchFilterSet` is a django-filter `FilterSet` that filters a search instead of a queryset, so the familiar filters work on every backend:

```python
from django_filters import filters
from django_sift.contrib.filters import SearchFilterSet


class ProductFilterSet(SearchFilterSet):
    min_rating = filters.NumberFilter(field_name="rating", lookup_expr="gte")
    price = filters.RangeFilter()
    ordering = filters.OrderingFilter(fields=["price", "rating"])

    class Meta:
        index = ProductIndex
        fields = {
            "brand": ["exact", "in"],
            "in_stock": ["exact"],
        }  # generated from index fields


search = ProductFilterSet(
    request.GET
).search  # or ProductFilterSet(request.GET, search=some_search)
```

`field_name` refers to index fields, and lookups are the search's own (`exact`, `in`, `gt`/`gte`/`lt`/`lte`, `range`, `isnull`, `startswith`); unsupported ones such as `icontains` raise `FieldError`. Filters that build Django `Q` objects, such as `MultipleChoiceFilter`, are converted. Invalid values are form errors and are left out, as with any `FilterSet`. Views and `SearchAPIView` take a `filterset_class`, applied after the search form; for DRF, invalid filters are a 400.

### Django REST Framework

`pip install django-sift[drf]`.

```python
from django_sift.contrib.drf import SearchAPIView, SearchFilter, SearchPagination


class ArticleSearchPagination(SearchPagination):  # DRF's PageNumberPagination
    page_size = 20
    page_size_query_param = "size"
    max_page_size = 100


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm  # the same form as the HTML view
    pagination_class = ArticleSearchPagination
    document_fields = ["title", "category"]  # or serializer_class = ArticleSerializer


class ArticleViewSet(viewsets.ReadOnlyModelViewSet):  # an existing viewset
    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    filter_backends = [SearchFilter]
    search_index = ArticleIndex  # ?q=... narrows to hits, in relevance order
```

`SearchAPIView` responds like DRF's page-number pagination, with facets added:

```json
{"count": 42, "next": "...?page=3", "previous": "...?page=1",
 "results": [{"id": "7", "score": 3.2, "highlights": {}, "document": {...}}],
 "facets": {"category": [{"value": "dev", "label": "Development (12)", "count": 12, "selected": true}]}}
```

It's built on DRF's extension points: a `GenericAPIView` (`get_serializer()`, `pagination_class`), with `SearchPagination` extending `PageNumberPagination` (page size parameters, links and the paginated OpenAPI schema come from DRF), and a schema class that documents the form's fields as OpenAPI query parameters.

Results need either `serializer_class` (model objects through your serializer) or `document_fields` (a list, or `"__all__"`), so indexed internal fields aren't published by accident. Invalid parameters are a 400 with the form's errors; invalid or too-deep pages are a 404, as in DRF. In the browsable API, the search form (and filterset form) appears in DRF's filter panel. `SearchFilter` considers at most `search_max_results` (default 1000) hits, and rejects queries over 200 characters.

## Sync and async

Everything that touches a backend has an async counterpart:

| Sync | Async |
|---|---|
| `search.execute()` | `await search.aexecute()` |
| `results.objects()` | `await results.aobjects()` (Django's async ORM for model indexes) |
| `SearchView`, `SearchJsonView` | `AsyncSearchView`, `AsyncSearchJsonView` |

Elasticsearch and OpenSearch use their native async clients; the database backends run their queries through Django's `sync_to_async`. Indexing is synchronous and runs after commit, in a task, or from the management command, so it doesn't block requests. DRF's views are synchronous, so `SearchAPIView` is too.

## Admin

Run `manage.py migrate` once for the job history table. The Django admin then gets a **Sift** section:

- **Search indexes** lists every registered index with its backends, document counts, backend errors and last job.
- **An index's page** shows:
  - its fields, with types, boosts and what each is used for
  - per backend: what it supports, and **Set up / Update / Rebuild / Clear** buttons
  - the recent jobs
  - **Try a search**: run text, filters (`field__lookup=value` lines, typed per field), facets and sorting, and see hits, scores, facet counts, timing, the engine request and the raw response
- **Index jobs** is the history of every run: status, documents written (updated during the run), duration, errors and who started it.

Jobs run as Django tasks when the tasks framework is available (Django 6+, or the `django-tasks` backport), so a configured worker runs long rebuilds in the background. Otherwise they run during the request. From code, `django_sift.jobs.start_job(index, alias, "rebuild")` records and runs a job the same way.

Permissions: viewing needs `django_sift.view_indexjob`, running jobs needs `django_sift.add_indexjob`, and the search sandbox needs `django_sift.use_sandbox`, because it shows every stored field. Superusers have all three.

## Synonyms and curations

Synonyms, curations and stopwords are managed in the admin under **Sift** and apply to every search on every backend, with no reindexing. They work by rewriting the query before it reaches the backend.

**Synonym rules** use the common Solr/Elasticsearch format, one rule per row:

- `tv, television, telly`: equivalents. Searching any of them finds all of them.
- `i-pod, ipod touch => ipod`: one way. The terms on the left are searched as the terms on the right.

A term can have up to four words (`new york, nyc`), and longer terms are matched first. Case and punctuation are ignored. A rule applies to one index, or to all of them when the index is left empty. The admin rejects invalid rules and shows what each rule does ("“telly” → “tv”, “television”, “telly”"). Only `Match` text is expanded. Phrases, fuzzy and autocomplete queries are searched as typed. When a `Match` uses `operator=AND`, every term is still required, through any of its synonyms.

**Curations** change the results for one query:

- **pinned documents** come first, in the order given, as long as they match the search's filters
- **hidden documents** are left out

A curation matches when the query is exactly its words ("Query is exactly"), or when the query contains them in order ("Query contains"). It can run for a limited time with "active from" and "active until". The change page lists each id together with the object it names, so typos show up early. It also has a **Try this search** link to the sandbox. The sandbox shows the rewritten query whenever synonyms or curations changed it. Curations match the words as typed, before synonyms expand them.

On Meilisearch and Typesense, synonyms are native: the rules are pushed into the engine's own synonym settings, and queries aren't expanded. A push happens whenever rules change and whenever an index is set up or rebuilt. On the other backends, sift expands queries. Without Django, hand rules to a native engine with `backend.set_synonyms(index, sift.query.synonyms.parse([...]))`, or register a source with `sift.query.synonyms.set_source(...)`.

**Stopword lists** name common words to leave out of searches ("the, a, of, and"), so they don't match nearly everything. A list applies to one index, or to all of them. Phrase searches keep every word, and a search made only of stopwords is kept as typed. On Meilisearch and Typesense the words are pushed into the engine's stopword settings; elsewhere sift removes them from queries. PostgreSQL's text search configuration (`config`) already drops its language's stopwords.

Rules are loaded once per process and kept in memory. Saving or deleting one bumps a version key in Django's default cache, so other processes reload within a second. The result cache needs no extra invalidation, because the rewritten query is part of the cache key.

To skip rewrites for one search, use `.without_rewrites()`. `.rewritten()` returns the spec the backend will receive. Rewriters are open to code as well. Each one receives the index, the spec and the backend that will run it:

```python
import dataclasses

import django_sift as sift


@sift.register_rewriter
def hide_embargoed(index, spec, backend):
    """Every article search leaves out embargoed articles, however it was built."""
    if index is ArticleIndex:
        embargo = ~(ArticleIndex.category == "embargoed")
        return dataclasses.replace(spec, filters=(*spec.filters, embargo))
    return spec
```

The building blocks are framework-agnostic and live in `sift.query`:

- `synonyms.parse()` and `synonyms.expand()`
- `curation.Curation` and `curation.apply()`

## Search analytics

```python
SEARCH_ANALYTICS = {"enabled": True, "retention_days": 90}
```

With analytics on, the admin's **Search queries** page lists what visitors search for, most searched first, with how often each query found nothing. Filter it to queries that found nothing: those are where a synonym rule or a curation helps most, and each row links to a prefilled one.

- **What's counted:** first pages of text searches from the search, JSON and DRF views. Paging through results counts as one search, and autocomplete keystrokes aren't counted.
- **What's stored:** queries are lowercased, punctuation is removed, and nothing about the visitor is kept.
- **Retention:** `manage.py sift prune` (or the `prune_search_queries` task, e.g. daily) removes queries not searched for `retention_days`.

It's off until enabled, because it writes to the database on each search and search text can be personal.

## Caching results

Identical searches can be served from Django's cache, so bots hammering facet combinations hit the cache instead of the engine:

```python
SEARCH_BACKENDS = {
    "default": {
        "BACKEND": "django_sift.backends.postgres.PostgresBackend",
        "CACHE": {"ALIAS": "default", "TIMEOUT": 60, "KEY_PREFIX": "sift"},
    },
}
```

- `ALIAS` is any entry in `CACHES` (Redis, Memcached, database, local memory).
- The key covers the backend, the index and the whole search: text, filters, facets and selections, sorting, page and page size. Results are cached whole (hits, totals, facets) and `results.from_cache` says where they came from.
- **Invalidation is automatic.** Every write to an index (tracked saves, `update`, `delete`, `clear`, a rebuild's swap) replaces that index's generation token, which makes all its cached results unreachable at once, across every process sharing the cache. Engines that show writes after a refresh are invalidated again once the write is visible.
- Per search: `.cache(False)` skips the cache, `.cache(timeout=300)` changes how long this one is kept. Searches with `.native()` hooks are never cached, as code can't be part of a key.
- The core only needs a store with `get`/`set` (and `aget`/`aset`), so other frameworks can plug in their own cache.

**Why invalidation is per index, not per entry.** A write can change which searches a document matches (rename a product and it starts matching "lamp"), so knowing which cached entries a change affects would mean re-running every cached search against it. Instead each index has a generation token in its keys; a write swaps the token, so all of that index's entries miss at once, in O(1), across processes. Old entries are never read again and expire through `TIMEOUT`; with an LRU-evicting cache (e.g. Redis with `maxmemory-policy allkeys-lru`) they're also the first to go.

**Frequent writes.** If the index changes all day (stock levels, prices), immediate invalidation keeps emptying the cache. `"MAX_STALENESS": 30` coalesces invalidations: the first write starts a 30-second window and the generation turns over once at its end, so results lag writes by at most that long and a burst of writes costs one invalidation.

**Size.** An entry is one page of results: the hits' documents, totals and facet buckets. It doesn't depend on how many documents the index holds, only on page size, document size and facets. Measured in the demo (12 hits, 5 facets, small product documents):

| | Entry | Compressed (zlib) |
|---|---|---|
| SQLite or Elasticsearch, raw response left out (default) | 5.2 KB | 1.7 KB |
| Elasticsearch with `"STORE_RAW": True` | 9.1 KB | |

So the budget is *distinct searches × entry size*: a 50k-product shop whose visitors (and bots) produce 20,000 distinct searches an hour needs roughly 100 MB with a one-hour `TIMEOUT`, or about 35 MB with a compressing cache backend such as django-redis with zlib. Shorter timeouts and an LRU cache cap it regardless of traffic.

## Security and limits

sift is designed so request input can only do what your index and your search parameters allow.

**What untrusted input can reach**
- **`SearchParams`, forms, views and the DRF view** only read the parameters you declare; there's no generic `?field__lookup=` passthrough. Values are converted to each index field's type, and invalid values are errors. Numbers must also be storable everywhere: 64-bit integers, finite floats, and decimals within 10^±38. Values longer than 64 characters (ranges) or 1,024 (facets) are refused. So input can't make a backend fail with an overflow.
- **Keyword lookups** (`.filter(**kwargs)`, `Q`) only accept fields declared on the index, and only for what they're declared for (`filterable=True` etc.). Don't feed them arbitrary request keys anyway: pick the parameters you support, as the forms do.
- **Values never become query syntax.** The database backends pass every value as a SQL parameter; field names are identifiers checked against the index. The search engines get structured JSON, never query strings. Text is split into words before FTS5 or `tsquery` see it, so search syntax in user input is just text.

**Cursors** are opaque to clients. Their sort values are type-checked against the sort they continue before any backend sees them. django-sift also signs them with a key derived from `SECRET_KEY`, so only cursors your site issued are accepted. Without Django, call `sift.query.cursor.set_secret(...)` at startup.

**Code only, never request input:** `RawQuery`, `.native()` hooks, `Search.using()` with a user-chosen alias, and index or field names from the request. The admin sandbox is the one place that takes filter lines, and it requires the `view_indexjob` permission and types every value.

**Output**
- **Highlights are safe HTML.** Backends mark matches with private markers, which text fields strip from indexed text. The core HTML-escapes the fragment and only then adds `<mark>` tags. Render them with `|safe`: markup in indexed text comes out escaped, whatever the engine does.
- **JSON and DRF views publish only the fields you list** in `document_fields` (or `serializer_class`); there's no default that exposes everything.
- **Scope searches per user in one place:** override `Index.restrict()`. Every request-driven search goes through it: the search and JSON views, autocomplete, `SearchAPIView`, `SearchFilter`, `SearchFilterSet`, and `SearchParams.parse(...).search(request=request)`. So a new endpoint, or an autocomplete you forgot about, can't leak documents. Facet counts are computed within the restriction too, and cached results are kept apart, because the restriction is part of the cache key:

  ```python
  class ArticleIndex(sift.ModelIndex):
      @classmethod
      def restrict(cls, search, request):
          if request.user.is_staff:
              return search
          return search.filter(ArticleIndex.published == True)
  ```

  Per-view scoping (a site, a section) still goes in `get_base_search()`, which calls `restrict()` first.

**Limits**

| Limit | Default | Where |
|---|---|---|
| Query length | 200 characters | `params.Text(max_length=...)` / `QueryField`, `SearchFilter` |
| Selected values per facet | 20 | `params.Facet(max_selected=...)` / `FacetField` |
| Paging depth (page × page size) | 10,000 | `params.Page(max_results=...)`, `max_results` on views and `SearchPagination` |
| Page size | the view's | `params.Page(max_size=...)`; DRF: `max_page_size` |
| Engine result window | 10,000 | Elasticsearch/OpenSearch `index_settings["max_result_window"]`; deeper pages raise `UnsupportedFeature` before the request is sent |
| Hits considered by `SearchFilter` | 1,000 | `search_max_results` |

**Rate limiting.** Search endpoints cost more than most pages, and autocomplete fires on every keystroke. One setting limits them per client:

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

- **What it covers:** `SearchView`, `SearchJsonView`, the autocomplete views and `SearchAPIView`, through `SearchRateThrottle`, which is added to DRF's own throttles. Over the limit, they answer 429 with `Retry-After`.
- **How clients are told apart:** by user when logged in, otherwise by `REMOTE_ADDR`. Counts are kept in Django's cache, so use a shared cache (Redis, Memcached) when you run several processes.
- **Exempting a view:** set its `search_throttle_scope` to another key, or to `None`.

It's off until configured, because behind a proxy or load balancer `REMOTE_ADDR` is the proxy's address. On by default, it would throttle every visitor as one client. Behind a proxy, set `SEARCH_THROTTLE["client"]` to a function that reads the address your proxy sets.

**The admin sandbox** shows every stored field of every document, so it needs its own permission, `django_sift.use_sandbox` ("Can try searches in the admin"). Viewing index status (`view_indexjob`) doesn't grant it.

**Bulk writes** go in batches: 500 documents per batch when indexing (`batch_size=`), with Elasticsearch/OpenSearch bulk requests chunked by their client, and deletes chunked under SQLite's parameter limit. Tracked changes are flushed in batches of 500 as well.

## What backends support

Backends declare their capabilities, and anything a search needs that the backend lacks raises `UnsupportedFeature` before anything is sent:

```python
sift.search_backends["default"].features.has(sift.Feature.TEXT_FUZZY)
sift.search_backends["default"].features.as_dict()
# {"text": {"match": Support.NATIVE, "fuzzy": None, ...}, "facets": {...}, ...}
```

| Feature | Memory | PostgreSQL | SQLite | Elasticsearch / OpenSearch | Meilisearch | Typesense |
|---|---|---|---|---|---|---|
| Text match, phrase, field boosts | ✓ (word counts) | ✓ (`ts_rank`) | ✓ (BM25) | ✓ (BM25) | ✓ (boosts order the attributes) | ✓ (`query_by_weights`) |
| Combining text queries (`Match(...) \| Match(...)`) | ✓ | ✓ | ✓ | ✓ | one text query per search | one text query per search |
| Autocomplete | ✓ | ✓ (prefix `tsquery`) | ✓ (FTS5 prefix) | ✓ (`search_as_you_type`) | ✓ | ✓ |
| Typo tolerance (`Fuzzy`) | | with `fuzzy: True` | | ✓ | ✓ (always on) | ✓ |
| Pinned results | ✓ | ✓ | ✓ | ✓ | ✓ (extra queries) | ✓ (`pinned_hits`) |
| Synonyms | query expansion | query expansion | query expansion | query expansion | native | native (synonym sets) |
| Stopwords | removed from queries | removed from queries (plus `config`'s own) | removed from queries | removed from queries | native | native (stopword sets) |
| Filters, `startswith`, geo distance and bounding box | ✓ | ✓ | ✓ | ✓ | ✓ (one geo field) | ✓ (no excluding by `startswith`/geo) |
| Terms facets, multi-select | ✓ | ✓ | ✓ | ✓ | ✓ (multi-select by extra queries) | ✓ (multi-select by extra queries) |
| Range facets, stats (min/max) | ✓ | ✓ | ✓ | ✓ (`range`/`stats` aggregations) | ✓ (`facetStats` + count queries) | ✓ (range facets, stats) |
| One hit per group (`collapse()`) | ✓ | ✓ (window function) | ✓ (window function) | ✓ (`collapse`) | ✓ (`distinct`) | ✓ (`group_by`) |
| Spelling suggestions (`suggest()`) | ✓ | with `fuzzy: True` | ✓ | ✓ (term suggester) | ✓ (from typo-tolerant matches) | ✓ (from typo-tolerant matches) |
| Ranking boosts (`boost()`) | ✓ | ✓ | ✓ | ✓ (`function_score`) | | |
| Sort by distance | ✓ | ✓ | ✓ | ✓ (`_geo_distance`) | ✓ (`_geoPoint`; no cursors) | ✓ |
| Histogram facets | ✓ | ✓ | ✓ | ✓ | ✓ (stats + a count per bucket, up to 100 buckets) | ✓ (stats + range facets, up to 100 buckets) |
| Highlighting | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Cursor pagination | ✓ | ✓ (keyset) | ✓ (keyset) | ✓ (`search_after`) | ✓ (keyset filters; not by relevance) | |
| Vector search (`nearest()`) | ✓ (exact) | with `vectors: True` (pgvector) | ✓ (exact) | ✓ | ✓ (cosine) | ✓ (cosine, inner product) |
| Atomic rebuild | ✓ | ✓ | ✓ | ✓ (alias swap) | ✓ (index swap) | ✓ (alias swap) |
| Writes visible | immediately | immediately | immediately | after refresh (`WriteResult.wait()`) | after the task (`WriteResult.wait()`) | immediately |
| Page size | | | | | | at most 250 |

Meilisearch notes:

- Meilisearch ranks by the order of attributes, not by numeric weights, so boosts set the order of `searchableAttributes`.
- `order_by()` takes precedence over relevance, because sift moves the `sort` rule first. Relevance can only come last: `order_by(price.asc(), score.desc())` works, but `score` before a field raises.
- Dates, datetimes and decimals are also stored as numbers, in hidden `sift_n_<field>` attributes, so they filter and sort correctly.
- Document ids may only contain `a-z A-Z 0-9 - _`.
- Cursors work for field sorts and for browsing without text. Text searches ordered by relevance can't use cursors, because scores can't be filtered on; they page by number up to `max_total_hits`.
- `native()` hooks receive the main query's parameters as a dict.

Typesense notes:

- Only fields that are searched, filtered, faceted or sorted go into the collection schema. Every value is stored, and `setup` adds new fields in place.
- Typesense filters have no NOT, so sift pushes negations down to the leaves: `!=`, the opposite comparison, or "missing". Excluding by `startswith` or by geo distance raises `UnsupportedFeature`.
- `exists` uses a hidden `sift_present` field that lists the fields which have a value.
- Like Meilisearch, Typesense takes one query string per search.
- No cursors: Typesense filters can't compare text values, which keyset paging needs. It also has no result window, so page numbers reach every result.
- `native()` hooks receive the main query's parameters as a dict.

Errors you may see:
- **`FieldError`**: an unknown field, a field used for something it isn't declared for, or an unknown lookup.
- **`UnsupportedFeature`**: the backend can't do what the search asks.
- **`InvalidBackend`**: an alias isn't configured or its `BACKEND` can't be imported.
- **`RegistryError`**: two indexes claim the same name.

## Escape hatches

**`.native(hook)`** edits the backend's own request after everything common has been applied. The hook receives the backend's request object. The database backends pass a mutable `SqlRequest` with `where`, `order_by`, `score`, `limit` and `offset`, holding SQLAlchemy expressions over `request.table` (the documents table). You can add anything SQLAlchemy can express, and values stay bound parameters:

```python
import sqlalchemy as sa


def in_stock(request):
    stock = request.table.c.data["stock"].astext.cast(sa.Integer)  # PostgreSQL
    request.where.append(stock > 0)


ArticleIndex.search("boots").native(in_stock).execute()
```

Elasticsearch and OpenSearch hooks receive their DSL's `Search` (`elasticsearch.dsl.Search` or `opensearchpy.helpers.search.Search`) and return a modified copy:

```python
from elasticsearch.dsl import Q


def recent_and_relevant(search):
    return search.filter(Q("range", published_at={"gte": "now-30d"})).extra(
        min_score=0.5
    )


ArticleIndex.search("climate").native(recent_and_relevant).execute()
```

**`backend.client`** on the engine backends is the native client, for anything else: `sift.search_backends["default"].client.indices.stats()`.

**`results.raw`** keeps the backend's native request or response.

**Engine query nodes** bring engine features into the same expression tree as the common API. They compile only on their engine and raise `UnsupportedFeature` everywhere else:

```python
from sift.backends.esfamily import query as es

ArticleIndex.search(
    es.FunctionScore(
        sift.Match("climate"),
        functions=(
            es.decay(ArticleIndex.published_at, origin="now", scale="30d"),
            es.field_value_factor(ArticleIndex.views, modifier="log1p"),
        ),
    )
).filter(ArticleIndex.category == "news")

ArticleIndex.search().filter(es.RawQuery({"match_phrase_prefix": {"title": "clim"}}))
```

`FunctionScore`, `RawQuery`, `decay()` and `field_value_factor()` work on Elasticsearch and OpenSearch. (Pinned results are a core feature now: `sift.Pinned`, on every backend.) `decay()` encodes `origin` with the field's type, so `origin=date(2026, 3, 1)` works as well as `"now"`.

## Writing a backend

A backend subclasses `sift.BaseBackend` and implements a small contract:

| Method | Purpose |
|---|---|
| `features` | A `Features` declaring what it supports |
| `setup(index)` | Create storage; idempotent |
| `_execute(index, spec)` | Run a `SearchSpec` and return `Results` |
| `_upsert(index, docs)`, `_delete(index, ids)`, `_clear(index)` | Writes, each returning a `WriteResult` |
| `_start_rebuild(index)` | Optional, with `Feature.ATOMIC_REBUILD` |
| `check()` | Health findings for `manage.py check` |

Query nodes are turned into the engine's format by `Compiler` subclasses, whose methods are marked `@handles(NodeType)`. Third parties can add support for new nodes with `SomeCompiler.register(NodeType)`.

Every backend should pass the shared test suite:

```python
from sift.testing import BackendConformance


class TestMyBackend(BackendConformance):
    @pytest.fixture
    def alias(self):
        return "my_backend"
```

## Package layout

```
packages/
├── py-sift/sift/          the framework-agnostic core; must not import Django
│   ├── fields.py          field types: typed query references and document values
│   ├── index.py           Index: what gets indexed, from what source
│   ├── registry.py        registered indexes
│   ├── query/             building searches
│   │   ├── search.py      Search, the immutable builder, and SearchSpec
│   │   ├── nodes.py       the query tree: text, filters, boolean logic, vectors
│   │   ├── lookups.py     Q() and keyword lookups (field__gte=...)
│   │   ├── facets.py      terms and histogram facets, buckets
│   │   ├── sorting.py     Sort and score
│   │   ├── rewrite.py     the query rewrite pipeline
│   │   ├── synonyms.py, curation.py   rewrites for synonyms and pinned/hidden results
│   │   └── hybrid.py      hybrid search by reciprocal rank fusion
│   ├── results.py         Results, Hit, facet results
│   ├── indexing.py        update, rebuild, delete, clear
│   ├── backends/
│   │   ├── base.py, compiler.py, features.py, handler.py   the backend contract
│   │   ├── cache.py, highlight.py, vectors.py              shared machinery
│   │   ├── memory.py, elasticsearch.py, opensearch.py, meilisearch.py, typesense.py
│   │   ├── postgres.py, sqlite.py   SQL backends, built on SQLAlchemy Core
│   │   ├── sql/           what they share: connection.py (SqlConnection, EngineConnection), base.py
│   │   ├── esfamily/      shared by Elasticsearch and OpenSearch
│   │   └── hosted.py      value helpers shared by Meilisearch and Typesense
│   └── testing/           the shared backend test suite, container services, pytest fixtures
└── django-sift/django_sift/
    ├── indexes.py         ModelIndex
    ├── backends/          connection.py (Django's connections for the SQL backends), postgres.py, sqlite.py
    ├── tracking.py, throttle.py, outbox.py, tasks.py, jobs.py   keeping indexes in sync
    ├── cache.py           result caching on Django's cache framework
    ├── rewrites.py        admin-managed synonyms and curations
    ├── forms.py, views.py search forms and views
    ├── admin/             the admin: index pages, sandbox, synonyms, curations
    ├── contrib/           drf.py, filters.py
    └── apps.py, checks.py, models.py, management/, templates/, migrations/, static/
```

A ruff rule bans Django imports anywhere in py-sift, and a test imports every py-sift module with Django blocked.

## Development

```bash
uv sync                                   # the whole workspace, editable
(cd packages/py-sift && uv run pytest)    # the core; starts containers as needed (Docker or Podman)
(cd packages/django-sift && uv run pytest)
(cd packages/django-sift && uv run pytest -m browser)  # sift.js in headless Chromium (once: uv run playwright install chromium)
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run tox                                # core, plus django-sift on every supported Django version
uv build --all-packages                   # both wheels
```

Integration tests start their services (e.g. PostgreSQL) with testcontainers, once per run. Docker and Podman both work; `SIFT_CONTAINER_RUNTIME=docker|podman` forces one. For a faster loop, start the services once and point the tests at them:

```bash
docker compose up -d     # or: podman compose up -d
export SIFT_TEST_POSTGRES_URL=postgresql://sift:sift@localhost:54329/sift
```

See [`docs/plan.md`](docs/plan.md) for the architecture and roadmap, and [`docs/research.md`](docs/research.md) for the engine comparison behind it.

## License

MIT
