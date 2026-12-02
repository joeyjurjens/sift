# Admin

Run `manage.py migrate` once. The Django admin then gets a **Sift** section:

| Page | For |
|---|---|
| **Search indexes** | every registered index: backends, document counts, errors, last job, outbox backlog |
| an index's page | its fields, what each backend supports, **Set up / Update / Rebuild / Clear**, recent jobs, **Try a search**, and **Analyze text** (the tokens a field's analysis makes of some text, on backends that can show it) |
| **Index jobs** | the history of every run: status, documents written, duration, errors, who started it |
| **Pending index changes** | task mode's outbox: changes waiting to sync, failures with their errors, "Retry now" |
| **Synonym rules**, **Stopword lists**, **Curations** | [relevance tuning](../relevance.md) |
| **Search queries** | [search analytics](#search-analytics), when enabled |

## Index pages

The index list and each index's page show:

- **Search indexes** lists every registered index with its backends, document counts, backend errors and last job.
- **An index's page** shows:
  - its fields, with types, boosts and what each is used for
  - per backend: what it supports, and **Set up / Update / Rebuild / Clear** buttons
  - the recent jobs
  - **Try a search**: run text, filters (`field__lookup=value` lines, typed per field), facets and sorting, and see hits, scores, facet counts, timing, the engine request and the raw response
- **Index jobs** is the history of every run: status, documents written (updated during the run), duration, errors and who started it.

Jobs run as Django tasks when the tasks framework is available (Django 6+, or the `django-tasks` backport), so a configured worker runs long rebuilds in the background. Otherwise they run during the request. From code, `django_sift.jobs.start_job(index, alias, "rebuild")` records and runs a job the same way.

## Permissions

| Permission | Allows |
|---|---|
| `django_sift.view_indexjob` | viewing the index pages and job history |
| `django_sift.add_indexjob` | running set up, update, rebuild and clear |
| `django_sift.use_sandbox` | **Try a search**, which shows every stored field of every document |
| the models' own permissions | editing synonym rules, stopword lists and curations |

Superusers have all of them.

## Search analytics

```python
SEARCH_ANALYTICS = {"enabled": True, "retention_days": 90}
```

With analytics on, the admin's **Search queries** page lists what visitors search for, most searched first, with how often each query found nothing. Filter it to queries that found nothing: those are where a synonym rule or a curation helps most, and each row links to a prefilled one.

- **What's counted:** first pages of text searches from the search, JSON and DRF views. Paging through results counts as one search, and autocomplete keystrokes aren't counted.
- **What's stored:** queries are lowercased, punctuation is removed, and nothing about the visitor is kept.
- **Retention:** `manage.py sift prune` (or the `prune_search_queries` task, e.g. daily) removes queries not searched for `retention_days`.

It's off until enabled, because it writes to the database on each search and search text can be personal.

