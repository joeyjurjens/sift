---
title: Automatic updates
description: How django-sift updates model indexes when objects change, when it writes the changes, and how to hand them to a background worker.
---

Model indexes update themselves. When you save or delete an object, its document follows. This page covers what triggers an update, when changes are written, task mode and background workers, changes that Django doesn't signal, and pausing updates during a bulk import. Writing documents by hand works as described in [Writing documents](../guides/writing-documents.md).

```python
article.title = "Climate policy, explained"
article.save()  # ArticleIndex is updated after the transaction commits
```

## What triggers an update

django-sift reacts to these changes:

- saves and deletes of `Meta.model` objects,
- saves and deletes of models in `Meta.related`, which re-index the documents that include them,
- many-to-many changes.

A many-to-many change, such as `article.topics.add(topic)`, re-indexes the objects at both ends of the link, the article and the topic. It also re-indexes documents whose `Meta.related` path goes through that relation. Other articles of the topic aren't re-indexed, because their documents didn't change. If an index reads a many-to-many relation further away, declare the path to it in `Meta.related`, such as `{Topic: "article__topics"}` on an author index. Many-to-many changes that no index reads cost nothing.

Before writing a changed object, django-sift reads it again through `get_queryset()`. If the object no longer belongs in the index, because it was deleted or unpublished, its document is removed.

## Choosing when changes are written

The `SEARCH_INDEXING` setting controls when changes are written:

```python title="settings.py"
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}  # the defaults
```

| Mode | What happens | Use it when |
|---|---|---|
| `"on_commit"` | Changes are written in one batch after the transaction commits. | This suits most sites. A rolled-back save changes nothing. |
| `"task"` | Changes go to an outbox table in the same transaction. A Django task writes them and retries on failure. | The index must never miss a change, even across crashes and search outages. |
| `"inline"` | Changes are written immediately, during `save()`. | Tests, and scripts that search right after saving. |
| `"off"` | Nothing is written. | You index by hand. |

In `on_commit` and `inline` mode, a search outage never breaks a save. The error is logged, and the change is missing from the index until the object is written again. If that isn't acceptable, use `task` mode.

## Batching bursts of changes

