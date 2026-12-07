# Values per customer group, warehouse or store

Some values depend on who's asking: a wholesale customer pays another price than a retail one, stock depends on the warehouse that ships, each store has its own price list. sift stores such a field once per key (`price_retail`, `price_wholesale`) and every search reads the key of the customer searching, so filtering, sorting and facets on `price` are right for them.

The package that holds the values (your pricing app, an ERP integration) tells sift about them once, through a **dimension source**; indexes then follow it without naming groups or warehouses. Same idea as [languages](languages.md), which are a dimension with their own needs.

## Example: prices per customer group

Say the project keeps prices in a table per group:

```python
# pricing/models.py
class CustomerGroup(models.Model):
    code = models.SlugField(unique=True)  # "retail", "wholesale", "dealer"


class GroupPrice(models.Model):
    product = models.ForeignKey(
        "catalogue.Product", related_name="group_prices", on_delete=models.CASCADE
    )
    group = models.ForeignKey(CustomerGroup, on_delete=models.CASCADE)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
```

The pricing app tells sift which groups exist and how to read a product's price for one, with four methods:

```python
# pricing/search.py
from catalogue.models import Product
from pricing.models import CustomerGroup


class GroupPrices:
    def keys(self):
        return list(
            CustomerGroup.objects.values_list("code", flat=True)
        )  # ["retail", "wholesale", "dealer"]

    def default_key(self):
        return "retail"  # a group without its own price pays retail

    def varying_fields(self, cls):
        return ("price",) if issubclass(cls, Product) else ()

    def value(self, product, name, key):
        # Prefetch group_prices in the index's queryset to avoid a query per product.
        found = next(
            (p for p in product.group_prices.all() if p.group.code == key), None
        )
        return found.amount if found else None
```

```python
# pricing/apps.py
class PricingConfig(AppConfig):
    name = "pricing"

    def ready(self):
        import sift.schema.dimensions
        from pricing.search import GroupPrices

        sift.schema.dimensions.register("customer_group", GroupPrices())
```

The index doesn't mention groups; the views pick the customer's group:

```python
# catalogue/sift.py
@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField(searchable=True)
    price = sift.DecimalField(
        filterable=True, sortable=True
    )  # per group: the source says so

    class Meta:
        model = Product

    @classmethod
    def get_queryset(cls):
        return Product.objects.prefetch_related("group_prices__group")


# catalogue/views.py
class CustomerPrices:
    """For every view a customer searches with: the page, its JSON, autocomplete."""

    def get_base_search(self):
        group = getattr(self.request.user, "customer_group", None)
        return (
            super()
            .get_base_search()
            .for_keys(customer_group=group.code if group else "retail")
        )


class ProductSearch(CustomerPrices, SearchView):
    form_class = ProductSearchForm
```

What's stored, for a product priced 40 retail and 30 wholesale, and none for dealers:

```python
>>> list(ProductIndex.get_fields())
['name', 'price_retail', 'price_wholesale', 'price_dealer']
>>> ProductIndex.prepare(kettle).data
{'name': 'Copper kettle', 'price_retail': 40, 'price_wholesale': 30, 'price_dealer': 40}
```

`price_dealer` holds the retail price: a key without a value of its own gets the default's **when indexing**, so filters and sorting need nothing special at search time and work alike on every engine.

Searches keep saying `price`:

```python
# For a wholesale customer:
search = ProductIndex.search().for_keys(customer_group="wholesale")
search.filter(ProductIndex.price < 35)  # reads price_wholesale
search.order_by(ProductIndex.price.asc())  # cheapest for them first
search.execute().hits[0].doc.price  # their price

ProductIndex.search().for_keys(customer_group="dealer")  # another group, explicitly
```

Search forms (a price range, price buckets, sorting by price) build on the view's base search, so with the mixin on each view a customer searches with (the page, its JSON, the DRF view), every visitor sees and filters on their own prices.

## Stock per warehouse: a dimension without a default

```python
class WarehouseStock:
    def keys(self):
        return ["ams", "rtm"]

    def default_key(self):
        return None  # stock is where it is: no fallback

    def varying_fields(self, cls):
        return ("stock",) if issubclass(cls, Product) else ()

    def value(self, product, name, key):
        return product.stock_levels.get(key)  # however you keep it


sift.schema.dimensions.register("warehouse", WarehouseStock())
```

A search that uses `stock` must pick a warehouse (`search.for_keys(warehouse="rtm")`, e.g. the visitor's nearest, in the view); one that doesn't is refused with a message saying so, rather than reading some warehouse's stock. Searches that don't touch `stock` need no warehouse.

## Choosing the key

- **Picked:** `search.for_keys(customer_group="wholesale")`, usually in the view's `get_base_search()` for the request's customer.
- **Else `sift.schema.dimensions.using(customer_group="wholesale")`** around code that searches (a management command, a task).
- **Else the source's `active_key()`**, if it has one (optional fifth method, `sift.schema.dimensions.ActiveKey`, e.g. reading a request-local value your middleware sets).
- **Else the default key**; a dimension without one must be picked when used.

## Fields and indexes

- A field follows the sources by itself (`per=None`, the default): it's stored per key when a source says the indexed class's attribute varies. `per="customer_group"` names a dimension explicitly, for indexes not fed by a model; `per=False` keeps a field single whatever the sources say.
- A field varies by one dimension at most; price per group *and* currency would be a dimension whose keys combine them (`wholesale_eur`).
- Keys are part of field names: lowercase letters, digits and underscores. A new key (a new customer group) means a rebuild, so the index stores its values.

## When to use what

| Need | Use |
|---|---|
| A value differs per customer group, warehouse, store | A dimension (this page): one document, a field per key |
| Each customer sees only some products | [Customer catalogs](customer-catalogs.md): a filter on selections |
| Both | Both: selections filter what's visible, a dimension gives the price |
| Thousands of keys (a price per customer) | Not a dimension (thousands of fields): price per group, and apply customer-specific deals when showing results |

**Costs.** No extra requests: a field name chosen per search. Documents carry a field per key, so keep keys to tens, not thousands.
