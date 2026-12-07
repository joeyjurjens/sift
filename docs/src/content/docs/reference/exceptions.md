---
title: Exceptions
description: The exceptions sift raises and the Django checks it reports.
---

Every sift exception subclasses `sift.SiftError`. The exceptions are defined in `python_sift.exceptions` and exported from `python_sift`. `django_sift` exports them too.

```python
import python_sift as sift

try:
    results = search.execute()
except sift.UnsupportedFeature as error:
    print(error.feature, error.backend, error.hint)
```

## Exception reference

### `SiftError`

The base class of every sift exception.

### `UnsupportedFeature`

The backend can't do what the search asks. sift raises it before anything is sent to the engine.

Attributes:

- `feature`: the feature, such as `"ranking.boost"`.
- `backend`: the backend's alias.
- `hint`: what you can do instead.
- `like`: when the backend has [`behave_like`](settings.md#behave_like) set and the refusal comes from the imitated engine, that engine's class name, such as `"MeilisearchBackend"`. Otherwise an empty string.

To fix it, drop the feature from searches on that backend, or use another backend. See [Features per backend](backends/index.md).

### `FieldError`

A search or index refers to an unknown field or lookup, or uses a field for something it isn't declared for. For example, sorting by a field that isn't `sortable`, or faceting on one that isn't `facetable`. Fix the name, or add the flag to the field.

### `DocumentError`

A document can't be built or stored. For example, a field that isn't `null=True` gets `None`, or the engine can't store the document's id. Return a value, declare the field `null=True`, or change the value as the message says.

### `ConfigurationError`

Something declared or configured can't work, such as an index, a field's options, search parameters or value groups. `setup` also raises it when existing storage can't be changed in place. The message says what to change, or that the index needs a rebuild.

### `InvalidBackend`

A backend alias isn't configured, or its `BACKEND` can't be imported. Check `SEARCH_BACKENDS`. A subclass of `ConfigurationError`.

### `RegistryError`

Two indexes have the same name, or an abstract index was registered. Rename one of the indexes, or replace the registered one with `python_sift.registry.replace()`.

### `InvalidSearch`

A search combines things that can't run together, such as `order_by()` on a hybrid search, or cursors on a `MultiSearch`. sift raises it while the search is built.

It is also raised when a search must pick a partition or a dimension key and didn't. Pick one with `.partition(...)` or `.for_keys(...)`. The message says which.

A subclass of `ValueError`.

### `InvalidCursor`

A cursor is malformed or forged, was made for another sort order, or has outlived its snapshot. Start again from the first page. Django's search views answer with a 404. A subclass of `ValueError`.

### `InvalidRule`

A synonym rule can't be parsed. The message quotes the rule. A subclass of `ValueError`.

### `InvalidParams`

`SearchParams.parse(..., strict=True)` found invalid parameters. Its `errors` attribute maps each parameter name to a list of `ParamError`. A web view should answer with a 400.

### `ParamError`

One parameter has an invalid value. `str(error)` is a message you can show to users. To translate it, use `message`, which has `%(name)s` placeholders, and fill them from `params`. `code` identifies the kind of error.

### `BackendError`

The engine refused a request, or failed to carry it out. The message includes what the engine reported.

### `RebuildRunning`

A rebuild of the index is already running, or an earlier one was interrupted. Wait for the running rebuild to finish. To discard an interrupted rebuild, pass `force=True` to `rebuild()`, or run `sift rebuild --force`.

### `TooManyObjects`

Django only, in `django_sift.orm`. `sift.in_queryset()` on a search engine got more objects than [`SEARCH_QUERYSET_LIMIT`](settings.md#search_queryset_limit) allows. Index the values you filter on instead, or raise the limit.

## Django checks

`python manage.py check` reports these as Django system checks, tagged `search`. `python manage.py sift check` reports the same checks, except `E000`.

| Id | Level | Meaning |
|---|---|---|
| `django_sift.E000` | Error | A `SEARCH_BACKENDS` entry can't be turned into a backend. |
| `django_sift.E100` | Error | An index uses a backend alias that can't be loaded. |
| `django_sift.E101` | Error | The backend would refuse a search that the project runs. |
| `django_sift.E102` | Error | An index has a vector field, but its backend has no vector search. |
| `django_sift.E103` | Error | An index has a filterable geo point field, but its backend can't filter by distance. |
| `django_sift.E104` | Error | Building an index's searches for checking failed. |
| `django_sift.W101` | Warning | A field has an analyzer, but the backend can't apply analyzers per field. |
| `django_sift.W102` | Warning | A field has a `language`, but the backend doesn't stem words in that language. |

`python manage.py check --deploy` also asks each engine whether it answers. An engine that doesn't answer is reported as `django_sift.W010`. Every built-in backend except the memory backend implements this check. Elasticsearch and OpenSearch ask the cluster for its info, Meilisearch and Typesense ask for their health, Solr asks for its system info, and PostgreSQL and SQLite run `SELECT 1`. Messages leave out user names and passwords, and the SQL backends name their alias rather than their database URL.

## See also

- [Features per backend](backends/index.md)
- [Testing your search](../guides/testing.md)
