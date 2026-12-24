"""Meilisearch backend (``pip install django-sift[meilisearch]``).

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.meilisearch.MeilisearchBackend",
            "OPTIONS": {
                "url": "http://localhost:7700",
                "api_key": "...",
                "index_prefix": "myproject_",
                "max_total_hits": 1000,      # how deep paging can go
                "max_values_per_facet": 100,
                "index_settings": {"typoTolerance": {"enabled": True}},
                "task_timeout": 30,          # seconds wait() blocks per write
            },
        },
    }

How sift maps onto Meilisearch:

- Field boosts become the order of ``searchableAttributes``: Meilisearch ranks
  by attribute order, not by numeric weights.
- ``sort`` is moved to the front of the ranking rules, so an explicit
  ``order_by()`` wins over relevance, as on the other backends.
- Dates, datetimes and decimals are also stored as numbers in hidden
  ``sift_n_<field>`` attributes, which filters and sorting use; the first geo
  field is stored as ``_geo``.
- Nested fields' elements are stored a second time in ``sift_e_<field>``, one
  key per sub-field and position, so ``match()`` can filter the positions one
  by one. How many there are is asked first, in a request of its own.
- Meilisearch has one query string per search. Whole keyword values and
  analyzed fields are searches of their own (``query.tiers``); Boolean text
  queries raise ``UnsupportedFeature`` and a typed ``or`` is a plain word.
  Every word is typo-tolerant, so ``Fuzzy`` is a plain query here.
- Every document has ``sift_all``, whose facet count is the exact total also
  past ``max_total_hits``.
- Pinned results, disjunctive facets and histogram, range and stats facets
  are emulated with extra queries, sent together in multi-search requests:
  a search takes one, plus one before it when pinning, one before it with
  ``match()`` filters and one after it for histogram buckets.
- Writes are tasks: ``WriteResult.wait()`` waits for the task and raises if
  it failed. Document ids may only contain ``a-z A-Z 0-9 - _``.
- Rebuilds fill a staging index and swap it in atomically.

``Search.native()`` hooks receive the main query's parameters (a dict) and
return a modified copy. ``backend.client`` is the native client. It has no
async API: async searches send their multi-search requests over
``httpx.AsyncClient`` (``backend.async_client``), and the other async calls
(facet value search, suggestions, writes) run the native client in a worker
thread.
"""

from python_sift.backends.meilisearch.backend import MeilisearchBackend

__all__ = ["MeilisearchBackend"]
