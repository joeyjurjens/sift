"""Static checks for the public API, run by ``ty check`` (never executed).

Lines marked with ``# ty: ignore[...]`` must keep failing: the project
treats unused ignore comments as errors, so if the type checker stops
catching one of these mistakes, CI fails.
"""

import datetime as dt
from typing import assert_type

import python_sift as sift
from python_sift.query.nodes import Compare


class Maker(sift.Object):
    name = sift.KeywordField(filterable=True)
    country = sift.KeywordField(null=True, filterable=True)


class Variant(sift.Object):
    color = sift.KeywordField(filterable=True)
    stock = sift.IntegerField(filterable=True)


class ShopIndex(sift.Index):
    title = sift.TextField()
    brand = sift.KeywordField(filterable=True)
    price = sift.IntegerField(filterable=True, sortable=True)
    released = sift.DateTimeField(filterable=True)
    tags = sift.ListField(sift.KeywordField(), filterable=True)
    rating = sift.FloatField(null=True, filterable=True)
    subtitle = sift.TextField(null=True)
    maker = sift.ObjectField(Maker, null=True)
    origin = sift.ObjectField(Maker)
    variants = sift.NestedField(Variant)

    class Meta:
        name = "shop"


def valid_usage() -> None:
    assert_type(ShopIndex.brand == "acme", Compare)
    assert_type(ShopIndex.price >= 10, Compare)
    assert_type(ShopIndex.tags == "sale", Compare)
    assert_type(ShopIndex.price, sift.IntegerField)
    assert_type(ShopIndex.title.boosted(2), sift.FieldBoost)

    ShopIndex.search("boots", fields=[ShopIndex.title.boosted(2), ShopIndex.brand])
    ShopIndex.released.histogram(interval=sift.CalendarInterval.MONTH)

    results = (
        ShopIndex.search("boots")
        .filter(ShopIndex.brand == "acme", ShopIndex.price < 100)
        .execute()
    )
    assert_type(results, sift.Results[ShopIndex])
    for hit in results:
        assert_type(hit.doc, ShopIndex)
        assert_type(hit.doc.title, str)
        assert_type(hit.doc.price, int)
        assert_type(hit.doc.tags, list[str])
        assert_type(hit.doc.rating, float | None)
        assert_type(hit.doc.subtitle, str | None)
    assert_type(ShopIndex.rating >= 4.5, Compare)
    assert_type(ShopIndex.maker.name == "acme", Compare)
    assert_type(ShopIndex.variants.stock > 0, Compare)
    ShopIndex.variants.match(
        (ShopIndex.variants.color == "red") & (ShopIndex.variants.stock > 0)
    )
    for hit in results:
        maker = hit.doc.maker
        assert_type(maker, Maker | None)
        assert_type(hit.doc.origin, Maker)
        if maker is not None:
            assert_type(maker.name, str)
            assert_type(maker.country, str | None)
        for variant in hit.doc.variants:
            assert_type(variant.stock, int)
    assert_type(ShopIndex.rating, sift.FloatField[float | None])


def caught_mistakes() -> None:
    ShopIndex.prise  # ty: ignore[missing-attribute]
    ShopIndex.search().filter(ShopIndex.price >= "cheap")  # ty: ignore[unsupported-operator]
    ShopIndex.search().filter(ShopIndex.released < dt.date(2026, 1, 1))  # ty: ignore[unsupported-operator]
    ShopIndex.search().filter(ShopIndex.title == "boots")  # ty: ignore[invalid-argument-type]
    ShopIndex.brand.histogram(interval=10)  # ty: ignore[missing-attribute]
    ShopIndex.price.startswith("1")  # ty: ignore[missing-attribute]
    ShopIndex.released.histogram(interval=10)  # ty: ignore[invalid-argument-type]
    ShopIndex.price.histogram(interval=sift.CalendarInterval.MONTH)  # ty: ignore[invalid-argument-type]
    ShopIndex.search("boots", fields=["title"])  # ty: ignore[invalid-argument-type]
    ShopIndex.search().filter(ShopIndex.rating >= None)  # ty: ignore[unsupported-operator]
    ShopIndex.maker.nmae  # ty: ignore[missing-attribute]
    ShopIndex.search().filter(ShopIndex.variants.stock > "lots")  # ty: ignore[unsupported-operator]
