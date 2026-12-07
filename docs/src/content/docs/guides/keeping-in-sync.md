---
title: Keeping indexes in sync
description: Write documents to an index, rebuild it without downtime, and have Django update it when models change.
---

This page covers how documents get into an index and stay current. In any Python project, you write documents with `python_sift.indexing`. In Django, model indexes are also updated automatically when objects are saved or deleted.

## Writing documents

`python_sift.indexing` writes to every backend in the index's `Meta.backends`. To write to specific backends only, pass their aliases with `using=`.

```python
from python_sift import indexing

indexing.setup(EventIndex)  # create storage (safe to call again)
indexing.update(EventIndex)  # add or replace everything from get_documents()
indexing.update(EventIndex, changed_events)  # add or replace these objects
indexing.refresh(EventIndex, ["12", "13"])  # re-read these ids from the source
indexing.rebuild(EventIndex)  # replace everything, atomically
indexing.delete(EventIndex, ["12", "13"])  # delete by document id
indexing.clear(EventIndex)  # delete every document
```

`update()` and `rebuild()` work in batches of `batch_size` objects, 500 by default. They call the `progress` callback with the size of each batch.

`refresh()` takes document ids and loads their objects with the index's `load_objects()`. It upserts the objects it gets back and deletes the documents of the ids it doesn't. Use it when you know which objects changed but not whether they still exist, as in a [background worker](#background-workers). The index can also be given by its registered name, such as `indexing.refresh("events", ids)`.

The first write to an index sets up its storage on each backend, once per process. Later writes don't apply changed settings. Run `setup()` or `rebuild()` for that.

Each function has an async version: `asetup()`, `aupdate()`, `arefresh()`, `arebuild()`, `adelete()` and `aclear()`.

## When writes become visible

On some engines, a document isn't searchable at the moment the write returns:

| Backend | Visible |
|---|---|
| Memory, PostgreSQL, SQLite, Typesense | When the write returns |
| Elasticsearch, OpenSearch | After the next refresh, normally within a second |
| Solr | After a commit, within `commit_within` (1 second by default) |
| Meilisearch | When its indexing task finishes |

Each write returns a list of `WriteResult` objects. Call `.wait()` on them to block until the documents are searchable. Tests often need this:

```python
for result in indexing.update(EventIndex, [event]):
    result.wait()
```

In async code, `await` the results instead.

## Rebuilding an index

A rebuild reads every document again and swaps the new set in at once. Searches keep using the old documents until the new set is complete. Every built-in backend does the swap atomically:

| Backend | How the swap works |
|---|---|
| Elasticsearch, OpenSearch, Typesense, Solr | A new index or collection behind an alias. The alias moves when the new one is full. |
| Meilisearch | A new index, swapped with the old one |
| PostgreSQL, SQLite | New rows under a staging name, renamed in one transaction |

If preparing or writing documents fails, the new documents are discarded and the old ones stay.

Writes during a rebuild aren't lost. Updates and deletes from any process also go to the new documents. One narrow case remains. If a document is saved while the rebuild is writing the batch that contains it, the index can keep the batch's older copy. The next save of that document fixes it.

Only one rebuild of an index can run at a time. A second rebuild raises `RebuildRunning`. A rebuild that was killed leaves its marker behind. `indexing.rebuild(..., force=True)` or `sift rebuild --force` discards it.

In Django, rebuild from the command line:

```bash
python manage.py sift rebuild
python manage.py sift rebuild --index blog.article --backend default
```

You can also rebuild from the admin. The index page runs the rebuild as a job, with progress and history. It runs in the background when Django's tasks framework is available.

## Automatic updates in Django

Model indexes update themselves. When you save or delete an object, its document follows:

```python
article.title = "Climate policy, explained"
article.save()  # ArticleIndex is updated after the transaction commits
```

django-sift reacts to these changes:

- saves and deletes of `Meta.model` objects,
- saves and deletes of models in `Meta.related`, which re-index the documents that include them,
- many-to-many changes.

A many-to-many change, such as `article.topics.add(topic)`, re-indexes the objects at both ends of the link, the article and the topic. It also re-indexes documents whose `Meta.related` path goes through that relation. Other articles of the topic aren't re-indexed, because their documents didn't change. If an index reads a many-to-many relation further away, declare the path to it in `Meta.related`, such as `{Topic: "article__topics"}` on an author index. Many-to-many changes that no index reads cost nothing.

Before writing a changed object, django-sift reads it again through `get_queryset()`. If the object no longer belongs in the index, because it was deleted or unpublished, its document is removed.

### Choosing when changes are written

The `SEARCH_INDEXING` setting controls when changes are written:

```python
# settings.py
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}  # the defaults
```

| Mode | What happens | Use it when |
|---|---|---|
| `"on_commit"` | Changes are written in one batch after the transaction commits. | This suits most sites. A rolled-back save changes nothing. |
| `"task"` | Changes go to an outbox table in the same transaction. A Django task writes them and retries on failure. | The index must never miss a change, even across crashes and search outages. |
| `"inline"` | Changes are written immediately, during `save()`. | Tests, and scripts that search right after saving. |
| `"off"` | Nothing is written. | You index by hand. |

In `on_commit` and `inline` mode, a search outage never breaks a save. The error is logged, and the change is missing from the index until the object is written again. If that isn't acceptable, use `task` mode.

### Batching bursts of changes

Saving many objects one by one, as an import or a loop does, would send one write per save. `batch_window` groups these writes. The first change is written at once and opens a window of `batch_window` seconds, 0.5 by default. Changes made during the window are written together when it ends. A loop of 1,000 saves becomes a handful of writes. Set `batch_window` to `0` to write every change on its own.

Batching applies to `on_commit` and `inline` mode. A timer thread writes each batch. A management command waits for pending batches before it exits.

### Task mode

By default, task mode runs on Django's tasks framework, which is in Django 6 and later and in the `django-tasks` backport for earlier versions. To use another worker, such as Celery, see [Background workers](#background-workers). Task mode works as follows:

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

### Changes Django doesn't signal

`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL don't send signals, so django-sift doesn't see them. Re-index those objects yourself:

```python
from python_sift import indexing

indexing.refresh(ArticleIndex, [str(pk) for pk in changed_ids])
```

`refresh()` reads the objects again through the index's queryset. Objects that no longer belong in it, such as unpublished articles, are removed from the index. `indexing.update()` with a queryset would only add or replace documents.

## Background workers

A write to the search engine during a request makes the request wait, and an engine outage can fail it. A background worker can do the writing instead. Queue the ids of the objects that changed, and have the worker call `indexing.refresh()`. It loads the objects with the index's `load_objects()`, writes the ones it finds and removes the others. A plain `Index` needs a `load_objects()` method for this. `ModelIndex` has one.

Task queues pass arguments as plain values, so pass the index's registered name rather than the class. The worker process must import the module that registers the index.

### Celery

```python
from celery import shared_task

from python_sift import indexing


@shared_task(autoretry_for=(Exception,), retry_backoff=True)
def refresh_documents(index_name: str, ids: list[str]) -> None:
    indexing.refresh(index_name, ids)


# After saving an article:
refresh_documents.delay("articles", [str(article.id)])
```

### RQ

RQ can enqueue `indexing.refresh` itself:

```python
from redis import Redis
from rq import Queue

from python_sift import indexing

queue = Queue(connection=Redis())
queue.enqueue(indexing.refresh, "articles", [str(article.id)])
```

### FastAPI

FastAPI's `BackgroundTasks` run in the same process after the response is sent. A change is lost if the process stops first, so use a task queue where every change must reach the index.

```python
from fastapi import BackgroundTasks, FastAPI

from python_sift import indexing

app = FastAPI()


@app.put("/articles/{article_id}")
async def save_article(article_id: int, background_tasks: BackgroundTasks):
    ...  # save the article
    background_tasks.add_task(indexing.arefresh, ArticleIndex, [str(article_id)])
```

### Django with Celery

In Django, [task mode](#task-mode) records changes in the same transaction as the save, so none are lost. Set `schedule` to a function that queues a Celery task, and have the task call `flush_outbox()`:

```python
# settings.py
SEARCH_INDEXING = {"mode": "task", "schedule": "myproject.search.schedule_flush"}
```

```python
# myproject/search.py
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

### Django with cron only

With `"schedule": None`, nothing is queued after a commit. Changes wait in the outbox until `sift flush` runs, for example every minute from cron:

```
* * * * * cd /srv/site && python manage.py sift flush
```

## See also

- [Management commands](../reference/management-commands.md)
- [Testing your search](testing.md)
