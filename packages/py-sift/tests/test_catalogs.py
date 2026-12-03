"""Customer catalogs on one shared index: products list their selections,
and a customer's searches are filtered to its own."""

import sift
from sift.backends.handler import backends


class Products(sift.Index):
    name = sift.TextField(searchable=True)
    selections = sift.ListField(sift.KeywordField(), filterable=True)

    class Meta:
        name = "catalogs_products"

    @classmethod
    def restrict(cls, search, request):
        return search.filter(sift.visible_to(cls.selections, request["selections"]))


ROWS = [
    {"id": "1", "name": "Widget", "selections": ["*"]},
    {"id": "2", "name": "Widget pro", "selections": ["contract-a"]},
    {"id": "3", "name": "Widget max", "selections": ["dealers-eu"]},
]


def test_each_customer_finds_its_selections_and_everyones():
    backend = backends["default"]
    backend.setup(Products)
    backend.upsert(Products, Products.prepare_many(ROWS)).wait()

    def found(selections):
        search = Products.search_for({"selections": selections}).query("widget")
        return sorted(hit.id for hit in search.execute())

    assert found(["contract-a"]) == ["1", "2"]
    assert found(["contract-a", "dealers-eu"]) == ["1", "2", "3"]
    assert found([]) == ["1"], "no selections: what everyone may see"
