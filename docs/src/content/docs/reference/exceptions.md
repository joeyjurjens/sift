---
title: Exceptions
description: The errors sift raises, what each means, and what to do.
---

Every sift error subclasses `sift.SiftError`. They live in `python_sift.exceptions` and are all exported from `python_sift` (and so from `django_sift`).

```python
import python_sift as sift

try:
    results = search.execute()
except sift.UnsupportedFeature as error:
    error.feature, error.backend, error.hint
```

| Exception | Raised when | What to do |
|---|---|---|
| `UnsupportedFeature` | The backend can't do what the search asks. Raised before anything is sent. `feature`, `backend` and `hint` say what and why; `like` names the engine a `behave_like` backend imitates when the refusal is that engine's. | Drop the feature for that backend, or pick another backend. See [Features per backend](backends/index.md). |
| `FieldError` | An unknown field, a field used for something it isn't declared for (`sortable`, `facetable`, …), or an unknown lookup | Fix the name, or add the flag to the field |
| `DocumentError` | A document can't be built, such as `None` for a non-null field | Return a value, or declare the field `null=True` |
| `ConfigurationError` | Something declared or configured can't work: an index, field options, value groups. Also raised by `setup` when storage can't change in place. | Read the message: it says what to change, or to rebuild |
| `InvalidBackend` | An alias isn't configured, or its `BACKEND` can't be imported. A `ConfigurationError`. | Check `SEARCH_BACKENDS` |
| `RegistryError` | Two indexes claim the same name, or an abstract index is registered | Rename, or use `python_sift.registry.replace()` |
| `InvalidSearch` | A search combines things that can't run together, such as `order_by()` on a hybrid search, or cursors on a `MultiSearch`. Raised as the search is built. Also raised when a search must pick a partition or a dimension key and didn't. | Remove one of them, or pick: `.partition(...)`, `.for_keys(...)`; the message says which |
| `InvalidCursor` | A cursor that's malformed, forged, from another sort, or past its snapshot's lifetime | Start again from the first page. Django views answer 404. |
| `InvalidRule` | A synonym rule that can't be read | Fix the rule; the message quotes it |
| `InvalidParams` | `SearchParams.parse(..., strict=True)` found invalid parameters. `errors` maps names to `ParamError`s. | Answer 400 |
| `ParamError` | One parameter's invalid value, with a `code` and a user-facing message | Show it, or translate it with `message` and `params` |
| `BackendError` | The engine refused a request or failed to carry it out. The message says what the engine reported. | Read the engine's message |
| `RebuildRunning` | A rebuild of the index is already running, or one was interrupted. | Wait, or `rebuild(..., force=True)` / `sift rebuild --force` for an interrupted one |
| `TooManyObjects` | `sift.in_queryset()` on a search engine got more objects than `SEARCH_QUERYSET_LIMIT`. `django_sift.orm.TooManyObjects`. | Index what you filter on, or raise the limit |

## Django checks

`python manage.py check` and `python manage.py sift check` report:

| Id | Level | Means |
|---|---|---|
| `django_sift.E101` | Error | A search the project runs would be refused by its backend |
| `django_sift.W101`, `W102` | Warning | An analyzer or a field language the engine ignores, or doesn't stem |

`python manage.py check --deploy` also asks each engine whether it answers.

## Next

- [Features per backend](backends/index.md)
- [Testing your search](../guides/testing.md)
