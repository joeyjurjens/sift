---
title: Indexes and indexing
description: The class methods of Index and ModelIndex, the registry, and the functions in python_sift.indexing.
---

This page lists the methods of `sift.Index` and Django's `ModelIndex`, the registry, and the functions that write to an index. The guides are [Defining an index](../guides/defining-an-index.md) and [Writing documents](../guides/writing-documents.md).

## `Index`

`sift.Index` is the base class of every index. The class describes the fields. An instance is one document, with its field values as typed attributes, which is what `hit.doc` holds.

```python
import python_sift as sift


class ListingIndex(sift.Index):
    title = sift.TextField()

    class Meta:
        name = "listings"
```

Subclass it with `abstract=True` to share fields between indexes. The `Meta` options are listed in [Defining an index](../guides/defining-an-index.md#meta-options).

### Methods to override

| Class method | Default | Meaning |
|---|---|---|
| `get_documents()` | Raises `NotImplementedError` | The objects to index when `update()` or `rebuild()` gets none. Dicts, or objects with attributes named like the fields. |
| `iterate_objects(objs, *, batch_size)` | `iter(objs)` | How `update()` and `rebuild()` read their objects, which they prepare `batch_size` at a time. Override it for a source that loads everything when iterated. See [Indexing many objects](../guides/writing-documents.md#indexing-many-objects). |
| `get_document_id(obj)` | `obj["id"]` or `obj.id`, as a string | The document id of an object. |
| `load_objects(ids)` | Raises `NotImplementedError` | The source objects for `ids`, in that order, leaving out those that no longer exist. Used by `results.objects()` and `indexing.refresh()`. |
| `aload_objects(ids)` | Runs `load_objects()` in a thread | The async form of `load_objects()`. |

`prepare_<field>(self, obj)` instance methods compute a field's value. See [Where values come from](../guides/defining-an-index.md#where-values-come-from).

### Searching

| Class method | Returns |
|---|---|
| `search(query=None, *, fields=None)` | A new `Search`. `query` is text or a query node. `fields` limits and weights the searched fields. See [Search API](search-api.md). |

### Fields and profiles

| Class method | Returns |
|---|---|
| `get_fields()` | The fields as stored, by name, with [configuration](../guides/fields.md#fields-added-without-code) applied. A translated field appears once per language. |
| `get_field(name)` | One field by name. A translated field's own name gives the field as declared. |
| `field(name)` | The same, typed as `Any`, for fields that configuration adds: `ProductIndex.field("color").terms()`. |
| `public_fields()` | The fields as code names them, with each translated field once under its own name. Generated forms and parameters offer these. |
| `nested_fields()` | The nested fields, by name. |
| `searchable_fields()` | `FieldBoost(name, boost)` for each searchable field. |
| `autocomplete_fields()` | The fields `sift.Autocomplete` searches by default. |
| `get_profiles()` | The [search profiles](../guides/relevance.md#search-profiles), by name, including `main` and `autocomplete`. |
| `get_profile(name)` | One profile. An unknown name raises `FieldError`. |

### Documents

| Class method | Returns |
|---|---|
| `prepare(obj)` | The `Document` to index for one object: its `id` and its field values in `data`. |
| `prepare_many(objs, *, embed=True)` | Documents for several objects. Vector fields that embed text get their vectors in one batch per field. `embed=False` leaves the text for the backend to embed. |
| `from_document(document)` | The typed document that hits hold. |
| `to_json(data)`, `from_json(data)` | Document values to and from JSON-compatible form. |

### Partitions and translations

| Class method or attribute | Meaning |
|---|---|
| `in_partition(value)` | The index of one [partition](../guides/multiple-indexes.md#partitions-one-index-per-value), stored as `<name>__<value>`. |
| `partitions()` | Where the documents are stored: an index per partition, or the index itself. |
| `partition` | On a partition's index, its value. `None` otherwise. Readable as `self.partition` in `prepare_<field>()`. |
| `translated_class()` | The class of the indexed objects, which the [translation source](../guides/languages.md#where-languages-come-from-translation-sources) is asked about. `None` for `Index`. |

## `ModelIndex`

Django's `sift.ModelIndex` subclasses `Index`. It takes `Meta.model` and `Meta.related`, as described in [Model indexes](../django/model-indexes.md), and changes these methods:

| Class method | Default |
|---|---|
| `get_model()` | `Meta.model`. |
| `get_queryset()` | `Meta.model._default_manager.all()`. Override it to choose the objects and prefetch related data. |
| `get_documents()` | `get_queryset()`. |
| `iterate_objects(objs, *, batch_size)` | A queryset that hasn't been evaluated is read with `iterator(chunk_size=batch_size)`, so only one batch of rows is in memory. Anything else is iterated as it is. |
| `get_document_id(obj)` | `str(obj.pk)`. |
| `get_related_objects(instance)` | The indexed objects whose documents include data from `instance`, found through `Meta.related`. Override it for relations a lookup can't express. |
| `load_objects(ids)`, `aload_objects(ids)` | The model instances for `ids` from `get_queryset()`, in that order, with one query. |
| `translated_class()` | The model. |

The default name is the model's label, such as `"blog.article"`.

## The registry

`python_sift.registry` holds the registered indexes by name. `sift.register` is `registry.register`.

| Method | Does |
|---|---|
| `register(index)` | Registers an index, also as a decorator. Raises `RegistryError` for an abstract index, or a second index with the same name. |
| `replace(index)` | Registers an index in place of the one with the same name. |
| `unregister(index)` | Removes an index. |
| `get(name)` | The index registered as `name`. Raises `RegistryError` if there is none. |
| `name in registry` | Whether an index is registered under `name`. |
| `iter(registry)` | The registered indexes. |
| `subscribe(listener)` | Calls `listener(index)` for every index registered so far and from now on. Integrations use it. |

## Indexing functions

The functions in `python_sift.indexing` write to every backend in the index's `Meta.backends`, or to the aliases given in `using`. Each has an async version with an `a` in front: `asetup()`, `aupdate()`, `arefresh()`, `arebuild()`, `adelete()` and `aclear()`. In Django, `django_sift.indexing` offers the same functions.

| Function | Does |
|---|---|
| `setup(index, *, using=None)` | Creates the storage and applies new settings in place. Raises `ConfigurationError` when a change needs a rebuild. |
| `update(index, objs=None, *, using=None, batch_size=500, progress=None)` | Adds or replaces the documents of `objs`, or of `get_documents()`. |
| `refresh(index, ids, *, using=None, batch_size=500, unchanged=False)` | Loads `ids` with `load_objects()`, upserts the objects it finds and deletes the documents of the others. `index` can be a registered name. `unchanged=True` is for objects nobody edited whose documents get other values all the same, such as a [popularity](../django/popularity.md#refreshing-documents) score. See [Writing documents](../guides/writing-documents.md#refreshing-unchanged-objects). |
| `rebuild(index, objs=None, *, using=None, batch_size=500, progress=None, force=False)` | Replaces every document and swaps the new set in atomically. Raises `RebuildRunning` while another rebuild runs. `force=True` discards the marker a killed rebuild left. |
| `delete(index, ids, *, using=None)` | Deletes documents by id. |
| `clear(index, *, using=None)` | Deletes every document. |

`progress` is called with the size of each batch. Its type is `indexing.Progress`, a callable that takes an `int`. The first write to an index in a process sets up its storage, but doesn't apply later changes.

### `WriteResult`

Every write function except `setup()` returns a list of `WriteResult`s, one per backend.

| Attribute or method | Meaning |
|---|---|
| `backend` | The backend alias. |
| `count` | How many documents the write covered. |
| `wait(timeout=None)` | Blocks until the write is searchable, and returns the result. |
| `await result` | Waits without blocking the event loop. Bound it with `asyncio.timeout()`. |

See [When writes become visible](../guides/writing-documents.md#when-writes-become-visible).

### `flush_outbox()`

Django only, in `django_sift.indexing`. `flush_outbox(*, using="default", include_waiting=False)` writes the pending changes of [task mode](../django/automatic-updates.md#task-mode) recorded in database `using`. `include_waiting=True` also retries changes that are still backing off from a failure.

## See also

- [Defining an index](../guides/defining-an-index.md)
- [Writing documents](../guides/writing-documents.md)
- [Model indexes](../django/model-indexes.md)
- [Field types](field-types.md)
