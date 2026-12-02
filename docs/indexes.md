# Defining indexes

An index describes **what** gets indexed and **what each field is used for**, independent of any engine. Backends build their storage from it: PostgreSQL expression indexes, an Elasticsearch mapping, Meilisearch settings, a Typesense schema.

An index is its own class, separate from your model: one model can feed several indexes, and an index can be fed by something that isn't a model at all.

- [Two kinds of index](#two-kinds-of-index)
- [Fields](#fields)
- [What a field is used for: flags](#what-a-field-is-used-for-flags)
- [Field options](#field-options)
- [Computing values: `prepare_<field>`](#computing-values-prepare_field)
- [Document ids](#document-ids)
- [Meta options](#meta-options)
- [Registering indexes](#registering-indexes)
- [Reusable apps and overriding indexes](#reusable-apps-and-overriding-indexes)

## Two kinds of index

**`sift.Index`** (py-sift) gets its documents from you: dicts or objects with attributes named like the fields.

```python
import sift


class PlaceIndex(sift.Index):
    title = sift.TextField(boost=3)
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        name = "places"

    @classmethod
    def get_documents(cls):
        """What a full rebuild indexes."""
        return fetch_places()
```

**`sift.ModelIndex`** (django-sift) gets them from a Django model. It reads `Meta.model`, rebuilds from `get_queryset()`, loads model instances for results (`results.objects()`), and keeps itself in sync when objects are saved or deleted (see [Keeping indexes up to date](indexing.md)).

```python
# blog/search.py
import django_sift as sift

from .models import Article, Author, Topic


@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3, autocomplete=True)
    body = sift.TextField()
    category = sift.KeywordField(filterable=True, facetable=True)
    topics = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    author_name = sift.KeywordField(null=True, source="author.name", filterable=True)
    published_at = sift.DateTimeField(filterable=True, sortable=True)
    views = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    location = sift.GeoPointField(null=True, filterable=True)

    class Meta:
        model = Article
        related = {Author: "author", Topic: "topics"}  # re-index when these change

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

`get_queryset()` decides which objects belong in the index. An object that stops matching it, e.g. an article that's unpublished, is removed from the index on its next save.

## Fields

| Field | Value type | Operations it offers |
|---|---|---|
| `TextField(boost=1.0, autocomplete=False)` | `str` | Full-text matching; searchable by default. `autocomplete=True` makes it the default for [autocomplete](searching.md#text). Not filterable: use a `KeywordField` for exact values. |
| `KeywordField` | `str` | `==`, `!=`, `.any_of([...])`, `.startswith()`, `.terms()` facet, `.asc()`/`.desc()` |
| `IntegerField`, `FloatField`, `DecimalField` | `int`, `float`, `Decimal` | the above plus `<`, `<=`, `>`, `>=`, `.range(lo, hi)`, `.histogram(interval=)`, `.ranges([...])`, `.stats()` |
| `DateField`, `DateTimeField` | `date`, `datetime` | comparisons, `.range()`, `.histogram(interval=CalendarInterval.MONTH)`, `.ranges()`, `.stats()` |
| `BooleanField` | `bool` | `==`, `!=`, `.terms()` |
| `GeoPointField` | `GeoPoint(lat, lon)` | `.within(point, km=)`, `.within_box(top_left, bottom_right)`, `.by_distance(point)` sort |
| `VectorField(dims=, similarity=)` | `tuple[float, ...]` | `.nearest(vector, k=)`; see [vectors](vectors.md) |
| `ListField(inner)` | `list[...]` | the inner field's filters, matching when *any* element matches. Never null: a missing value becomes `[]`. |

Every field has `.boosted(n)`, for weighting it in one query; see [Searching](searching.md#text). Filterable fields have `.exists()`.

Fields only offer the operations that make sense for them, so the type checker rejects `ArticleIndex.title > 3` or `ArticleIndex.category.histogram(...)` before anything runs.

**Datetimes:** aware datetimes are stored in UTC. Naive ones are stored as given, and the engines that need a zone take them as UTC, so use aware datetimes (Django's `USE_TZ = True`).

## What a field is used for: flags

You declare what each field is used for, and both sift and the backends rely on it:

| Flag | Allows | What backends do with it |
|---|---|---|
| `searchable=True` (default for `TextField`) | text queries | Included in the full-text index: the PostgreSQL `tsvector`, the SQLite FTS5 table, the Meilisearch `searchableAttributes`, Typesense's `query_by`. |
| `filterable=True` | `filter()`, `exclude()`, `boost()` | PostgreSQL: expression indexes for ranges. Meilisearch `filterableAttributes`; indexed fields in Typesense. |
| `facetable=True` | `facet()`, `collapse()` | Meilisearch filterable; Typesense `facet: true`. |
| `sortable=True` | `order_by()`, `boost()` | PostgreSQL: expression indexes for sorting. Meilisearch `sortableAttributes`; Typesense `sort: true` for strings. |

Using a field for something it isn't declared for fails at once, with a hint:

```
FieldError: 'category' is not sortable on blog.article; declare it with sortable=True.
```

Declare only what you use: each flag costs index space, and on Meilisearch and Typesense, write time too. Changing flags later is fine. Run `manage.py sift setup` (or `backend.setup(index)`) to apply them; where an engine can't change a field in place, `setup` tells you to rebuild.

## Field options

| Option | Meaning |
|---|---|
| `null=True` | The field may be missing; its type becomes `V \| None`. Fields are non-null by default, and indexing a `None` into a non-null field raises, so the types can be trusted. |
| `source="author.name"` | A dotted attribute path to read the value from (callables are called). Default: the field's own name. |
| `description="..."` | Documents the field in the admin. |
| `options={"elasticsearch": {...}}` | Engine-specific settings, keyed by backend family. They never leak into the common API. |

Which engines read `options`:

| Key | Merged into | Example |
|---|---|---|
| `"elasticsearch"` | the field's mapping | `{"analyzer": "dutch"}`, `{"similarity": "boolean"}`, `{"copy_to": "all_text"}` |
| `"opensearch"` | the field's mapping | same as above |
| `"typesense"` | the field's schema entry | `{"locale": "nl"}`, `{"stem": True}`, `{"infix": True}` |

PostgreSQL, SQLite and Meilisearch have no per-field engine settings. Their text analysis is configured per backend or per index; see their [backend pages](backends/README.md).

## Computing values: `prepare_<field>`

A `prepare_<field>(self, obj)` method computes a field's value instead of reading an attribute:

```python
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField()
    reading_minutes = sift.IntegerField(filterable=True)

    def prepare_reading_minutes(self, obj):
        return max(1, len(obj.body.split()) // 200)
```

Prepare methods run in field order, on the document being built, so a method can use fields prepared before it (`self.title`).

## Document ids

Every document has a string id:

- `sift.Index` reads `obj["id"]` or `obj.id`.
- `ModelIndex` uses the model's primary key.

Override `get_document_id(cls, obj)` for anything else. Meilisearch only accepts ids made of `a-z A-Z 0-9 - _`.

## Meta options

| Option | Meaning | Default |
|---|---|---|
| `name` | The index's name; backends name their storage after it | the model label, e.g. `"blog.article"` (`ModelIndex`); required otherwise |
| `model` | The model (`ModelIndex` only) | |
| `description` | Shown in the admin and `manage.py sift status` | `""` |
| `backends` | Aliases this index lives on. Writes go to all of them; searches use the first unless you call `.using(alias)`. | `("default",)` |
| `related` | `{Model: "lookup__path"}`: other models whose data your documents include. Changing them re-indexes the affected documents. For relations a lookup can't express, override `get_related_objects()`. | `{}` |

`class BaseIndex(sift.Index, abstract=True)` declares a base class with shared fields that can't be registered itself.

## Registering indexes

Registering puts an index in `sift.registry`. That's what the admin, `manage.py sift`, automatic syncing and admin-managed synonyms use to find indexes.

- **Django:** decorate with `@sift.register` in your app's `search.py`, which django-sift imports at startup.
- **Without Django:** registering is optional. Searching and `sift.indexing` work on any index class, but tools that iterate `sift.registry` only see registered ones.

## Reusable apps and overriding indexes

A reusable app can ship an index, and a project can customise it by subclassing it and swapping it in. The subclass keeps the original name, so it uses the same storage:

```python
from shop.search import ProductIndex


class MyProductIndex(ProductIndex):
    brand = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyProductIndex)
```

Plain `register()` refuses to overwrite an existing name, so two apps can't claim the same index by accident.
