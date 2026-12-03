from django import forms
from django.urls import reverse_lazy

import django_sift as sift
from django_sift.forms import (
    FacetField,
    QueryField,
    RangeField,
    SearchForm,
    SearchInput,
    SortField,
)

from .sift import ProductIndex


class TopRatedField(SearchInput, forms.BooleanField):
    """A custom search field: one checkbox that adds a filter."""

    def apply(self, search, value):
        return search.filter(ProductIndex.rating >= 4.5) if value else search


class ProductSearchForm(SearchForm):
    q = QueryField(label="Search", autocomplete_url=reverse_lazy("autocomplete"))
    category = FacetField(ProductIndex.category)
    brand = FacetField(
        ProductIndex.brand, widget_options={"visible": 5, "search": "always"}
    )
    tags = FacetField(ProductIndex.tags, size=12, widget_options={"visible": 6})
    in_stock = FacetField(
        ProductIndex.in_stock,
        label="Availability",
        labels={True: "In stock", False: "Sold out"},
    )
    price = RangeField(ProductIndex.price)
    top_rated = TopRatedField(required=False, label="Rated 4.5 or more")
    sort = SortField(
        {
            "relevance": (
                "Best match",
                (sift.score.desc(), ProductIndex.rating.desc()),
            ),
            "price": ("Price, low to high", ProductIndex.price.asc()),
            "-price": ("Price, high to low", ProductIndex.price.desc()),
            "newest": ("Newest", ProductIndex.released.desc()),
            "rating": ("Top rated", ProductIndex.rating.desc()),
        }
    )

    class Meta:
        index = ProductIndex
        # The admin can adjust this form on top of the code: Search forms tab.
        manageable = True
        key = "shop.products"
        title = "Shop search"
        locked = ["q", "sort"]
