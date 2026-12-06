# Search parameters, in any framework

`sift.SearchParams` declares what a search page or endpoint accepts. It turns untrusted query parameters into a `Search`, and works with any framework:

```python
import sift


class ArticleSearch(sift.SearchParams):
    q = sift.params.Text()  # ?q=
    category = sift.params.Facet(ArticleIndex.category, labels={"dev": "Development"})
    views = sift.params.Range(ArticleIndex.views)  # ?views_min=&views_max=
    sort = sift.params.SortChoice(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "newest": ("Newest", ArticleIndex.published_at.desc()),
        }
    )
    page = sift.params.Page(size=20, size_param="size", max_size=100)

    class Meta:
        index = ArticleIndex


# Flask's request.args, Starlette's query_params, Django's request.GET, or a dict
parsed = ArticleSearch.parse(request.args)

# scoped_for(request) is yours: the search scoped for the user (published only,
# their own); the parameters narrow it further
results = parsed.search(scoped_for(request)).execute()

# hits, total, labelled facets, errors, and a "did you mean" when nothing was found
data = parsed.to_json(results, fields=["title", "category"])
```

**What it accepts.** `parse()` reads only the declared parameters. Values are converted to their field's type: integer facets get integers, and ranges get dates or `Decimal`s.

**Limits.** It enforces the limits that keep requests cheap:
- text length: 200 characters
- facet values selected at once: 20
- page size: `max_size`
- paging depth: `max_results` (default 10,000)

**Invalid values.** Invalid parameters land in `parsed.errors` (as `ParamError`s with a `code`) and are left out of the search, so one bad filter never breaks the page. Use `parse(data, strict=True)` to raise `InvalidParams` instead, e.g. for a 400 response.

| Parameter | Query keys | Applies |
|---|---|---|
| `Text(fields=..., max_length=200)` | `name` | `search.query(...)` |
| `Facet(field, multi=True, size=10, max_selected=20, labels=...)` | `name`, repeated | a terms facet with those values selected |
| `Range(field)` | `name_min`, `name_max` | `field.range(min, max)` |
| `PeriodFilter(field, relation="covers")` | `name_from`, `name_to` (one alone is that day) | `field.covers(from, to)`, or `overlaps`/`within`, on a [`sift.Period`](indexes.md#periods-availability-and-date-spans) field |
| `Buckets(field, [Band("Under 50", None, 50), ("4★ & up", 4, None)], multi=True)` | `name`, repeated: a bucket's bounds, `..50`, `50..100`, `4..`, `2026-01-01..` | a multi-select range facet with those ranges picked; checkboxes with counts for named ranges of a number or date field |
| `SortChoice({key: (label, sort)})` | `name` | `order_by(...)`; the first option is the default |
| `Page(size=20, size_param=None, max_size=100, max_results=10_000)` | `name`, plus `size_param` | `page(number, size=...)` |
| `Cursor(size=20, snapshot=None)` | `name` | keyset pagination with `next_cursor`; `snapshot=60` pages over a [snapshot](searching.md#paging-and-cursors) kept open 60 seconds |

Other useful methods:
- `ArticleSearch.openapi()` returns OpenAPI parameter objects for every parameter.
- `sift.SearchParams.for_index(ArticleIndex)` generates parameters from an index's fields; `buckets={"rating": [("4★ & up", 4, None)]}` gives fields named ranges in place of their facet and range.
- `Facet.describe_buckets(search.facet_values(field, text))` gives the same labelled JSON as `to_json` facets, for a [search box over a facet's values](searching.md#searching-within-a-facets-values): build the search with `parsed.search(request=request)` so counts follow the page's parameters.

Django forms are built on these parameters, so a Django page and, say, a FastAPI endpoint can share one definition.

