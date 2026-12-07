"""The console's field list with object and nested fields."""

import python_sift as sift
from django_sift import configuration
from django_sift.console.fields import FieldList, FieldSummary


class Maker(sift.Object):
    name = sift.KeywordField(filterable=True)


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True, facetable=True)
    stock = sift.IntegerField(filterable=True, sortable=True)


class Products(sift.Index):
    title = sift.TextField()
    maker = sift.ObjectField(Maker, null=True)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "nested_console_products"


def summaries():
    return [
        FieldSummary(name, "", "", "code")
        for name, declared in Products._fields.items()
        if configuration.editable(declared)
    ]


def test_smallest_and_largest_values_follow_their_sub_field():
    names = [summary.name for summary in summaries()]
    assert "variants_stock_min" not in names
    assert "variants.stock" in names


def test_sub_fields_show_under_their_object_or_nested_field():
    found = summaries()
    page = FieldList()
    page.index = Products
    page._under_objects(found)
    rows = {summary.name: summary for summary in found}
    assert (rows["title"].group, rows["title"].short) == ("", "")
    assert (rows["maker.name"].group, rows["maker.name"].short) == ("maker", "name")
    assert rows["variants.color"].group == "variants"
    assert "each kept whole" in rows["variants.color"].group_kind
    assert rows["maker.name"].group_kind == "object"
