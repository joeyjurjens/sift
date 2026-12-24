---
title: Management commands
description: The sift management command, its actions and options, and the commands of the other packages.
---

django-sift adds one management command, `sift`. It sets up index storage, indexes documents, and checks searches.

```bash
python manage.py sift ACTION [--index NAME] [--backend ALIAS]
```

## Options for every action

| Option | Meaning |
|---|---|
| `--index NAME` | Only act on this index. Can be repeated. By default, the action covers every registered index. |
| `--backend ALIAS` | Only act on this backend alias. Can be repeated. By default, each index is handled on every backend it uses. |

## Actions

| Action | Does |
|---|---|
| [`status`](#status) | Lists each index, its backends and their document counts. |
| [`setup`](#setup) | Creates the storage each index needs. |
| [`update`](#update) | Indexes every document. |
| [`rebuild`](#rebuild) | Replaces every document. |
| [`clear`](#clear) | Removes every document. |
| [`flush`](#flush) | Writes task mode's pending changes now. |
| [`check`](#check) | Checks that each backend would accept the project's searches. |
| [`relevance`](#relevance) | Runs relevance cases against indexed documents. |
| [`popularity`](#popularity) | Refreshes the popularity of documents from what visitors clicked and bought. |

### `relevance`

Select one index and one backend. The command reads [JSON relevance cases](../../guides/testing-relevance.md#keep-cases-in-a-json-file) and runs the queries against existing data. It prints a report and exits non-zero if any case fails. Use `--language nl` for a language or `--partition acme` for a separate catalog. Both options apply to both sides of a comparison.

```bash
python manage.py sift relevance cases.json --index news.article --backend default
```

Use `--profile NAME` to test a specific search profile. To check for regressions instead, add `--baseline-backend ALIAS`, `--baseline-profile NAME` or both. Unspecified baseline options use the candidate's settings. In comparison mode, a case that fails equally on both sides does not cause a non-zero exit. Use the same documents and ids on both backends.

```bash
python manage.py sift relevance cases.json --index news.article --backend default --profile experimental --baseline-profile main
```

If you rebuild the same index in place, save a [baseline](../../guides/testing-relevance.md#save-a-baseline) first:

```bash
python manage.py sift relevance cases.json --index news.article --save-report before.json
# After rebuilding:
python manage.py sift relevance cases.json --index news.article --baseline-file before.json --save-report after.json
```

`--save-report` creates a new file with the candidate rankings even when the checks fail. It won't overwrite a file. `--baseline-file` replaces the live baseline options. The command checks the case names, queries and cutoffs before searching, then judges both rankings with the current expectations.

### `popularity`

Works out the popularity of the documents of every index with a [`PopularityField`](../../django/popularity.md), and writes the documents whose score changed. It needs the [analytics app](../../django/analytics.md) in `INSTALLED_APPS`, and says so when it isn't. Run it after adding a `PopularityField` and rebuilding the index. After that, `prune_search_analytics` does the same each day.

```bash
python manage.py sift popularity --index shop.product
```

It prints the number of documents it wrote for each index. It exits with a non-zero status if an index failed, after trying the others. `--index` limits it to the indexes named, and one without a `PopularityField` is an error. It takes no `--backend`, because an index's backends share its scores.

### `status`

Lists each index, the backends it uses, and the number of documents on each.

### `setup`

Creates the storage each index needs, such as tables, mappings and index settings. Running it again is safe. Where the engine allows it, `setup` applies new and changed fields to existing storage. Where it doesn't, it raises `ConfigurationError` and says to rebuild.

### `update`

Applies the index's settings, as `setup` does, then indexes every document. Documents that are already in the index are overwritten.

| Option | Meaning |
|---|---|
| `--batch-size N` | How many documents to prepare and write per batch. Default: `500`. |

### `rebuild`

Replaces every document in the index. Backends with atomic rebuilds keep serving the old documents until the new set is complete, then swap it in.

| Option | Meaning |
|---|---|
| `--batch-size N` | How many documents to prepare and write per batch. Default: `500`. |
| `--force` | Discard a rebuild that is still marked as running because it was interrupted. Without it, `rebuild` refuses to start while another rebuild is marked as running. |

### `clear`

Removes every document from the index.

### `flush`

Writes the changes that task mode has queued, straight away. You can run it from cron, for example.

| Option | Meaning |
|---|---|
| `--include-waiting` | Also retry changes that are waiting after a failed attempt. |

### `check`

Checks that each backend would accept the searches the project runs, without sending any of them. Exits with a non-zero status if it finds errors. See [Testing your search](../../django/testing.md#check-every-search-the-project-runs).

| Option | Meaning |
|---|---|
| `--like BACKEND` | Check every backend as if it were this engine, given as a backend's dotted path. |
| `--strict` | Also fail on warnings. |

## `prune_search_analytics`

With the [analytics app](../../django/analytics.md) installed, `python manage.py prune_search_analytics` removes the recorded searches, clicks, conversions and search pairs of days older than `SEARCH_ANALYTICS["retention_days"]`. It then refreshes the [popularity](../../django/popularity.md) of documents in indexes with a `PopularityField`, like `sift popularity`. Run it daily. See [Retention](../../django/analytics.md#retention).

## Examples

```bash
python manage.py sift rebuild --index blog.article
python manage.py sift setup --backend site
python manage.py sift check --like python_sift.backends.meilisearch.MeilisearchBackend --strict
```

The search console can also run `setup`, `update`, `rebuild` and `clear`. It runs them as jobs and shows their progress and history.

## Commands of the other packages

| Command | Package | Does |
|---|---|---|
| `sift_modelsearch_export MODEL` | django-sift-modelsearch | Prints the index that sift builds from a model's `search_fields`, as Python code. `MODEL` is an app label and model name, such as `wagtailcore.Page`. |
| `update_index`, `rebuild_modelsearch_index` | Wagtail, django-modelsearch | When sift is the modelsearch backend, these commands rebuild through sift. |

## See also

- [Automatic updates](../../django/automatic-updates.md)
- [Testing your search](../../guides/testing.md)
