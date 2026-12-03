"""Customer catalogs on one shared index.

B2B shops and marketplaces show each customer the products it may buy.
Rather than an index per customer (indexes multiply with customers, and
engines charge per index or shard), products list the **selections** they
belong to (assortments: "contract A", "dealers EU", "public") and each
customer maps to a few selections; every search a customer makes is
filtered to them, in ``Index.restrict()``:

    class ProductIndex(sift.ModelIndex):
        selections = sift.ListField(sift.KeywordField(), filterable=True)

        def prepare_selections(self, product):
            return [s.code for s in product.selections.all()]

        @classmethod
        def restrict(cls, search, request):
            codes = customer_selections(request)  # yours: from the user's company
            return search.filter(sift.visible_to(cls.selections, codes))

``restrict()`` runs for every request-driven search (views, autocomplete,
the API, facet value search), so one override covers them. Results are
cached per filter, so customers never see each other's cached results.

A customer large enough for its own index: ``sift.partitions``. When to
use which: the docs (Customer catalogs).
"""

from collections.abc import Iterable
from typing import Any

from sift.query.nodes import AnyOf, Node

EVERYONE = "*"
"""The selection of products every customer, and every visitor, may see."""


def visible_to(
    field: Any, selections: Iterable[str], *, everyone: str = EVERYONE
) -> Node:
    """Documents in any of ``selections``, or in ``everyone``'s: what a
    customer with those selections may find. No selections: only what
    everyone may see."""
    codes = list(dict.fromkeys([*selections, everyone]))
    found = field.any_of(codes)
    assert isinstance(found, AnyOf)
    return found
