---
title: Keeping indexes in sync
description: How model changes reach the index, how to rebuild without downtime, and how to write documents yourself.
---

With Django, model indexes update themselves. Save or delete an object and its document follows:

```python
article.title = "Climate policy, explained"
article.save()  # ArticleIndex is updated after the transaction commits
```

django-sift follows:

- saves and deletes of `Meta.model` objects;
- saves and deletes of models in `Meta.related`, which re-index the documents that include them;
- many-to-many changes.

Each changed object is read again through `get_queryset()` before it's written. An object that no longer belongs (deleted, unpublished) is removed from the index.

## Choose when changes are written

```python
# settings.py
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}  # the defaults
```

| Mode | What happens | Use it when |
|---|---|---|
| `"on_commit"` | Changes are written after the transaction commits, all in one batch | Most sites. A rolled-back save changes nothing. |
| `"task"` | Changes go to an outbox table in the same transaction, and a Django task writes them, with retries | The index must never miss a change, even across crashes and search outages |
| `"inline"` | Immediately, during `save()` | Tests, and scripts that search right after saving |
| `"off"` | Nothing | You index by hand |

In `on_commit` and `inline` mode, a search outage never breaks a save. The error is logged, and that change is missing from the index until the object is written again. Use `task` mode if that isn't acceptable.

### Bursts are written together

Saving objects one by one (an import, a loop) would send one write per save. With `batch_window` (seconds, default `0.5`), the first change is written at once and opens a window. Changes during the window are written together when it ends. A loop of 1,000 saves becomes a handful of writes. `0` writes every change on its own.

This applies to `on_commit` and `inline` mode. A timer thread writes the batch; a management command waits for it before exiting.

### Task mode: an outbox with retries

Task mode needs Django's tasks framework (Django 6+, or the `django-tasks` backport).

1. A save records the changed object in the `PendingChange` table, in the same transaction. A rolled-back save leaves nothing behind; a committed one survives restarts and outages.
2. A task writes pending changes in batches.
3. A failed write keeps its rows, records the error and retries with backoff: 5 seconds, 10, 20, and so on, up to an hour.
4. A row is only removed if its object didn't change while it was being written.

`python manage.py sift flush` writes pending changes now. Add `--include-waiting` to skip the backoff. Run it from cron as a safety net, especially with a task backend that can't schedule tasks for later.

| Key | Default | Meaning |
|---|---|---|
| `task_backend` | Django's default | The task backend to enqueue on |
| `queue_name` | the backend's default | The queue |

The admin lists each index's pending changes, failures with their errors, and a **Retry now** action.

## What syncing can't see

`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL send no signals. Re-index those objects yourself:

```python
from python_sift import indexing

indexing.update(ArticleIndex, Article.objects.filter(pk__in=changed_ids))
```

## Rebuild an index

```bash
python manage.py sift rebuild
python manage.py sift rebuild --index blog.article --backend default
```

A rebuild re-reads every document and swaps the new set in at once. Searches keep using the old documents until the new ones are complete. Every current backend does this atomically:

| Backend | How the swap works |
|---|---|
| Elasticsearch, OpenSearch, Typesense, Solr | A new index or collection behind an alias. The alias moves when it's full. |
| Meilisearch | A new index, swapped with the old one |
| PostgreSQL, SQLite | New rows under a staging name, renamed in one transaction |

What else to know:

- **Failure keeps the old documents.** If preparing or writing fails, the new documents are discarded.
- **Writes during a rebuild aren't lost.** Updates and deletes from any process also go to the new documents. One narrow case remains: a document saved while the rebuild writes that same document's batch can keep the batch's older copy. Its next save fixes it.
- **One rebuild at a time.** A second rebuild of the same index raises `RebuildRunning`. A rebuild that was killed leaves its marker; `sift rebuild --force` discards it.

You can also rebuild from the admin. The index page runs it as a job with progress and history, in the background when Django's tasks framework is available.

## Write documents yourself

`python_sift.indexing` writes to every backend in `Meta.backends`, or to the aliases you pass with `using=`. Use it for plain indexes, scripts, and changes syncing can't see:

```python
from python_sift import indexing

indexing.setup(EventIndex)  # create storage; idempotent
indexing.update(EventIndex)  # everything from get_documents()
indexing.update(EventIndex, changed_events)  # add or replace these
indexing.rebuild(EventIndex)  # replace everything, atomically
indexing.delete(EventIndex, ["12", "13"])  # by document id
indexing.clear(EventIndex)  # remove every document
```

`update` and `rebuild` work in batches of `batch_size` (500), and call `progress` after each batch. Each function has an async twin: `asetup`, `aupdate`, `arebuild`, `adelete` and `aclear`.

## When writes become visible

On some engines a write isn't searchable the moment it returns:

| Backend | Visible |
|---|---|
| Memory, PostgreSQL, SQLite, Typesense | When the write returns |
| Elasticsearch, OpenSearch | After the next refresh, normally within a second |
| Solr | After a commit, within `commit_within` (1 second) |
| Meilisearch | When its indexing task finishes |

Each write returns `WriteResult`s. Call `.wait()` to block until the documents are searchable, which tests often need:

```python
for result in indexing.update(EventIndex, [event]):
    result.wait()
```

In async code, `await` the results instead.

## Next

- [Management commands](../reference/management-commands.md)
- [Testing your search](testing.md)
- [Caching results](caching.md)
