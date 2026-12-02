# Admin

Run `manage.py migrate` once. The Django admin then gets a **Sift** section:

| Page | For |
|---|---|
| **Search indexes** | every registered index: backends, document counts, errors, last job, outbox backlog |
| an index's page | three tabs. **Overview**: backends, what each supports, **Set up / Update / Rebuild / Clear**, recent jobs. **Fields**: [every field, edited on one page](#managing-fields). **Try a search**: the sandbox, and **Analyze text** (the tokens a field's analysis makes of some text, on backends that can show it) |
| **Index jobs** | the history of every run: status, documents written, duration, errors, who started it |
| **Pending index changes** | task mode's outbox: changes waiting to sync, failures with their errors, "Retry now" |
| **Synonym rules**, **Stopword lists**, **Curations** | [relevance tuning](../relevance.md) |
| **Search queries** | [search analytics](#search-analytics), when enabled |

## Index pages

The index list and each index's page show:

- **Search indexes** lists every registered index with its backends, document counts, backend errors and last job.
- **An index's page** has three tabs:
  - **Overview**: its fields and what each is used for; per backend, what it supports and **Set up / Update / Rebuild / Clear** buttons; the recent jobs
  - **Fields**: the [field editor](#managing-fields)
  - **Try a search**: run text, filters (`field__lookup=value` lines, typed per field), facets and sorting, and see hits, scores, facet counts, timing, the engine request and the raw response
- On every tab, a banner says when field changes wait for a rebuild, with a **Rebuild** button per backend, and warnings show where the configuration and the code have drifted apart.
- **Index jobs** is the history of every run: status, documents written (updated during the run), duration, errors and who started it.

Jobs run as Django tasks when the tasks framework is available (Django 6+, or the `django-tasks` backport), so a configured worker runs long rebuilds in the background. Otherwise they run during the request. From code, `django_sift.jobs.start_job(index, alias, "rebuild")` records and runs a job the same way.

## Managing fields

Code defines an index: which objects, which fields, how values are read. An index's **Fields** tab adjusts how fields are used, and adds fields, without changing code. Code stays the default.

**One table, one Save.** Every field, from the code or added, is a row:
- **Searched, Filter, Facet, Sort**: "Default (yes)" keeps what the code says (shown in brackets); "Yes" or "No" overrides it.
- **Label**: the name people see, e.g. a facet's heading.
- **Boost** and **[Language](../indexes.md#labels-and-languages)**, for text fields.
- **In forms** and **Facet size**, for [search forms built from the configuration](forms-and-views.md#forms-from-the-admin). Drag rows to set their order in those forms.
- **Remove**, for added fields; **Advanced**, once a field has settings, for engine options.

**Adding fields from attributes.** Below the table, the attributes the index's [attribute sources](../indexes.md#attributes-fields-added-without-code) have in its first 100 documents are listed with how many documents have each, example values and a guessed type. Tick the ones to add, adjust their name, label and type, and save with the rest: they become filterable facets (text fields: searched), adjustable in the table afterwards.

**When changes apply.** Boosts, labels and which fields are searched apply at once. Other changes, such as an added field, a language, or making a field filterable, change what's stored, so they apply after a rebuild: a banner on the index's page lists them per backend ("size: added", "category: filterable changed") with a **Rebuild** button. Rebuilds and updates, here or with `manage.py sift`, record the configuration they applied.

**Staying in sync with the code.** The index's page warns when:
- the code changed a value a setting overrides ("the code changed facetable from no to yes; this setting still says no"). Keep your value or set it back to Default; saving records the code's current value;
- a setting is for a field the code no longer has;
- an added field no longer fits the code (its source was removed, or a code field took its name). It's left out of the index rather than breaking searches.

Changing fields needs permission to change field settings and added fields; others see the tab read-only. Settings are cached per process and reloaded within a second of a change, in every process.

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

