---
title: Defining an index
description: Declare an index, choose where its documents and values come from, and register it.
---

An index is a class that describes the documents you search. This page covers where documents and their values come from, model indexes in Django, the `Meta` options, and registering an index.

Each field of an index says what a document holds and what that value is used for. The index doesn't depend on an engine. Each backend creates its own storage from it.

```python
import python_sift as sift


class ListingIndex(sift.Index):
    title = sift.TextField(boost=3)
    description = sift.TextField()
    city = sift.KeywordField(filterable=True, facetable=True)
    bedrooms = sift.IntegerField(filterable=True, facetable=True, sortable=True)
    price = sift.DecimalField(filterable=True, sortable=True)
    listed_at = sift.DateTimeField(filterable=True, sortable=True)

    class Meta:
        name = "listings"

    @classmethod
    def get_documents(cls):
        return fetch_listings()
```

The field types and flags are described in [Fields and flags](fields.md).

## Where documents come from

A plain `sift.Index` gets its documents from the class method `get_documents()`. It returns an iterable of dicts, or of objects with attributes named like the fields. `indexing.rebuild()` and `indexing.update()` call it when you don't pass documents yourself:

```python
from python_sift import indexing

indexing.rebuild(ListingIndex)  # everything from get_documents()
indexing.update(ListingIndex, [new_listing])  # only these
```

In Django, a `ModelIndex` reads its documents from a model instead. See [Model indexes](#model-indexes).

## Where values come from

By default, a field reads the attribute or dict key with the same name as the field. There are two other ways to get a value:

| Way | Example | Use it when |
|---|---|---|
| The attribute with the field's name | `title = sift.TextField()` reads `obj.title` | This is the default. |
| `source=` | `sift.KeywordField(source="author.name")` | The value is on a related object. Callables on the path are called. |
| `prepare_<field>()` | `def prepare_minutes(self, obj): ...` | The value needs computing. |

`prepare_<field>()` methods run in the order the fields are declared. A method can read the fields prepared before it as `self.<name>`:

```python
class RecipeIndex(sift.Index):
    title = sift.TextField()
    minutes = sift.IntegerField(filterable=True, sortable=True)
    quick = sift.BooleanField(filterable=True, facetable=True)

    class Meta:
        name = "recipes"

    def prepare_minutes(self, obj):
        return sum(step["minutes"] for step in obj["steps"])

    def prepare_quick(self, obj):
        return self.minutes <= 30
```

## Document ids

Every document has a string id. A plain `sift.Index` reads it from `obj["id"]` or `obj.id`. A `ModelIndex` uses the primary key.

To use something else, override the class method `get_document_id(cls, obj)`. Meilisearch only accepts ids made of the characters `a-z A-Z 0-9 - _`.

## Model indexes

In Django, `sift.ModelIndex` reads documents from a model. Set the model in `Meta.model`:

```python
import django_sift as sift

from .models import Listing


@sift.register
class ListingIndex(sift.ModelIndex):
    title = sift.TextField(boost=3)
    city = sift.KeywordField(filterable=True, facetable=True)
    price = sift.DecimalField(filterable=True, sortable=True)

    class Meta:
        model = Listing
```

A `ModelIndex` does everything a plain index does. It also:

- reads documents through `get_queryset()`, which returns `Meta.model._default_manager.all()` by default;
- uses the primary key as the document id;
- offers `results.objects()`, which loads the model instances for the hits;
- updates the index when objects are saved or deleted, as described in [Keeping indexes in sync](keeping-in-sync.md).

An index is separate from the model. One model can feed several indexes.

### Choosing which objects are indexed

Override `get_queryset()` to choose the objects. It is also the place to load related data with a fixed number of queries:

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

When an article stops matching the queryset, for example because it was unpublished, it is removed from the index the next time it is saved.

### Related models

A document often includes data from other models, such as the author's name above. List those models in `Meta.related`, each with the lookup from your model to it:

```python
class Meta:
    model = Article
    related = {Author: "author", Topic: "topics"}
```

Saving an `Author` then re-indexes that author's articles. Many-to-many changes are followed as well. For relations that a lookup can't express, override the class method `get_related_objects(cls, instance)` and return the affected objects.

## Meta options

| Option | Default | Meaning |
|---|---|---|
| `name` | Required for `sift.Index`. For a `ModelIndex`, the model's label, such as `"blog.article"`. | The index's name. Backends name their storage after it. |
| `model` | | `ModelIndex` only. The model to index. |
| `related` | `{}` | `ModelIndex` only. Related models to follow. |
| `backends` | `("default",)` | The backend aliases the index lives on. Writes go to all of them, and searches use the first. |
| `description` | `""` | Shown in the admin and by `manage.py sift status`. |
| `partitions` | `None` | Store the index as one index per value. See [Multiple indexes](multiple-indexes.md#partitions-one-index-per-value). |
| `translations` | `sift.Translations("fields")` | How languages are stored. `None` turns translations off. See [Languages](languages.md). |

## Abstract indexes

To share fields between indexes, declare a base class with `abstract=True`. An abstract index needs no `name` and can't be registered:

```python
class PublishedIndex(sift.Index, abstract=True):
    published_at = sift.DateTimeField(filterable=True, sortable=True)


class NewsIndex(PublishedIndex):
    title = sift.TextField()

    class Meta:
        name = "news"
```

`sift.ModelIndex` takes `abstract=True` in the same way.

## Registering an index

`@sift.register` adds an index to `python_sift.registry`. The admin, `manage.py sift`, automatic syncing and admin-managed synonyms all find indexes there.

In Django, register indexes in your app's `sift.py` module. django-sift imports the `sift.py` of every installed app at startup.

You can search and write to an index that isn't registered. It won't be synced automatically, listed in the admin or handled by `manage.py sift`.

`register()` refuses a second index with the same name. To customize an index that a reusable app ships, subclass it and replace the original with `registry.replace()`. The subclass keeps the original's name, so it uses the same storage:

```python
import django_sift as sift
from events.sift import EventIndex


class MyEventIndex(EventIndex):
    organiser = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyEventIndex)
```

## Applying changes to an index

sift creates the storage for an index itself, the way a search engine creates its own indexes. Changing an index never needs a Django migration.

In Django, `python manage.py sift setup` creates storage and applies new fields in place where the engine allows it. Some changes can't be made in place, such as a new field type or language. For those, `setup` raises `ConfigurationError` and tells you to run `python manage.py sift rebuild`.

Without Django, call `python_sift.indexing.setup(ListingIndex)`. The first write to an index in a process also sets up its storage, but later writes don't apply changes. Run `setup` or `rebuild` after changing an index.

## See also

- [Fields and flags](fields.md)
- [Object and nested fields](nested-fields.md)
- [Keeping indexes in sync](keeping-in-sync.md)
