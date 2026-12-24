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
                "vector_ef": 100,            # candidates per vector search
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
- Typesense can't multiply its score, so a boost doesn't weigh against how
  well a document matches: it orders the documents that match equally well,
  and never lifts a weaker match over a better one. ``boost_if()`` and
  ``boost_exact()`` come first, by the product of their factors
  (``_eval``), then one ``boost()`` or ``boost_distance()``, by the value
  itself, so its weight and half-life make no difference. Without text they
  order all results; the ``k`` nearest vectors are ordered by boosts first
  and distance after that.
- The nearest vectors come from an approximate index. ``vector_ef`` is how
  many candidates it weighs: more finds the nearest more surely and takes
  longer, mostly with filters that leave few documents. That index can lose
  documents that were deleted and added again; a rebuild brings them back.
- A search takes five conditions, of 50 comparisons together, one boost by value and three sort keys:
  relevance, the conditions, the value and every other ``order_by()`` field
  take one each. Conditions can't use ``startswith()``, which Typesense
  only tests for a few values when it sorts.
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
