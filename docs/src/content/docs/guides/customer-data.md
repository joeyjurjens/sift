---
title: Customer catalogs and per-customer values
description: Show each customer only the documents they may see, and the price or stock that applies to them.
---

B2B shops, marketplaces and member sites often show each customer something different. This page covers the two common cases:

| Need | Use |
|---|---|
| Each customer sees only some documents, such as a contract assortment or a dealer range | [A catalog filter](#customer-catalogs) |
| A value differs per customer group, warehouse or store, such as price or stock | [A dimension](#values-per-customer-group-or-warehouse) |

The two can be combined. The filter decides what a customer can see, and the dimension gives the price they pay.

## Customer catalogs

Store on each product the selections it belongs to. Then filter every search by the selections of the customer who is searching.

```python
import python_sift as sift
from python_sift.query.catalogs import EVERYONE


class ProductIndex(sift.Index):
    name = sift.TextField()
    selections = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        name = "products"

    def prepare_selections(self, product):
        # A product in no selection is visible to everyone.
        return product["selections"] or [EVERYONE]


def search_for(customer, text):
    return ProductIndex.search(text).filter(
        sift.visible_to(ProductIndex.selections, customer.selections)
    )
```

`sift.visible_to(field, selections)` matches documents in any of the given selections, and documents everyone may see. Those carry the value `EVERYONE`, which is `"*"`. A customer without selections only sees documents everyone may see.

Store assortment codes on products, such as "contract-a" or "dealers-eu", not customer ids. A product sold to 10,000 customers then has a few values, and each search filters by a few values. Which selections a customer has is up to your code, for example based on their company, contract or group.

This scales to thousands of customers. The selections are ordinary filter values, which engines answer from their indexes.

Result caching is safe with catalog filters. The filter is part of the cache key, so cached results are never shared between customers.

### Catalogs in Django

In Django, add the filter in `get_base_search()` of every view a customer searches with. A mixin keeps this in one place:

```python
import django_sift as sift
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

`customer_selections(request)` is your own function. Use the mixin on every endpoint that searches the index, including the search page, its JSON view, the autocomplete view and Django REST Framework views. See [Security](security.md#scope-searches-per-user).

### An index per customer

Some customers are large enough, or different enough, to need an index of their own. Contracts can also require separate storage. For those cases, use [partitions](multiple-indexes.md#partitions-one-index-per-value):

```python
class ProductIndex(sift.Index):
    name = sift.TextField()

    class Meta:
        name = "products"
        partitions = sift.Partitions(load_customer_codes)


ProductIndex.search("kettle").partition(customer.code)
```

In a Django view, pick the partition in `get_base_search()`:

```python
class OwnCatalog:
    def get_base_search(self):
        return super().get_base_search().partition(self.request.user.company.code)
```

A search that doesn't pick a partition is refused, so it can't read another customer's index.

You can use both approaches together. Most customers share one index with a catalog filter, and a few large ones get partitions.

## Values per customer group or warehouse

A wholesale customer pays a different price than a retail customer. Stock depends on the warehouse. sift handles this with dimensions.

A field that varies by a dimension is stored once per key, such as `price_retail` and `price_wholesale`. Each search reads the key of the customer who is searching. Filters, sorting and facets on `price` then use that customer's price.

```python
search = ProductIndex.search().for_keys(customer_group="wholesale")
search.filter(ProductIndex.price < 35)  # reads price_wholesale
search.order_by(ProductIndex.price.asc())  # cheapest for wholesale first
search.execute().hits[0].doc.price  # the wholesale price
```

### Describing the dimension

A dimension source tells sift which keys exist and how to read a value for a key. It has four methods:

```python
class GroupPrices:
    def keys(self):
        return ["retail", "wholesale", "dealer"]

    def default_key(self):
        return "retail"  # a group without its own price pays retail

    def varying_fields(self, cls):
        return ()

    def value(self, product, name, key):
        return product["prices"].get(key)
```

`keys()` returns every key. `default_key()` returns the key whose value is used when another key has none. `value()` reads one key's value from an object, without falling back.

`varying_fields(cls)` returns the attributes of `cls` that vary by this dimension. sift calls it with the class of the indexed objects, which for Django model indexes is the model. A plain `sift.Index` has no such class, so its fields name the dimension with `per=` instead.

Register the source once, at startup:

```python
from python_sift.schema import dimensions

dimensions.register("customer_group", GroupPrices())
```

Then declare which fields vary:

```python
class ProductIndex(sift.Index):
    name = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True, per="customer_group")

    class Meta:
        name = "products"
```

Suppose a product costs 40 for retail and 30 for wholesale, with no dealer price. Its document then holds `price_retail: 40`, `price_wholesale: 30` and `price_dealer: 40`. A key without a value of its own gets the default key's value when the document is indexed. Searches therefore need nothing special, and they work the same on every engine.

### Picking the key

A search reads a key from the first of these that is set:

1. `search.for_keys(customer_group="wholesale")`
2. `with dimensions.using(customer_group="wholesale"):` around code that searches, such as a background task
3. The source's optional `active_key()` method, which can read a value set by your middleware
4. The default key

### Dimensions in Django

In Django, the app that holds the values registers the source in its `AppConfig.ready()`. The source's `varying_fields()` names the model attributes that vary, so model indexes pick them up without `per=`:

```python
# pricing/search.py
from catalogue.models import Product
from pricing.models import CustomerGroup


class GroupPrices:
    def keys(self):
        return list(CustomerGroup.objects.values_list("code", flat=True))

    def default_key(self):
        return "retail"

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

The index doesn't mention customer groups. Prefetch the data `value()` reads in `get_queryset()`:

```python
@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField()
    price = sift.DecimalField(filterable=True, sortable=True)  # varies per group

    class Meta:
        model = Product

    @classmethod
    def get_queryset(cls):
        return Product.objects.prefetch_related("group_prices__group")
```

Pick the customer's key in your views:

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

### A dimension without a default

Stock has no sensible fallback. Stock in one warehouse says nothing about another. For such a dimension, return `None` from `default_key()`. A search that uses the field must then pick a key, or it is refused:

```python
class WarehouseStock:
    def keys(self):
        return ["ams", "rtm"]

    def default_key(self):
        return None

    def varying_fields(self, cls):
        return ()

    def value(self, product, name, key):
        return product["stock"].get(key)


dimensions.register("warehouse", WarehouseStock())

ProductIndex.search().for_keys(warehouse="rtm").filter(ProductIndex.stock > 0)
```

Here `ProductIndex` declares `stock = sift.IntegerField(filterable=True, per="warehouse")`.

### Rules for dimensions

The `per` argument of a field controls which dimension it varies by:

| `per=` | Meaning |
|---|---|
| `None` (the default) | Follow the registered sources. The field varies if a source names its attribute in `varying_fields()`. |
| `"customer_group"` | Vary by this dimension |
| `False` | Never vary |

A field varies by at most one dimension. For a price per customer group and per currency, use keys that combine both, such as `wholesale_eur`.

Keys become part of field names, so they may only contain lowercase letters, digits and underscores.

A new key, such as a new customer group, needs a rebuild.

Keep the number of keys to tens, not thousands. Each key adds a field to every document. For a price per customer, store a price per customer group and apply customer-specific deals when you show the results.

## See also

- [Multiple indexes](multiple-indexes.md)
- [Security](security.md), for limiting every endpoint
- [Languages](languages.md), which use the same approach for translations
