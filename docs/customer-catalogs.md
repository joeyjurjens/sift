# Customer catalogs

B2B shops and marketplaces show each customer the products it may buy: a contract assortment, a dealer range, products for one region. Two ways, as with [languages](languages.md):

| | **One shared index, filtered** | **An index per customer (partitions)** |
|---|---|---|
| What's stored | Each product once, listing the selections it's in | Each customer's products in an index of its own |
| A product in many catalogs | Stored once | Stored once per catalog |
| Writes | One per change | One per catalog the product is in |
| Number of customers | Thousands are fine: they're filter values | Each is an index: shards and memory per customer |
| Isolation | A filter, applied to every search in one place | Separate indexes |
| Relevance, synonyms, settings per customer | Shared | Can differ |

**Use a shared index** (what Algolia, commercetools and Adobe Commerce recommend) for nearly every shop: customers map to a few selections, and products list theirs. **Use partitions** for the few customers big enough, or different enough, to need an index of their own, or where contracts demand separate storage.

## One shared index

```python
class ProductIndex(sift.ModelIndex):
    name = sift.TextField(searchable=True)
    selections = sift.ListField(sift.KeywordField(), filterable=True)

    def prepare_selections(self, product):
        codes = [s.code for s in product.selections.all()]
        return codes or [sift.schema.catalogs.EVERYONE]  # in no selection: everyone's


class CustomerCatalog:
    """For every view a customer searches with: the page, its JSON, autocomplete."""

    def get_base_search(self, form):
        return (
            super()
            .get_base_search(form)
            .filter(
                sift.visible_to(
                    ProductIndex.selections, customer_selections(self.request)
                )
            )
        )


class ProductSearch(CustomerCatalog, SearchView):
    form_class = ProductSearchForm
```

- **Selections, not customers.** List assortments ("contract-a", "dealers-eu") on products, not customer ids: a product sold to 10,000 customers then has a few values, and a customer's searches filter by a few. `customer_selections(request)` is yours: from the user's company, contract or group.
- **`sift.visible_to(field, selections)`** matches the customer's selections and the products everyone may see (`"*"`, `sift.schema.catalogs.EVERYONE`). A visitor without selections sees only those.
- **In the views:** a mixin gives every view a customer searches with the filter (the page, its JSON, autocomplete, the DRF view); see [scoping in views](django/security.md#per-user-scoping-in-your-views). Results are cached per filter, so cached results never cross customers.
- **Prices per customer group:** a [dimension](dimensions.md): a price per group in the same document, read in the customer's group.

**Costs.** A filter on every search; engines answer these from their indexes, cheaply.

## An index per customer

```python
class ProductIndex(sift.ModelIndex):
    class Meta:
        partitions = sift.Partitions(
            lambda: [c.code for c in Customer.objects.filter(own_catalog=True)]
        )

    @classmethod
    def get_documents(
        cls,
    ): ...  # every product; limit per partition in prepare or get_documents


class OwnCatalog:
    """For every view a customer searches with."""

    def get_base_search(self, form):
        return super().get_base_search(form).partition(self.request.user.company.code)
```

- Searches on a partitioned index that isn't by language **must pick a partition**; one that doesn't is refused, so a search can't silently read another customer's index. The views pick it, as above.
- A new customer is a new partition: set it up (`manage.py sift setup`) and fill it (`update`).
- The console's search preview picks a partition to search.

Mixing both works too: a shared index for most customers, partitions for the few large ones.