Saving many objects one by one, as an import or a loop does, would send one write per save. `batch_window` groups these writes. The first change is written at once and opens a window of `batch_window` seconds, 0.5 by default. Changes made during the window are written together when it ends. A loop of 1,000 saves becomes a handful of writes. Set `batch_window` to `0` to write every change on its own. For a large import, [pausing automatic updates](#pausing-automatic-updates) and indexing once at the end is cheaper still.

Batching applies to `on_commit` and `inline` mode. A timer thread writes each batch. A management command waits for pending batches before it exits.

## Task mode

By default, task mode runs on Django's tasks framework, which is in Django 6 and later and in the `django-tasks` backport for earlier versions. To use another worker, such as Celery, see [Task mode with Celery](#task-mode-with-celery). Task mode works as follows:

1. A save records the changed object in the `PendingChange` table, in the same transaction. A rolled-back save leaves nothing behind. A committed one survives restarts and outages.
2. A task writes pending changes in batches.
3. When a write fails, the rows stay, the error is recorded and the write is retried with backoff. The delay starts at 5 seconds and doubles each time, up to an hour.
4. A row is only removed if its object didn't change while it was being written.

`python manage.py sift flush` writes pending changes immediately. Add `--include-waiting` to also write changes that are waiting for a retry. Running it from cron is a good safety net, especially with a task backend that can't schedule tasks for later.

These keys of `SEARCH_INDEXING` also apply to task mode:

| Key | Default | Meaning |
|---|---|---|
| `task_backend` | Django's default | The task backend to enqueue on |
| `queue_name` | the task backend's default | The queue to use |
| `schedule` | not set | The dotted path of a function `fn(using)` that is called after a commit instead of enqueueing a Django task. `None` leaves the pending changes to `sift flush`. |

The admin lists each index's pending changes and failures, with their errors. It also has a **Retry now** action.

## Task mode with Celery

[Task mode](#task-mode) records changes in the same transaction as the save, so none are lost. Set `schedule` to a function that queues a Celery task, and have the task call `flush_outbox()`:

```python title="settings.py"
SEARCH_INDEXING = {"mode": "task", "schedule": "myproject.search.schedule_flush"}
```

```python title="myproject/search.py"
from celery import shared_task

from django_sift.indexing import flush_outbox


@shared_task
def flush_search_outbox(using: str) -> None:
    flush_outbox(using=using)


def schedule_flush(using: str) -> None:
    flush_search_outbox.apply_async(args=[using], countdown=1)
```

The function is called after every commit that records changes, with the alias of the database they were written to. The `countdown` lets a burst of saves be written together. A change whose write failed waits for the next flush, so also run `flush_search_outbox` periodically, for example every minute with Celery beat. `flush_outbox(include_waiting=True)` also retries changes that are still backing off.

With a `schedule` function, django-sift doesn't need Django's tasks framework.

## Task mode with cron only

With `"schedule": None`, nothing is queued after a commit. Changes wait in the outbox until `sift flush` runs, for example every minute from cron:

```
* * * * * cd /srv/site && python manage.py sift flush
```

## Changes Django doesn't signal

`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL don't send signals, so django-sift doesn't see them. Re-index those objects yourself:

```python
from python_sift import indexing

indexing.refresh(ArticleIndex, [str(pk) for pk in changed_ids])
```

[`refresh()`](../guides/writing-documents.md#writing-documents) reads the objects again through the index's queryset. Objects that no longer belong in it, such as unpublished articles, are removed from the index. `indexing.update()` with a queryset would only add or replace documents.

## Pausing automatic updates

A bulk import or a data migration can save thousands of objects, and each save records a change. To index the objects once at the end instead, pause automatic updates with `indexing.paused()`:

```python
from django.utils import timezone

from django_sift import indexing

started = timezone.now()
with indexing.paused():
    import_listings(csv_file)  # creates and saves Listing objects

indexing.update(
    ListingIndex,
    ListingIndex.get_queryset().filter(updated_at__gte=started),
    batch_size=1000,
    progress=lambda count: print(f"indexed {count} more"),
)
```

`update()` reads the queryset in chunks of `batch_size`. See [Indexing many objects](#indexing-many-objects).

Inside the block, saves, deletes and many-to-many changes aren't recorded, whatever the mode. In task mode nothing goes to the outbox. Changes recorded before the block are written as usual, and tracking resumes when the block ends.

To pause only some indexes, pass their classes. The other indexes keep following changes:

```python
with indexing.paused(ListingIndex, HostIndex):
    ...
```

The pause holds in the thread or async task that entered it, and in code that task calls through `sync_to_async`. Other requests and workers keep updating the index while it lasts. Pauses can be nested.

`update()` only adds or replaces documents. If the import also deleted or unpublished objects, pass their ids to `refresh()`, which removes the documents of objects that are gone or no longer in the queryset:

```python
indexing.refresh(ListingIndex, [str(pk) for pk in changed_ids], batch_size=1000)
```

When too much changed to list, index the whole index from the command line instead:

```bash
python manage.py sift update --index rentals.listing --batch-size 1000
python manage.py sift rebuild --index rentals.listing --batch-size 1000
```

`sift update` adds or replaces every document. `sift rebuild` also drops the documents of objects that are gone. See [Management commands](../reference/django/management-commands.md#update).

## Indexing many objects

`indexing.update()` and `indexing.rebuild()` work through their objects in batches of `batch_size`, 500 by default. For each batch they prepare the documents and write them, then move on to the next.

When you pass a queryset, it is read with `QuerySet.iterator(chunk_size=batch_size)`. Only one batch of rows is in memory at a time, so indexing 100,000 articles doesn't load 100,000 model instances. The queryset's `prefetch_related()` still works, with one prefetch query per batch:

```python
from django_sift import indexing

articles = Article.objects.filter(published=True).prefetch_related("topics")
indexing.update(
    ArticleIndex,
    articles,
    batch_size=2000,
    progress=lambda count: print(f"indexed {count} more"),
)
```

A queryset that has already been evaluated, for example by `list(articles)`, is indexed from its cached rows instead. The same applies to a list of objects. On PostgreSQL, `iterator()` uses a server-side cursor. If you connect through a pooler in transaction mode, such as PgBouncer, see Django's notes on `DISABLE_SERVER_SIDE_CURSORS`.

Without objects, `update()` and `rebuild()` read the index's whole `get_queryset()` the same way. That's what `manage.py sift update` and `sift rebuild` do, and their `--batch-size` option sets the batch size.

A larger batch means fewer queries and fewer requests to the engine, but more memory per batch. A few thousand is a good size for most models. Lower it when each document is large or when preparing an object reads a lot of related data.

The streaming comes from `ModelIndex.iterate_objects()`, the hook described in [Writing documents](../guides/writing-documents.md#indexing-many-objects).

## Rebuilding

Rebuild from the command line:

```bash
python manage.py sift rebuild
python manage.py sift rebuild --index blog.article --backend default
```

You can also rebuild from the admin. The index page runs the rebuild as a job, with progress and history. It runs in the background when Django's tasks framework is available.

A rebuild swaps the new documents in atomically. See [Rebuilding an index](../guides/writing-documents.md#rebuilding-an-index).

## See also

- [Writing documents](../guides/writing-documents.md)
- [`SEARCH_INDEXING`](../reference/django/settings.md#search_indexing)
- [Management commands](../reference/django/management-commands.md)
- [Testing in Django](testing.md)
