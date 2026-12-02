# Keeping model indexes in sync

django-sift updates [model indexes](models.md) whenever their data changes:

- saves and deletes of `Meta.model` objects;
- saves and deletes of models in `Meta.related`, which re-index the documents that include them;
- many-to-many changes.

For the indexing API itself (`update`, `rebuild`, `delete`, when writes become visible), see [Keeping indexes up to date](../indexing.md).

- [Modes](#modes)
- [Bursts are coalesced](#bursts-are-coalesced-batch_window)
- [Task mode: an outbox with retries](#task-mode-an-outbox-with-retries)
- [Management commands](#management-commands)
- [What syncing can't see](#what-syncing-cant-see)

## Modes

`SEARCH_INDEXING` sets how and when changes are written:

```python
SEARCH_INDEXING = {"mode": "on_commit", "batch_window": 0.5}  # the defaults
```

| Mode | What happens | Use it when |
|---|---|---|
| `"on_commit"` (default) | After the transaction commits, with all of its changes written in one batch | Most sites. Search never gets ahead of the database: a rolled-back save changes nothing. |
| `"task"` | Changes go to an outbox table in the same transaction, and a Django task syncs them with retries | The index must never miss a change, even across crashes and search outages. Needs `django.tasks` (Django 6+) or the `django-tasks` backport. |
| `"inline"` | Immediately, during the save | Tests, or scripts that search right after saving |
| `"off"` | Nothing | You index by hand |

Whichever mode you use:

- **Changes are re-read** through `get_queryset()` before writing. An object that no longer belongs (deleted, unpublished, filtered out) is removed from the index.
- **A search outage never breaks a save.** In `on_commit` and `inline` mode, the error is logged and that change is missing from the index until the next update. Use `task` mode if that's not acceptable.

## Bursts are coalesced (`batch_window`)

Saving objects one at a time, in an import, a loop or an N+1 save, would otherwise send one write per save. With `batch_window` (seconds, default `0.5`), the first change is written at once and opens a window. Changes during the window are written together when it ends.

So a single save is still indexed right away. A loop of 1,000 saves becomes one write plus one batch per half second, and saving the same object repeatedly within a window is one write. `0` writes every change as it comes.

This applies to the `on_commit` and `inline` modes. The batch is written by a timer thread, which a short-lived process (a management command) waits for before it exits.

## Task mode: an outbox with retries

Changed objects are recorded in the `PendingChange` table **in the same transaction as your save**, so a rolled-back save leaves nothing, and a committed one survives restarts and search outages. A task then syncs the outbox in batches.

- **Retries.** A failed sync keeps its rows, records the error, and retries with exponential backoff: 5 s, 10 s, 20 s, … up to an hour. The task re-schedules itself where the task backend can defer (`run_after`).
- **No lost updates.** A row is only removed if its object didn't change while it was being synced.
- **Batching.** With a task backend that can defer (a real worker), commits within `batch_window` share one flush.
- **Safety net.** `manage.py sift flush` drains the outbox; add `--include-waiting` to skip the backoff. Run it from cron, especially with task backends that can't defer.
- **Admin.** The admin shows each index's backlog and failures, and lists pending changes with their errors and a "Retry now" action.

Optional `SEARCH_INDEXING` keys for task mode:
- `"task_backend"`: the Django task backend to enqueue on;
- `"queue_name"`: the queue.

## Management commands

```
manage.py sift status    # each index, its backends and document counts
manage.py sift setup     # create tables, mappings and settings (idempotent)
manage.py sift update    # index everything, overwriting existing documents
manage.py sift rebuild   # replace everything, swapped in atomically
manage.py sift clear     # remove all documents
manage.py sift flush     # sync task mode's pending changes now
manage.py sift prune     # remove old search analytics rows
```

Each takes `--index NAME` and `--backend ALIAS`, both repeatable. `update` and `rebuild` also take `--batch-size`.

The admin's index pages run the same actions as jobs, with progress and history; see [Admin](admin.md).

## What syncing can't see

`QuerySet.update()`, `bulk_create()`, `bulk_update()` and raw SQL send no Django signals, so django-sift can't notice them. Re-index those objects yourself:

```python
from sift import indexing

indexing.update(ArticleIndex, Article.objects.filter(pk__in=changed_ids))
```
