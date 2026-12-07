---
title: Defining an index
description: Declare an index, choose where its documents and values come from, and register it.
---

An index is a class that describes the documents you search. This page covers where documents and their values come from, the `Meta` options, and registering an index. In Django, see [Model indexes](../django/model-indexes.md) for indexes whose documents come from a model.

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

## Where values come from

By default, a field reads the attribute or dict key with the same name as the field. There are two other ways to get a value:

| Way | Example | Use it when |
|---|---|---|
| The attribute with the field's name | `title = sift.TextField()` reads `obj.title` | This is the default. |
| `source=` | `sift.KeywordField(source="author.name")` | The value is on a related object. Callables on the path are called. |
| `prepare_<field>()` | `def prepare_minutes(self, obj): ...` | The value needs computing. |

`prepare_<field>()` methods run in the order the fields are declared. A method can read the fields prepared before it as `self.<name>`:

```python
import python_sift as sift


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

Every document has a string id. A `sift.Index` reads it from `obj["id"]` or `obj.id`.

To use something else, override the class method `get_document_id(cls, obj)`. An id can be any text. Meilisearch only accepts keys made of a few characters, so sift spells ids out for it, and an id there can be at most 468 characters once spelled out. See [Meilisearch document ids](../reference/backends/meilisearch.md#document-ids).

## Meta options

| Option | Default | Meaning |
|---|---|---|
| `name` | Required | The index's name. Backends name their storage after it. |
| `backends` | `("default",)` | The backend aliases the index lives on. Writes go to all of them, and searches use the first. |
| `description` | `""` | A description for people, shown in tools that list indexes. |
| `partitions` | `None` | Store the index as one index per value. See [Multiple indexes](multiple-indexes.md#partitions-one-index-per-value). |
| `translations` | `sift.Translations("fields")` | How languages are stored. `None` turns translations off. See [Languages](languages.md). |

Django's `ModelIndex` adds `model` and `related`, and names the index after the model. See [Model indexes](../django/model-indexes.md#meta-options).

## Abstract indexes

To share fields between indexes, declare a base class with `abstract=True`. An abstract index needs no `name` and can't be registered:

```python
import python_sift as sift


class PublishedIndex(sift.Index, abstract=True):
    published_at = sift.DateTimeField(filterable=True, sortable=True)


class NewsIndex(PublishedIndex):
    title = sift.TextField()

    class Meta:
        name = "news"
```

## Registering an index

`@sift.register` adds an index to `python_sift.registry`, under its name. Code that only knows an index's name finds it there, such as `indexing.refresh("listings", ids)` in a [background worker](writing-documents.md#background-workers). Integrations find indexes there as well: django-sift syncs, lists and checks the registered indexes.

```python
import python_sift as sift


@sift.register
class ListingIndex(sift.Index):
    title = sift.TextField()

    class Meta:
        name = "listings"


sift.registry.get("listings")  # ListingIndex
```

You can search and write to an index that isn't registered.

`register()` refuses a second index with the same name and raises `RegistryError`. To customize an index that a reusable package ships, subclass it and replace the original with `registry.replace()`. The subclass keeps the original's name, so it uses the same storage:

```python
import python_sift as sift
from events.search import EventIndex


class MyEventIndex(EventIndex):
    organiser = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyEventIndex)
```

## Applying changes to an index

sift creates the storage for an index itself, the way a search engine creates its own indexes.

`python_sift.indexing.setup(ListingIndex)` creates the storage and applies new fields in place where the engine allows it. Some changes can't be made in place, such as a new field type or language. For those, `setup()` raises `ConfigurationError` and tells you to rebuild the index with `indexing.rebuild()`.

The first write to an index in a process also sets up its storage, but later writes don't apply changes. Run `setup()` or `rebuild()` after changing an index. In Django, run `python manage.py sift setup`.

## See also

- [Fields and flags](fields.md)
- [Object and nested fields](nested-fields.md)
- [Writing documents](writing-documents.md)
