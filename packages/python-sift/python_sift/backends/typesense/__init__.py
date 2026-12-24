"""Typesense backend (``pip install django-sift[typesense]``).

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.typesense.TypesenseBackend",
            "OPTIONS": {
                "nodes": ["http://localhost:8108"],
                "api_key": "...",
                "index_prefix": "myproject_",
                "collection_settings": {"token_separators": ["-"]},
                "client": {"connection_timeout_seconds": 5},
            },
        },
    }

How sift maps onto Typesense:

- Each sift index is an alias pointing at a collection named
  ``<alias>__<suffix>``; rebuilds fill a fresh collection and move the alias.
  ``setup()`` adds new fields in place.
- Only fields that are searched, filtered, faceted or sorted are in the
  schema; every value is stored. Dates, datetimes and decimals get numeric
  ``sift_n_<field>`` twins for ranges and sorting, geo fields a
  ``sift_geo_<field>`` geopoint, and ``sift_present`` lists the fields that
  have a value, which is how ``exists`` is filtered.
- Typesense has no NOT in filters, so negations are pushed down to the
  leaves (``!=``, ``:!=[...]``, opposite comparisons). Negated geo filters
  raise ``UnsupportedFeature``.
- Nested elements are stored as an ``object[]``, and the combinations of
  each element's values in ``sift_match_<field>_...`` (``elements``), which
  ``match()`` filters by where it can.
- Field boosts become ``query_by_weights`` (integers, boost x 10).
- Typesense has one query string per search. Whole keyword values and
  analyzed fields are searches of their own (``query.tiers``); Boolean text
  queries raise ``UnsupportedFeature`` and a typed ``or`` is a plain word.
- Multi-select, histogram, range and stats facets are emulated with extra
  searches, sent with the search in one multi-search request; histogram
  buckets take a second one, once the field's bounds are known.
- Writes are synchronous, so they are visible as soon as they return.

``Search.native()`` hooks receive the main query's parameters (a dict) and
return a modified copy. ``backend.client`` is the native client.
"""

from python_sift.backends.typesense.backend import TypesenseBackend

__all__ = ["TypesenseBackend"]
