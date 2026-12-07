---
title: Management commands
description: The sift management command and its actions.
---

```bash
python manage.py sift ACTION [--index NAME] [--backend ALIAS]
```

`--index` and `--backend` work on every action and can be repeated. Without them, an action covers every registered index on each of its backends.

| Action | Does | Extra options |
|---|---|---|
| `status` | Lists each index, its backends and document counts | |
| `setup` | Creates storage (tables, mappings, settings). Idempotent. Applies new fields in place where the engine can. | |
| `update` | Indexes every document, overwriting existing ones | `--batch-size` (500) |
| `rebuild` | Replaces every document, swapped in atomically | `--batch-size` (500), `--force` to discard an interrupted rebuild |
| `clear` | Removes every document | |
| `flush` | Writes task mode's pending changes now, for example from cron | `--include-waiting` to also retry changes still backing off |
| `prune` | Removes recorded search queries older than `SEARCH_ANALYTICS["retention_days"]` | |
| `check` | Checks that each backend would accept the searches the project runs, without sending any. Exits non-zero on errors. | `--like BACKEND` to check as if every backend were that engine; `--strict` to fail on warnings too |

Examples:

```bash
python manage.py sift rebuild --index blog.article
python manage.py sift setup --backend site
python manage.py sift check --like sift.backends.meilisearch.MeilisearchBackend --strict
```

The search console runs `setup`, `update`, `rebuild` and `clear` as jobs, with progress and history.

## Other packages

| Command | Package | Does |
|---|---|---|
| `sift_modelsearch_export MODEL` | django-sift-modelsearch | Prints the index made from a model's `search_fields` as code, such as `wagtailcore.Page` |
| `update_index`, `rebuild_modelsearch_index` | Wagtail, django-modelsearch | Rebuild through sift when the modelsearch backend is sift's |

## Next

- [Keeping indexes in sync](../guides/keeping-in-sync.md)
- [Testing your search](../guides/testing.md)
