---
title: Model indexes
description: Index a Django model with ModelIndex, choose which objects are indexed, follow related models and register the index.
---

A `ModelIndex` is an index whose documents come from a Django model. This page covers declaring one, choosing which objects are indexed, following related models, registering the index and applying changes to it. Fields, flags and the rest of the index API work as described in [Defining an index](../guides/defining-an-index.md).

## Declaring a model index

Set the model in `Meta.model`:

```python title="listings/sift.py"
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
- updates the index when objects are saved or deleted, as described in [Automatic updates](automatic-updates.md).

An index is separate from the model. One model can feed several indexes.

## Choosing which objects are indexed

Override `get_queryset()` to choose the objects. It is also the place to load related data with a fixed number of queries:

```python title="blog/sift.py"
import django_sift as sift

from .models import Article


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

## Related models

A document often includes data from other models, such as the author's name above. List those models in `Meta.related`, each with the lookup from your model to it:

```python
class Meta:
    model = Article
    related = {Author: "author", Topic: "topics"}
```

Saving an `Author` then re-indexes that author's articles. Many-to-many changes are followed as well. See [Automatic updates](automatic-updates.md#what-triggers-an-update). For relations that a lookup can't express, override the class method `get_related_objects(cls, instance)` and return the affected objects.


## Meta options

A `ModelIndex` takes the [`Meta` options of every index](../guides/defining-an-index.md#meta-options), with these differences:

| Option | Default | Meaning |
|---|---|---|
| `name` | The model's label, such as `"blog.article"` | The index's name. Backends name their storage after it. |
| `model` | Required | The model to index. |
| `related` | `{}` | Related models whose changes re-index the documents that include them, each with the lookup from `model` to it. |
| `description` | `""` | Shown in the admin and by `manage.py sift status`. |

`sift.ModelIndex` takes `abstract=True` like `sift.Index`, to share fields between model indexes. An abstract model index needs no `model`.

## Loading model instances

For a model index, `hit.id` is the primary key. `results.objects()` loads the model instances in hit order with one query through `get_queryset()`. Objects deleted since they were indexed are skipped. In async code, use `await results.aobjects()`, which uses Django's async ORM.

```python
from blog.sift import ArticleIndex

results = ArticleIndex.search("climate").execute()
articles = results.objects()
```

The index's `load_objects(ids)` does the same for a list of ids, and `indexing.refresh()` uses it to re-read changed objects.

## Registering an index

Register model indexes with `@sift.register`, in your app's `sift.py` module. django-sift imports the `sift.py` of every installed app at startup, the way the admin imports `admin.py`. The admin, `manage.py sift`, automatic updates and the search console's rules all find indexes in the registry.

You can search and write to an index that isn't registered. It won't be updated automatically, listed in the admin or handled by `manage.py sift`.

To customize an index that a reusable app ships, subclass it and replace the original with `registry.replace()`. The subclass keeps the original's name, so it uses the same storage:

```python title="myproject/sift.py"
import django_sift as sift
from events.sift import EventIndex


class MyEventIndex(EventIndex):
    organiser = sift.KeywordField(filterable=True, facetable=True)


sift.registry.replace(MyEventIndex)
```

## Applying changes to an index

Changing an index never needs a Django migration. sift creates the storage itself.

`python manage.py sift setup` creates storage and applies new fields in place where the engine allows it. Some changes can't be made in place, such as a new field type or language. For those, `setup` raises `ConfigurationError` and tells you to run `python manage.py sift rebuild`.

`sift rebuild` rebuilds without downtime, as described in [Rebuilding an index](../guides/writing-documents.md#rebuilding-an-index). You can also rebuild from the search console, which runs the rebuild as a job with progress and history.

## Partitioned model indexes

A model index can be [partitioned](../guides/multiple-indexes.md#partitions-one-index-per-value) like any index. Automatic updates, the console's jobs and `manage.py sift` write to every partition.

A new partition value means a new index. Run `manage.py sift setup` to create it, and fill it with `manage.py sift rebuild` or `indexing.update()`.

The search console counts the documents of every partition and rebuilds them one at a time; rebuilding one partition leaves the others as they are. Its search preview lets you pick a partition, or a language for language partitions. Settings made in the admin, such as fields and profiles, apply to all partitions alike. Synonyms and stopwords can also be for one language. See [the search console](search-console.md#languages).

## See also

- [Automatic updates](automatic-updates.md)
- [Fields and flags](../guides/fields.md)
- [Management commands](../reference/django/management-commands.md)
- [Index reference](../reference/indexes.md)
