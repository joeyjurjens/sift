---
title: Writing documents
description: Write documents to an index, wait for writes to become visible, rebuild without downtime, and write from a background worker.
---

This page covers how documents get into an index and stay current. You write documents with the functions in `python_sift.indexing`. In Django, model indexes are also updated when objects are saved or deleted. See [Automatic updates](../django/automatic-updates.md).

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

### Refreshing unchanged objects

`indexing.refresh(index, ids, unchanged=True)` is for objects that nobody edited, whose documents get other values all the same. A popularity score is one. It writes whole documents, with these differences from a plain `refresh()`:

- Vectors that sift made are read back from the index when their text is the same, so nothing is embedded again. This holds for vector fields with `embed_from`. Text from a `prepare_<vector>()` hook is embedded again for each document, so use `embed_from` where you can. Fields that the engine embeds itself are the engine's: see [Vectors](vectors.md). A rebuild embeds everything.
- If an object changes while its document is written, the document is written once more. A refresh never leaves an older document in place of a newer one.
- As in a plain `refresh()`, the documents of ids that no longer load are deleted.

`arefresh()` takes the same argument.

## Indexing many objects

`update()` and `rebuild()` don't need all objects in memory. They take any iterable, prepare `batch_size` objects at a time, and write each batch before reading the next. A generator therefore streams:

```python
import csv

from python_sift import indexing


def events_from(path):
    with open(path, newline="") as file:
        yield from csv.DictReader(file)


indexing.update(
    EventIndex,
    events_from("events.csv"),
    batch_size=2000,
    progress=lambda count: print(f"indexed {count} more"),
)
```

Some sources load everything when they are iterated, such as a query object that caches its rows. The index's `iterate_objects()` class method decides how the objects are read. By default it iterates them as they are. Override it to read such a source in chunks of `batch_size`:

```python
import python_sift as sift


class EventIndex(sift.Index):
    title = sift.TextField()

    @classmethod
    def iterate_objects(cls, objs, *, batch_size):
        if isinstance(objs, EventQuery):
            return objs.stream(page_size=batch_size)
        return super().iterate_objects(objs, batch_size=batch_size)
```

`update()` and `rebuild()` also read `get_documents()` through it when you pass no objects. In Django, model indexes already stream querysets this way. See [Indexing many objects in Django](../django/automatic-updates.md#indexing-many-objects).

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

In Django, `manage.py sift rebuild` and the search console run rebuilds. See [Model indexes](../django/model-indexes.md#applying-changes-to-an-index).

## Background workers

A write to the search engine during a request makes the request wait, and an engine outage can fail it. A background worker can do the writing instead. Queue the ids of the objects that changed, and have the worker call `indexing.refresh()`. It loads the objects with the index's `load_objects()`, writes the ones it finds and removes the others. An `Index` needs a `load_objects(ids)` class method for this, which returns the objects that still exist. Django's `ModelIndex` has one.

Task queues pass arguments as plain values, so pass the index's registered name rather than the class. The worker process must import the module that registers the index.

### Celery

```python title="tasks.py"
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

## See also

- [Automatic updates in Django](../django/automatic-updates.md)
- [Testing your search](testing.md)
- [Index reference](../reference/indexes.md#indexing-functions)
