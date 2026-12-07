---
title: Defining an index
description: Describe what gets indexed, where documents come from, and register the index.
---

An index is a class. Its fields say what each document holds and what each field is used for. It doesn't depend on any engine: each backend builds its own storage from it.

```python
import django_sift as sift

from .models import Listing


@sift.register
class ListingIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    description = sift.TextField()
    city = sift.KeywordField(filterable=True, facetable=True)
    bedrooms = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    price = sift.DecimalField(filterable=True, sortable=True)
    listed_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        model = Listing
```

An index is separate from your model. One model can feed several indexes, and an index can be fed by something that isn't a model.

## Two kinds of index

| Class | Package | Documents come from |
|---|---|---|
| `sift.Index` | python-sift | `get_documents()`: dicts or objects with attributes named like the fields |
| `sift.ModelIndex` | django-sift | `Meta.model` and `get_queryset()` |

A plain index for data that isn't in Django:

```python
import python_sift as sift


class EventIndex(sift.Index):
    title = sift.TextField()
    venue = sift.KeywordField(filterable=True, facetable=True)
    starts_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "events"

    @classmethod
    def get_documents(cls):
        return fetch_events_from_api()
```

A `ModelIndex` adds, on top of everything a plain index does:

- documents read through `get_queryset()`, by default `Meta.model._default_manager.all()`;
- the primary key as the document id;
- `results.objects()`, which loads the model instances for the hits;
- automatic updates when objects are saved or deleted. See [Keeping indexes in sync](keeping-in-sync.md).

## Which objects are indexed

Override `get_queryset()` to choose them, and to load related data in a fixed number of queries:

```python
@sift.register
class ArticleIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    author_name = sift.KeywordField(source="author.name", filterable=True)
    topics = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)

    class Meta:
        model = Article

    @classmethod
    def get_queryset(cls):
        return (
            Article.objects.filter(status="published")
            .select_related("author")
            .prefetch_related("topics")
        )

    def prepare_topics(self, article):
        return [topic.name for topic in article.topics.all()]
```

An article that stops matching the queryset, for example when it's unpublished, is removed from the index on its next save.

## Where values come from

| Way | Example | Use it when |
|---|---|---|
| The attribute with the field's name | `title = sift.TextField()` reads `obj.title` | The default |
| `source=` | `sift.KeywordField(source="author.name")` | The value is on a related object. Callables on the path are called. |
| `prepare_<field>()` | `def prepare_topics(self, obj): ...` | The value needs computing |

`prepare_<field>` methods run in field order. A method can read fields prepared before it as `self.<name>`:

```python
class RecipeIndex(sift.Index):
    title = sift.TextField()
    steps = sift.TextField()
    minutes = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        name = "recipes"

    def prepare_minutes(self, obj):
        return sum(step["minutes"] for step in obj["timed_steps"])
```

## Related models

When a document includes data from other models, list them in `Meta.related`. Each maps a model to the lookup from your model to it. Saving an `Author` then re-indexes that author's articles:

```python
class Meta:
    model = Article
    related = {Author: "author", Topic: "topics"}
```

Many-to-many changes are followed too. For relations a lookup can't express, override `get_related_objects(cls, instance)` and return the affected objects.

## Document ids

Every document has a string id.

- `sift.Index` reads `obj["id"]` or `obj.id`.
- `ModelIndex` uses the primary key.

Override the class method `get_document_id(cls, obj)` for anything else. Meilisearch only accepts ids made of `a-z A-Z 0-9 - _`.

## Meta options

| Option | Default | Meaning |
|---|---|---|
| `name` | Required for `sift.Index`. The model label (`"blog.article"`) for `ModelIndex`. | The index's name. Backends name their storage after it. |
| `model` | | `ModelIndex` only: the model |
| `related` | `{}` | `ModelIndex` only: related models to follow |
| `backends` | `("default",)` | Backend aliases the index lives on. Writes go to all; searches use the first. |
| `description` | `""` | Shown in the admin and `manage.py sift status` |
| `partitions` | `None` | Store the index as one index per value: see [Multiple indexes](multiple-indexes.md#partitions-one-index-per-value) |
| `translations` | `sift.Translations("fields")` | How languages are stored: see [Languages](languages.md) |

For a base class with shared fields, declare it abstract. It can't be registered:

```python
class PublishedIndex(sift.ModelIndex, abstract=True):
    published_at = sift.DateTimeField(filterable=True, sortable=True)
```

## Registering

`@sift.register` puts an index in `python_sift.registry`. The admin, `manage.py sift`, automatic syncing and admin-managed synonyms find indexes there. With Django, register indexes in your app's `sift.py`; django-sift imports every app's `sift.py` at startup.

You can search and index an unregistered index, but it won't be synced, listed in the admin or handled by `manage.py sift`.

`register()` refuses a second index with the same name. To customize an index a reusable app ships, subclass it and replace the original. The subclass keeps the name, so it uses the same storage:

```python
import django_sift as sift
from events.sift import EventIndex


class MyEventIndex(EventIndex):
    organiser = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyEventIndex)
```

## Applying changes

sift creates storage itself, the way a search engine creates its own index. Index changes never need Django migrations.

- `python manage.py sift setup` creates storage and applies new fields in place where the engine can.
- Where the engine can't change a field in place (a new type or language), `setup` raises `ConfigurationError` and tells you to run `python manage.py sift rebuild`.
- Without Django, call `python_sift.indexing.setup(Index)`. The first write also sets up storage.

## Next

- [Fields and flags](fields.md): every field type and option
- [Object and nested fields](nested-fields.md)
- [Keeping indexes in sync](keeping-in-sync.md)
- [Searching](searching.md)
