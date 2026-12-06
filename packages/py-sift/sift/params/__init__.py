"""Search parameters: turn untrusted request input into a ``Search``.

Declare what a search page or endpoint accepts once; any framework can then
parse its query string with it::

    class ProductSearch(sift.SearchParams):
        q = sift.params.Text()
        brand = sift.params.Facet(ProductIndex.brand)
        price = sift.params.Range(ProductIndex.price)       # price_min, price_max
        sort = sift.params.SortChoice({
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

from sift.params.base import Param, QueryData, as_query_data
from sift.params.declared import ParsedParams, SearchParams, pick_within
from sift.params.filters import (
    MAX_BANDS,
    MAX_SELECTED,
    MAX_TEXT_LENGTH,
    Band,
    Buckets,
    Facet,
    Labels,
    PeriodFilter,
    Range,
    Text,
    can_range,
)
from sift.params.paging import MAX_RESULTS, Cursor, Page, PageRequest, SortChoice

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
    "PeriodFilter",
    "QueryData",
    "Range",
    "SearchParams",
    "SortChoice",
    "Text",
    "as_query_data",
    "can_range",
    "pick_within",
]
