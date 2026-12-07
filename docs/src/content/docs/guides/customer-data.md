---
title: Customer catalogs and per-customer values
description: Show each customer only what they may see, and the price or stock that applies to them.
---

B2B shops, marketplaces and member sites often show each customer something different. sift covers two cases:

| Need | Use |
|---|---|
| Each customer sees only some documents (a contract assortment, a dealer range) | [A catalog filter](#customer-catalogs) |
| A value differs per customer group, warehouse or store (price, stock) | [A dimension](#values-per-customer-group-or-warehouse) |
| Both | Both: the filter decides what's visible, the dimension gives the price |

## Customer catalogs

Store, on each product, the selections it belongs to. Then filter every search by the customer's selections:

```python
import django_sift as sift
from python_sift.query.catalogs import EVERYONE


@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    selections = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        model = Product

    def prepare_selections(self, product):
        codes = [s.code for s in product.selections.all()]
        return codes or [EVERYONE]  # in no selection: everyone may see it
```

```python
from django_sift.views import SearchView


class CustomerCatalog:
    """Mix into every view a customer searches with."""

    def get_base_search(self):
        return (
            super()
            .get_base_search()
            .filter(
                sift.visible_to(
                    ProductIndex.selections, customer_selections(self.request)
                )
            )
        )


class ProductSearch(CustomerCatalog, SearchView):
    form_class = ProductSearchForm
```

- **List selections, not customers.** Put assortment codes ("contract-a", "dealers-eu") on products, not customer ids. A product sold to 10,000 customers then has a few values, and each search filters by a few. `customer_selections(request)` is your code: the user's company, contract or group.
- **`sift.visible_to(field, selections)`** matches the given selections and the documents everyone may see (`EVERYONE`, `"*"`). A visitor without selections sees only those.
- **Every endpoint.** Mix the filter into each view a customer searches with: the page, its JSON view, autocomplete, the DRF view. See [Security](security.md#scope-searches-per-user).
- **Caching** is safe: the filter is part of the cache key, so cached results never cross customers.

This scales to thousands of customers: they're filter values, which engines answer from their indexes.

### An index per customer

For a few customers that are large enough, or different enough, to need their own index, or where contracts demand separate storage, use [partitions](multiple-indexes.md#partitions-one-index-per-value):

```python
class ProductIndex(sift.ModelIndex):
    ...

    class Meta:
        model = Product
        partitions = sift.Partitions(
            lambda: [c.code for c in Customer.objects.filter(own_catalog=True)]
        )


class OwnCatalog:
    def get_base_search(self):
        return super().get_base_search().partition(self.request.user.company.code)
```

A search that doesn't pick a partition is refused, so it can't read another customer's index. You can mix both: a shared index for most customers, partitions for a few large ones.

## Values per customer group or warehouse

A wholesale customer pays another price than a retail one. Stock depends on the warehouse. sift stores such a field once per key (`price_retail`, `price_wholesale`), and every search reads the key of the customer searching. Filters, sorting and facets on `price` are then right for them.

```python
# For a wholesale customer:
search = ProductIndex.search().for_keys(customer_group="wholesale")
search.filter(ProductIndex.price < 35)  # reads price_wholesale
search.order_by(ProductIndex.price.asc())  # cheapest for them first
search.execute().hits[0].doc.price  # their price
```

### 1. Describe the dimension

The app that holds the values tells sift about them once, through a **dimension source** with four methods:

```python
# pricing/search.py
from catalogue.models import Product
from pricing.models import CustomerGroup


class GroupPrices:
    def keys(self):
        return list(CustomerGroup.objects.values_list("code", flat=True))

    def default_key(self):
        return "retail"  # a group without its own price pays retail

    def varying_fields(self, cls):
        return ("price",) if issubclass(cls, Product) else ()

    def value(self, product, name, key):
        found = next(
            (p for p in product.group_prices.all() if p.group.code == key), None
        )
        return found.amount if found else None
```

```python
# pricing/apps.py
from django.apps import AppConfig


class PricingConfig(AppConfig):
    name = "pricing"

    def ready(self):
        from python_sift.schema import dimensions

        from pricing.search import GroupPrices

        dimensions.register("customer_group", GroupPrices())
```

### 2. The index follows

The index doesn't mention groups. Prefetch what `value()` reads:

```python
@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True)  # per group

    class Meta:
        model = Product

    @classmethod
    def get_queryset(cls):
        return Product.objects.prefetch_related("group_prices__group")
```

For a product priced 40 retail and 30 wholesale, with no dealer price, the document holds `price_retail: 40`, `price_wholesale: 30` and `price_dealer: 40`. A key without its own value gets the default key's value when indexing, so searches need nothing special and work alike on every engine.

### 3. Pick the key in your views

```python
class CustomerPrices:
    def get_base_search(self):
        group = getattr(self.request.user, "customer_group", None)
        return (
            super()
            .get_base_search()
            .for_keys(customer_group=group.code if group else "retail")
        )
```

A search reads a key from, in order:

1. `search.for_keys(customer_group="wholesale")`
2. `with dimensions.using(customer_group="wholesale"):` around code that searches, such as a task
3. The source's optional `active_key()` method, for example reading a value your middleware set
4. The default key

### A dimension without a default

Stock is where it is: there's no sensible fallback. Return `None` from `default_key()`. A search that uses `stock` must then pick a warehouse, or it's refused:

```python
class WarehouseStock:
    def keys(self):
        return ["ams", "rtm"]

    def default_key(self):
        return None

    def varying_fields(self, cls):
        return ("stock",) if issubclass(cls, Product) else ()

    def value(self, product, name, key):
        return product.stock_levels.get(key)


ProductIndex.search().for_keys(warehouse="rtm").filter(ProductIndex.stock > 0)
```

### Rules

- A field follows the sources by default (`per=None`). `per="customer_group"` names a dimension explicitly, for indexes not fed by a model. `per=False` keeps a field single.
- A field varies by one dimension at most. For price per group and currency, make keys that combine them (`wholesale_eur`).
- Keys become part of field names: lowercase letters, digits and underscores.
- A new key (a new customer group) needs a rebuild.
- Keep keys to tens, not thousands: each key is a field on every document. For a price per customer, store a price per group and apply customer deals when showing results.

## Next

- [Multiple indexes](multiple-indexes.md)
- [Security](security.md): scoping every endpoint
- [Languages](languages.md): the same idea, for languages
