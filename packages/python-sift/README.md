# python-sift

Backend-agnostic, type-safe search for Python. Write one query and run it on
Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL, SQLite or in memory, without
losing access to what each engine does best.

```python
import python_sift as sift


class PlaceIndex(sift.Index):
    title = sift.TextField(boost=3)
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True)


sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend"}}
)
results = (
    PlaceIndex.search("sea view")
    .filter(PlaceIndex.price <= 200)
    .facet(PlaceIndex.kind.terms())
    .execute()
)
```

- **Typed queries.** Fields only offer what makes sense for them, so type checkers catch mistakes.
- **Several backends at once,** configured like Django's `DATABASES`.
- **Capability flags.** Unsupported features raise before anything is sent.
- **Search features:**
  - facets, including multi-select
  - highlighting
  - autocomplete
  - pinned results
  - synonyms and curations as query rewrites
  - vector and hybrid search
- **Result caching** and atomic rebuilds.
- **Engine escape hatches.** You can always reach the native client and request.

Install a backend with an extra: `pip install python-sift[elasticsearch]`
(also `opensearch`, `meilisearch`, `typesense`, `solr`, and `sql` for PostgreSQL and SQLite). For Django, install
[django-sift](https://pypi.org/project/django-sift/).

See the [documentation](https://github.com/joeyjurjens/sift/blob/master/docs/src/content/docs/index.md), starting with [Quick start](https://github.com/joeyjurjens/sift/blob/master/docs/src/content/docs/start/quick-start.md).
