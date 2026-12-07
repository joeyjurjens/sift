# python-sift

python-sift is the core of [sift](https://joeyjurjens.github.io/sift/), a search library for Python. You define an index as a class and search it with the same API on Elasticsearch, OpenSearch, Meilisearch, Typesense, Solr, PostgreSQL, SQLite or in memory.

It supports full-text search, filters, facets, sorting, highlighting, autocomplete, synonyms, and vector and hybrid search. If a search uses something the backend can't do, sift raises an error instead of returning different results.

## Installation

Install the package with the extra for your search engine:

```bash
pip install "python-sift[meilisearch]"
```

The extras are `elasticsearch`, `opensearch`, `meilisearch`, `typesense`, `solr`, and `sql` for PostgreSQL and SQLite.

## Example

```python
import python_sift as sift
from python_sift import indexing


class PlaceIndex(sift.Index):
    title = sift.TextField(boost=3)
    kind = sift.KeywordField(filterable=True, facetable=True)
    price = sift.IntegerField(filterable=True, sortable=True)

    class Meta:
        name = "places"


sift.search_backends.configure(
    {"default": {"BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend"}}
)
indexing.rebuild(PlaceIndex, places)

results = (
    PlaceIndex.search("sea view")
    .filter(PlaceIndex.price <= 200)
    .facet(PlaceIndex.kind.terms())
    .execute()
)
```

For Django projects, install [django-sift](https://pypi.org/project/django-sift/).

## Documentation

See the [documentation](https://joeyjurjens.github.io/sift/), starting with the [quick start](https://joeyjurjens.github.io/sift/start/quick-start/). For language models and coding agents, the docs are also available as [llms.txt](https://joeyjurjens.github.io/sift/llms.txt). The [core library set](https://joeyjurjens.github.io/sift/_llms-txt/core-library.txt) holds only the pages about this package.
