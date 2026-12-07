"""Apache Solr 9 backend, in SolrCloud mode (``pip install python-sift[solr]``).

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.solr.SolrBackend",
            "OPTIONS": {"url": "http://localhost:8983/solr", "index_prefix": "myproject-"},
        },
    }

Each index is a collection behind an alias (``<prefix><name>``), so rebuilds
fill a new collection and swap the alias. sift manages the collection's
fields through the Schema API, on the ``_default`` configset (with its
schemaless processors switched off) unless ``configset`` names another;
requests use the JSON Request API, with the JSON Query DSL for queries and
filters and JSON Facets for facets.

Documents are kept whole, as JSON, in a stored-only ``sift_source`` field;
the typed fields beside it are for searching, filtering, faceting and
sorting. Field names with dots (``author.name``) become ``author__name``.

A search is one request, plus a second for histograms (Solr's range facets
need the bounds the first one finds).
"""

from python_sift.backends.solr.backend import SolrBackend

__all__ = ["SolrBackend"]
