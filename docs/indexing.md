# Keeping indexes up to date

`sift.indexing` writes documents to the backends an index lives on. That's all an index needs, in any project.

**With Django,** [model indexes stay in sync by themselves](django/syncing.md) when objects are saved or deleted, and `manage.py sift` runs the actions below from the command line.

`sift.indexing` writes documents to every backend an index lives on (`Meta.backends`), or to the aliases you pass with `using=`:

```python
from sift import indexing

indexing.update(PlaceIndex)  # everything from get_documents()
indexing.update(PlaceIndex, changed_places)  # add or replace these
indexing.rebuild(PlaceIndex)  # replace everything at once
indexing.delete(PlaceIndex, ["12", "13"])  # by document id
indexing.clear(PlaceIndex)  # remove all documents
```

Each has an async twin for async code: `asetup`, `aupdate`, `arebuild`, `adelete` and `aclear` (`await indexing.aupdate(PlaceIndex, changed_places)`). They await the backends' async clients where an engine has one, and prepare documents in a worker thread, since `get_documents()` may read a database.

- **Batches.** `update` and `rebuild` prepare and write in batches of `batch_size` (default 500). `progress=` is called after each batch.
- **Atomic rebuilds.** `rebuild` builds the new documents alongside the old ones and swaps them in at once, so searches never see a half-built index. Every current backend supports this (`Feature.INDEXING_ATOMIC_REBUILD`). If preparing or writing fails, the new documents are discarded and the old ones stay. A backend without atomic rebuilds clears the index when the first batch arrives and writes live: if such a rebuild fails after that, the old documents are gone and only the batches written so far remain.
- **One rebuild at a time.** A rebuild of an index that's already being rebuilt is refused with `RebuildRunning`. A rebuild that was interrupted (a killed process) leaves its mark behind; `rebuild(..., force=True)` (`manage.py sift rebuild --force`) discards it and starts over.
- **Writes during a rebuild aren't lost.** While a rebuild runs, every update and delete also goes to the new documents, from any process, so they survive the swap. Each backend marks a running rebuild in its own storage, and other processes notice it within a second (`REBUILD_CHECK_INTERVAL`). One narrow case remains: a document saved while the rebuild is writing that same document's batch can end up with the batch's older copy. The document's next save fixes it.
- **Storage** (tables, mappings, settings) is created on the first write, or explicitly with `backend.setup(index)`. Setup is idempotent.

**When writes become visible.** On some engines a write isn't searchable the moment it returns:

| Backend | Visible |
|---|---|
| Memory, PostgreSQL, SQLite, Typesense | as soon as the write returns |
| Elasticsearch, OpenSearch | after the next refresh, normally within a second |
| Meilisearch | when its indexing task finishes |

Each write returns `WriteResult`s; call `.wait()` on them to block until the documents are searchable, as tests do:

```python
for result in indexing.update(PlaceIndex, [place]):
    result.wait()
```

In async code, await them instead (`await result`); bound the wait with `asyncio.timeout()`.

The result cache knows about this, so a search between the write and the refresh can't cache stale results; see [Caching](caching.md).
