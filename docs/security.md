# Security and limits

sift is designed so request input can only do what your index and your search parameters allow.

**What untrusted input can reach**
- **`SearchParams`, forms, views and the DRF view** only read the parameters you declare; there's no generic `?field__lookup=` passthrough. Values are converted to each index field's type, and invalid values are errors. Numbers must also be storable everywhere: 64-bit integers, finite floats, and decimals within 10^±38. Values longer than 64 characters (ranges) or 1,024 (facets) are refused. So input can't make a backend fail with an overflow.
- **Keyword lookups** (`.filter(**kwargs)`, `Q`) only accept fields declared on the index, and only for what they're declared for (`filterable=True` etc.). Don't feed them arbitrary request keys anyway: pick the parameters you support, as the forms do.
- **Values never become query syntax.** The database backends pass every value as a SQL parameter; field names are identifiers checked against the index. The search engines get structured JSON, never query strings. Text is split into words before FTS5 or `tsquery` see it, so search syntax in user input is just text.

**Cursors** are opaque to clients. Their sort values are type-checked against the sort they continue before any backend sees them. django-sift also signs them with a key derived from `SECRET_KEY`, so only cursors your site issued are accepted. Without Django, call `sift.query.cursor.set_secret(...)` at startup.

**Code only, never request input:** `RawQuery`, `.native()` hooks, `Search.using()` with a user-chosen alias, and index or field names from the request. The admin sandbox is the one place that takes filter lines. It requires its own permission, `django_sift.use_sandbox`, and types every value.

**Output**
- **Highlights are safe HTML.** Backends mark matches with private markers, which text fields strip from indexed text. The core HTML-escapes the fragment and only then adds `<mark>` tags. Render them with `|safe`: markup in indexed text comes out escaped, whatever the engine does.
- **JSON and DRF views publish only the fields you list** in `document_fields` (or `serializer_class`); there's no default that exposes everything.
- **Scope searches per user in one place:** override `Index.restrict()`. Every request-driven search goes through it: the search and JSON views, autocomplete, `SearchAPIView`, `SearchFilter`, `SearchFilterSet`, and `SearchParams.parse(...).search(request=request)`. So a new endpoint, or an autocomplete you forgot about, can't leak documents. Facet counts are computed within the restriction too, and cached results are kept apart, because the restriction is part of the cache key:

  ```python
  class ArticleIndex(sift.ModelIndex):
      @classmethod
      def restrict(cls, search, request):
          if request.user.is_staff:
              return search
          return search.filter(ArticleIndex.published == True)
  ```

  Per-view scoping (a site, a section) still goes in `get_base_search()`, which calls `restrict()` first.

**Limits**

| Limit | Default | Where |
|---|---|---|
| Query length | 200 characters | `params.Text(max_length=...)` / `QueryField`, `SearchFilter` |
| Selected values per facet | 20 | `params.Facet(max_selected=...)` / `FacetField` |
| Paging depth (page × page size) | 10,000 | `params.Page(max_results=...)`, `max_results` on views and `SearchPagination` |
| Page size | the view's | `params.Page(max_size=...)`; DRF: `max_page_size` |
| Engine result window | 10,000 | Elasticsearch/OpenSearch `index_settings["max_result_window"]`; deeper pages raise `UnsupportedFeature` before the request is sent |
| Hits considered by `SearchFilter` | 1,000 | `search_max_results` |

**Rate limiting.** Search endpoints cost more than most pages, and autocomplete fires on every keystroke. One setting limits them per client:

```python
SEARCH_THROTTLE = {"search": "120/min", "autocomplete": "600/min"}
```

- **What it covers:** `SearchView`, `SearchJsonView`, the autocomplete views and `SearchAPIView`, through `SearchRateThrottle`, which is added to DRF's own throttles. Over the limit, they answer 429 with `Retry-After`.
- **How clients are told apart:** by user when logged in, otherwise by `REMOTE_ADDR`. Counts are kept in Django's cache, so use a shared cache (Redis, Memcached) when you run several processes.
- **Exempting a view:** set its `search_throttle_scope` to another key, or to `None`.

It's off until configured, because behind a proxy or load balancer `REMOTE_ADDR` is the proxy's address. On by default, it would throttle every visitor as one client. Behind a proxy, set `SEARCH_THROTTLE["client"]` to a function that reads the address your proxy sets.

**The admin sandbox** shows every stored field of every document, so it needs its own permission, `django_sift.use_sandbox` ("Can try searches in the admin"). Viewing index status (`view_indexjob`) doesn't grant it.

**Bulk writes** go in batches: 500 documents per batch when indexing (`batch_size=`), with Elasticsearch/OpenSearch bulk requests chunked by their client, and deletes chunked under SQLite's parameter limit. Tracked changes are flushed in batches of 500 as well.

