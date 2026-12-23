---
title: SearchParams
description: The SearchParams class, parsed parameters and every parameter class in sift.params.
---

This page lists the API of `sift.SearchParams` and the parameter classes in `sift.params`. For explanations and examples, see [Search APIs](../guides/apis.md).

```python
import python_sift as sift


class ArticleSearch(sift.SearchParams):
    q = sift.params.Query()
    section = sift.params.Facet(ArticleIndex.section)
    page = sift.params.Page(size=20)

    class Meta:
        index = ArticleIndex


parsed = ArticleSearch.parse({"q": "climate", "section": ["news", "tech"]})
results = parsed.search().execute()
```

## `SearchParams`

A subclass declares each parameter as a class attribute. The attribute name is the parameter's `name`, unless the parameter is given `name=`. Parameters are inherited from base classes. Two parameters that read the same query key raise `ConfigurationError` when the class is created.

### `Meta` options

| Option | Meaning |
|---|---|
| `index` | The index to search. Required. |
| `pick_within` | Names of nested fields whose facets pick within one element. The default is every nested field with facets on two or more of its sub-fields. `[]` means none. See [Facets that pick within one element](../guides/nested-fields.md#facets-that-pick-within-one-element). |

### Class attributes and methods

| Name | Meaning |
|---|---|
| `params` | A dict of the declared parameters, by attribute name |
| `index()` | Returns `Meta.index`. Raises `ConfigurationError` without one. |
| `parse(data, *, strict=False)` | Reads and checks request data and returns a `ParsedParams`. `data` is a `QueryData`, a plain dict or `None`. With `strict=True`, it raises `InvalidParams` when any parameter is invalid. |
| `openapi()` | A list of OpenAPI query parameter objects, one per query key |
| `for_index(index, *, facets=None, ranges=None, sorts=None, page=None, buckets=None)` | Generates a `SearchParams` subclass from the index's fields. See below. |

### `for_index()`

`for_index()` returns a subclass named `<Index>Params` with these parameters:

| Parameter | Generated for |
|---|---|
| `q` | Always. A `Query()`. |
| A `Facet` per field | Each facetable, filterable field. `facets=` limits it to the named fields. |
| A `Range` per field | Each filterable number or date field that holds one value. `ranges=` limits it to the named fields. When the field also has a facet, the range is named `<name>_range`, so it reads `<name>_range_min` and `<name>_range_max`. |
| A `Buckets` per field | Each field named in `buckets=`, a dict of field name to bands. It replaces that field's facet and range. A field that isn't a number or date field raises `FieldError`. |
| `sort` | Always. A `Sort` whose options are `""` (the default order), `"relevance"`, and `"<name>"` and `"-<name>"` for each sortable field. `sorts=` limits the fields. |
| `page` | Only when `page=` is given, a `Page` instance |

Each generated parameter's `help` is the field's display label.

## `ParsedParams`

`SearchParams.parse()` returns a `ParsedParams`.

| Name | Meaning |
|---|---|
| `definition` | The `SearchParams` class it was parsed with |
| `values` | A dict of converted values by parameter name. A parameter that wasn't given is `None`. |
| `errors` | A dict of `ParamError` lists by parameter name |
| `is_valid` | `True` when there are no errors |
| `search(search=None)` | Applies the valid values to `search` and returns the new search. The default is `Meta.index.search()`. Invalid parameters apply as if they weren't given. Paging applies last. Raises `ParamError` for a cursor made for another sort. |
| `facets(results)` | Each facet parameter's buckets as labelled JSON, keyed by parameter name |
| `to_json(results, *, fields)` | The results as a JSON-compatible dict. `fields` is required. It names the document fields to include, or is `None` for every field. |
| `ato_json(results, *, fields)` | `to_json()` for async code. It awaits the suggestion. |

`to_json()` returns these keys:

| Key | Contents |
|---|---|
| `total`, `total_is_exact` | The number of matches, and whether the engine counted them exactly |
| `page`, `page_size`, `num_pages` | Paging |
| `next_cursor` | The cursor for the next page, to send back to a `Cursor` parameter. `None` after the last page. |
| `hits` | Each hit's `id`, `score`, `highlights` and `document`, plus `matched` when the backend reports matched positions |
| `facets` | Each facet parameter's values, each with `value`, `label`, `count` and `selected`, plus any looks such as `colour` or `image` |
| `stats` | The minimum and maximum of fields that have them |
| `suggestion` | A "did you mean" text when nothing was found, else `None`. sift requests a correction and searches again to check that it finds a hit. |
| `errors` | Each invalid parameter's errors, each with `code` and `message` |

## Parameters

Every parameter takes `name=` and `help=`, except `Page` and `Cursor`, which take only `name=`. `name` sets the query key. The default is the attribute name. `help` is the description in `openapi()`.

### `Query`

`Query(*, fields=None, max_length=200, syntax=False, profile=None, prefix_last=True, min_prefix_length=1, extract=None, name="", help="")`

Free text, applied with `search.query()`. It reads the key `name`.

| Option | Default | Meaning |
|---|---|---|
| `fields` | `None` | Fields or field boosts to match the text in. `None` means every searchable field. |
| `max_length` | `200` | The longest text accepted |
| `syntax` | `False` | Read the text as search box syntax: quoted phrases, `-exclusions` and `or`. See [Search box syntax](../guides/searching.md#search-box-syntax). |
| `profile` | `None` | The [search profile](../guides/relevance.md#search-profiles) to read the text with. Can't be combined with `fields`. Ignored with `syntax=True`. |
| `prefix_last` | `True` | Also match the last word as the start of a word, so "trai" finds "train". Whole words rank first. `False` matches whole words only. See [Words that are still being typed](../guides/searching.md#words-that-are-still-being-typed). |
| `min_prefix_length` | `1` | Minimum length of the last word before using prefix matching. Shorter words still match whole. |
| `extract` | `None` | A [QueryFilters dictionary](../guides/searching.md#turning-phrases-into-filters) for applying filters from the typed text. |

Error codes: `max_length`.

### `Facet`

`Facet(field, *, multi=True, size=10, max_selected=20, labels=None, looks=(), name="", help="")`

A terms facet on a filterable field, with the requested values selected. It reads the key `name`, repeated once per value. Values are converted to the field's type, and duplicates are dropped.

| Option | Default | Meaning |
|---|---|---|
| `field` | | A filterable field. Anything else raises `FieldError`. |
| `multi` | `True` | A disjunctive facet: several values may be picked, and the facet's counts ignore its own selection |
| `size` | `10` | How many values the facet returns |
| `max_selected` | `20` | The most values one request may select |
| `labels` | `None` | Display labels, as a dict or a callable. Short for a `Labels` look. |
| `looks` | `()` | Looks from `python_sift.display.looks`, such as colours or images |

| Method | Returns |
|---|---|
| `key(value)` | The string a request sends for `value` |
| `label(value)` | The value's label |
| `look(kind, value)` | The value's look of `kind`, such as `"colour"`, or `None` |
| `kinds()` | The set of look kinds the facet has |
| `with_looks(*looks)` | A copy with `looks` placed before its own |
| `describe(results)` | The facet's buckets in `results` as labelled JSON |
| `describe_buckets(buckets)` | The given buckets as labelled JSON, for example the result of `search.facet_values()` |

Error codes: `max_selected`, `invalid_choice`. A value longer than 1024 characters is an `invalid_choice`.

### `Range`

`Range(field, *, name="", help="")`

A range filter, `field.range(min, max)`. It reads `<name>_min` and `<name>_max`. Either may be left out. `field` must be a number or date field that holds one value, or it raises `FieldError`. A date or datetime without a time zone is read as UTC.

Error codes: `invalid` (a bound isn't a valid value, or is longer than 64 characters), `inverted` (the minimum is above the maximum).

### `Buckets`

`Buckets(field, bands, *, multi=True, name="", help="")`

A range facet of named ranges on a number or date field, with the picked ranges selected. It reads the key `name`, repeated. `Buckets` is a subclass of `Facet`.

`bands` is a sequence of `Band` objects or `(label, lower, upper)` tuples. It must hold between 1 and 50 bands. A band with `lower >= upper`, or two bands with the same bounds, raise `ConfigurationError`.

A value in the query string is a band's bounds joined by `..`, such as `4..`, `50..100` or `..50`. Dates are written the same way, as in `2026-01-01..`. Whole numbers are written without a decimal point.

With `multi=True`, several bands may be picked. Hits fall in any of them, and the counts don't narrow to the picks.

Error codes: `invalid_choice`.

### `Band`

`Band(label, lower=None, upper=None)`

A named range for `Buckets`. `lower` is inclusive and `upper` is exclusive. `None` leaves that end open. `bounds` returns `(lower, upper)`.

### `DateRange`

`DateRange(field, *, relation="covers", name="", help="")`

A filter on a [period field](../guides/nested-fields.md#periods-availability-and-date-spans). It reads `<name>_from` and `<name>_to`. When only one is given, the span is that one day. `field` must be a `sift.Period` field, or it raises `FieldError`.

| `relation` | Matches documents with a period that |
|---|---|
| `"covers"` | Covers the whole span. The default. |
| `"overlaps"` | Overlaps the span |
| `"within"` | Lies within the span |

Error codes: `invalid`, `inverted` (the start is after the end).

### `Sort`

`Sort(options, *, name="", help="")`

A choice of orders, applied with `order_by()`. It reads the key `name`. `options` maps each key to `(label, sort)`, where `sort` is one sort or a sequence of sorts. The first option is the default. `labels` holds the labels by key, and `options` the sorts by key.

Error codes: `invalid_choice`.

### `Page`

`Page(*, size=20, max_size=100, size_param=None, max_results=10_000, name="")`

Page-number paging, applied with `search.page()`. It reads the key `name`, and `size_param` when it's set. Without a page number, the first page applies.

| Option | Default | Meaning |
|---|---|---|
| `size` | `20` | Results per page |
| `max_size` | `100` | The largest page size a request may ask for. A larger one is reduced to it. |
| `size_param` | `None` | A query key for the page size. Without it, the size is fixed. |
| `max_results` | `10_000` | How deep paging may go, as (page − 1) × size |

Error codes: `invalid_page`, `invalid_size`, `too_deep`.

`PageRequest(number, size)` is the parsed value of a `Page`.

### `Cursor`

`Cursor(*, size=20, snapshot=None, name="")`

Keyset paging. It reads the key `name`, whose value is the previous page's `next_cursor`. It needs a secret to sign cursors with, set with `python_sift.query.cursor.set_secret(key)`. Without one, parsing or applying it raises `ConfigurationError`.

| Option | Default | Meaning |
|---|---|---|
| `size` | `20` | Results per page |
| `snapshot` | `None` | Seconds to keep a [snapshot](../guides/searching.md#snapshots) open between pages. Each first page opens one. |

Error codes: `invalid_cursor`. A malformed or forged cursor is found when parsing. A cursor made for another sort is only found by `ParsedParams.search()`, which raises `ParamError`.

### `Param`

The base class of all parameters. A custom parameter subclasses it and overrides these methods:

| Method | Meaning |
|---|---|
| `keys()` | The query keys it reads. The default is `[name]`. |
| `raw(data)` | The raw value from a `QueryData`. The default is the last value of `name`, stripped. |
| `is_empty(raw)` | Whether nothing was given. Empty values aren't converted. |
| `convert(raw)` | The raw value converted. Raises `ParamError` when it's invalid. |
| `apply(search, value)` | `search` with the value applied. `value` is `None` when the parameter wasn't given or was invalid. |
| `openapi()` | A list of OpenAPI parameter objects |

## Helpers and constants

| Name | Meaning |
|---|---|
| `QueryData` | A protocol for multi-valued mappings with `getlist(key)`, such as Django's `QueryDict`, Werkzeug's `MultiDict` and Starlette's `QueryParams` |
| `as_query_data(data)` | `data` as `QueryData`. A plain dict may hold strings or lists of strings. `None` is empty data. |
| `can_range(field)` | Whether a field holds one ordered value, a number or a date, as `Range` and `Buckets` need |
| `pick_within(search, owner, faceted, chosen=None)` | `search` with the nested fields whose facets pick within one element. `faceted` names the facet fields. `owner.Meta.pick_within` decides when it's declared, and `chosen` overrides both. `ParsedParams.search()` and Django search forms call it. |
| `MAX_TEXT_LENGTH` | `200`, the default `Query` length |
| `MAX_SELECTED` | `20`, the default `Facet.max_selected` |
| `MAX_BANDS` | `50`, the most bands a `Buckets` may have |
| `MAX_RESULTS` | `10_000`, the default `Page.max_results` |

## See also

- [Search APIs](../guides/apis.md)
- [Security and limits](../guides/security.md)
- [Exceptions](exceptions.md)
- [Forms and views](django/forms-and-views.md), the Django forms built on these parameters
