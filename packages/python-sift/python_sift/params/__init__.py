"""Search parameters: turn untrusted request input into a ``Search``.

Declare what a search page or endpoint accepts once; any framework can then
parse its query string with it::

    class ProductSearch(sift.SearchParams):
        q = sift.params.Query()
        brand = sift.params.Facet(ProductIndex.brand)
        price = sift.params.Range(ProductIndex.price)       # price_min, price_max
        sort = sift.params.Sort({
            "relevance": ("Relevance", sift.score.desc()),
            "cheapest": ("Cheapest first", ProductIndex.price.asc()),
        })
        page = sift.params.Page(size=20, max_size=100)

        class Meta:
            index = ProductIndex

    parsed = ProductSearch.parse(request.args)   # Flask, Starlette, Django, dicts
    results = parsed.search().execute()
    data = parsed.to_json(results, fields=["name", "price"])

Only declared parameters are read, every value is converted to its field's
type, and the limits that keep requests cheap are enforced here: text
length, number of facet values, page size and paging depth. Invalid
parameters are reported in ``errors`` (``parse(..., strict=True)`` raises)
and left out of the search, so a bad filter never breaks the page.
"""

from python_sift.params.base import Param, QueryData, as_query_data
from python_sift.params.declared import ParsedParams, SearchParams, pick_within
from python_sift.params.filters import (
    MAX_BANDS,
    MAX_SELECTED,
    MAX_TEXT_LENGTH,
    Band,
    Buckets,
    Facet,
    Labels,
    Period,
    Query,
    Range,
    can_range,
)
from python_sift.params.paging import MAX_RESULTS, Cursor, Page, PageRequest, Sort

__all__ = [
    "MAX_BANDS",
    "MAX_RESULTS",
    "MAX_SELECTED",
    "MAX_TEXT_LENGTH",
    "Band",
    "Buckets",
    "Cursor",
    "Facet",
    "Labels",
    "Page",
    "PageRequest",
    "Param",
    "ParsedParams",
    "Period",
    "Query",
    "QueryData",
    "Range",
    "SearchParams",
    "Sort",
    "as_query_data",
    "can_range",
    "pick_within",
]
