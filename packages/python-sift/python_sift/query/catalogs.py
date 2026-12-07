"""Customer catalogs on one shared index.

B2B shops and marketplaces show each customer the products it may buy.
Rather than an index per customer (indexes multiply with customers, and
engines charge per index or shard), products list the **selections** they
belong to (assortments: "contract A", "dealers EU", "public") and each
customer maps to a few selections; the views a customer searches with
filter to them::

    class ProductIndex(sift.ModelIndex):
        selections = sift.ListField(sift.KeywordField(), filterable=True)

        def prepare_selections(self, product):
            return [s.code for s in product.selections.all()]

    # In the views (a mixin shared by the search page, its JSON and autocomplete):
    codes = customer_selections(request)  # yours: from the user's company
    ProductIndex.search().filter(sift.visible_to(ProductIndex.selections, codes))

Results are cached per filter, so customers never see each other's
cached results.

A customer large enough for its own index: ``python_sift.schema.partitions``. When to
use which: the docs (Customer catalogs).
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from python_sift.query.nodes import AnyOf

if TYPE_CHECKING:
    from python_sift.schema.fields import Filterable

EVERYONE = "*"
"""The selection of products every customer, and every visitor, may see."""


def visible_to(
    field: "Filterable[str]", selections: Iterable[str], *, everyone: str = EVERYONE
) -> AnyOf:
    """Documents in any of ``selections``, or in ``everyone``'s: what a
    customer with those selections may find. No selections: only what
    everyone may see."""
    return field.any_of(dict.fromkeys([*selections, everyone]))
