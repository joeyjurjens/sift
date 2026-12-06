# Security and limits

sift is designed so request input can only do what your index and your search parameters allow.

**What untrusted input can reach**
- **`SearchParams`, forms, views and the DRF view** only read the parameters you declare; there's no generic `?field__lookup=` passthrough. Values are converted to each index field's type, and invalid values are errors. Numbers must also be storable everywhere: 64-bit integers, finite floats, and decimals within 10^±38. Values longer than 64 characters (ranges) or 1,024 (facets) are refused. So input can't make a backend fail with an overflow.
- **Keyword lookups** (`.filter(**kwargs)`, `Q`) only accept fields declared on the index, and only for what they're declared for (`filterable=True` etc.). Don't feed them arbitrary request keys anyway: pick the parameters you support, as the forms do.
- **Values never become query syntax.** The database backends pass every value as a SQL parameter; field names are identifiers checked against the index. The search engines get structured JSON, never query strings. Text is split into words before FTS5 or `tsquery` see it, so search syntax in user input is just text.

**Cursors** are opaque to clients. Their sort values are type-checked against the sort they continue before any backend sees them. Call `sift.query.cursor.set_secret(key)` at startup to also sign them, so only cursors your application issued are accepted; django-sift does this with `SECRET_KEY`.

**Code only, never request input:** `RawQuery`, `.native()` hooks, `Search.using()` with a user-chosen alias, and index or field names from the request. (django-sift's admin search preview, which picks the index from the request and shows every stored field, is behind its own permission; see [Security in Django](django/security.md).)

**Output**
- **Highlights are safe HTML.** Backends mark matches with private markers, which text fields strip from indexed text. The core HTML-escapes the fragment and only then adds `<mark>` tags. Render them with `|safe`: markup in indexed text comes out escaped, whatever the engine does.
- **JSON output publishes only the fields you name:** `results.to_json(fields)` and `SearchParams.to_json(results, fields=...)` need the list, and django-sift's JSON and DRF views need `document_fields` or a serializer.
- **Scope searches per user where they're served:** the code that serves a search (a view, an API endpoint) starts it, so it narrows it for the user before running it, as it would a database query. Facets are counted within the filter, and cached results are kept apart, because the filter is part of the cache key. `SearchParams.parse(...).search(scoped)` narrows a search you scoped further ([Security in Django](django/security.md) for django-sift's views):

  ```python
  def scoped_for(request):
      search = ArticleIndex.search()
      if is_staff(request):
          return search
      return search.filter(ArticleIndex.published == True)


  results = Params.parse(request.query_params).search(scoped_for(request)).execute()
  ```

**Limits**

| Limit | Default | Where |
|---|---|---|
| Query length | 200 characters | `params.Text(max_length=...)` / `QueryField`, `SearchFilter` |
| Selected values per facet | 20 | `params.Facet(max_selected=...)` / `FacetField` |
| Paging depth (page × page size) | 10,000 | `params.Page(max_results=...)`, `max_results` on views and `SearchPagination` |
| Page size | the view's | `params.Page(max_size=...)`; DRF: `max_page_size` |
| Engine result window | 10,000 | Elasticsearch/OpenSearch `index_settings["max_result_window"]`; deeper pages raise `UnsupportedFeature` before the request is sent |
| Hits considered by `SearchFilter` | 1,000 | `search_max_results` |

**Rate limiting** and admin permissions are Django features; see [Security in Django](django/security.md).

**Bulk writes** go in batches: 500 documents per batch when indexing (`batch_size=`), with Elasticsearch/OpenSearch bulk requests chunked by their client, and deletes chunked under SQLite's parameter limit. Tracked changes are flushed in batches of 500 as well.

