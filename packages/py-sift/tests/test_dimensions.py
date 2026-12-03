"""Dimensions: a value per customer group or warehouse, from the package
that holds them, read in the request's key."""

from decimal import Decimal

import pytest

import sift
from sift import dimensions, indexing
from sift.exceptions import ConfigurationError


class Product:
    def __init__(self, id, name, prices, stock):
        self.id, self.name, self.prices, self.stock = id, name, prices, stock


class GroupPrices:
    def keys(self):
        return ["retail", "wholesale"]

    def default_key(self):
        return "retail"

    def varying_fields(self, cls):
        return ("price",) if cls is Product else ()

    def value(self, obj, name, key):
        return obj.prices.get(key)


class WarehouseStock:
    def keys(self):
        return ["ams", "rtm"]

    def default_key(self):
        return None  # no fallback: stock is where it is

    def varying_fields(self, cls):
        return ("stock",) if cls is Product else ()

    def value(self, obj, name, key):
        return obj.stock.get(key)


class Shop(sift.Index):
    name = sift.TextField(searchable=True)
    price = sift.DecimalField(filterable=True, sortable=True)
    stock = sift.IntegerField(null=True, filterable=True)
    list_price = sift.DecimalField(null=True, per=False, source="price")

    class Meta:
        name = "dimensions_shop"

    @classmethod
    def translated_class(cls):
        return Product

    @classmethod
    def get_documents(cls):
        return [
            Product(1, "Kettle", {"retail": 40, "wholesale": 30}, {"ams": 5, "rtm": 0}),
            Product(
                2, "Lamp", {"retail": 25}, {"ams": 0, "rtm": 3}
            ),  # no wholesale price
        ]

    @classmethod
    def restrict(cls, search, request):
        return search.within(customer_group=request["group"])


@pytest.fixture(autouse=True)
def sources():
    dimensions.register("customer_group", GroupPrices())
    dimensions.register("warehouse", WarehouseStock())
    yield
    dimensions.register("customer_group", None)
    dimensions.register("warehouse", None)


def test_a_field_per_key_with_the_default_filled_in():
    fields = Shop.get_fields()
    assert {"price_retail", "price_wholesale", "stock_ams", "stock_rtm"} <= set(fields)
    assert "price" not in fields and "list_price" in fields, "per=False stays one field"
    lamp = Shop.prepare(Shop.get_documents()[1]).data
    assert lamp["price_wholesale"] == 25, "no wholesale price: the retail one"


def test_searches_read_their_customer_groups_price():
    indexing.rebuild(Shop)
    wholesale = Shop.search_for({"group": "wholesale"})
    cheap = wholesale.filter(Shop.price < Decimal("28")).execute()
    assert [hit.doc.name for hit in cheap] == ["Lamp"]
    ordered = wholesale.order_by(Shop.price.desc()).execute()
    assert [(hit.doc.name, hit.doc.price) for hit in ordered] == [
        ("Kettle", 30),
        ("Lamp", 25),
    ]
    # No group picked: the default's prices.
    assert Shop.search().filter(Shop.price < Decimal("28")).execute().total == 1
    with dimensions.using(customer_group="wholesale"):
        assert Shop.search().filter(Shop.price < Decimal("35")).execute().total == 2
    indexing.clear(Shop)


def test_a_dimension_without_default_must_be_picked_when_used():
    indexing.rebuild(Shop)
    # Not touching stock: fine without a warehouse.
    assert Shop.search().query("kettle").execute().total == 1
    with pytest.raises(ConfigurationError, match="pick a warehouse"):
        Shop.search().filter(Shop.stock > 0).execute()
    in_stock = Shop.search().within(warehouse="rtm").filter(Shop.stock > 0).execute()
    assert [hit.doc.name for hit in in_stock] == ["Lamp"]
    indexing.clear(Shop)


def test_a_field_can_name_its_dimension():
    class Named(sift.Index):
        price = sift.DecimalField(filterable=True, per="customer_group")

        class Meta:
            name = "dimensions_named"

    assert {"price_retail", "price_wholesale"} <= set(Named.get_fields())

    class Unknown(sift.Index):
        price = sift.DecimalField(per="currency")

        class Meta:
            name = "dimensions_unknown"

    with pytest.raises(ConfigurationError, match="no source is registered"):
        Unknown.get_fields()


def test_keys_must_be_safe_in_field_names():
    class Bad(GroupPrices):
        def keys(self):
            return ["Retail EU"]

    dimensions.register("customer_group", Bad())
    with pytest.raises(ConfigurationError, match="lowercase"):
        Shop.get_fields()
