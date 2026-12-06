"""Django forms that turn request parameters into searches.

The search fields wrap py-sift's parameters (``sift.params``): conversion,
validation and the request limits (text length, facet selections) are
theirs, and the fields add Django widgets, labels and error messages. A form
can be declared field by field, or generated from a ``SearchParams`` class
with ``form_for()`` so Django pages and other frameworks share one
definition.

A ``SearchForm`` only dispatches: each of its search fields applies its own
value to the search (``apply``) and, for facets, fills its own choices from
the results (``update_from``). Custom fields plug in by mixing in
``SearchInput`` and implementing those methods::

    class InStockField(SearchInput, forms.BooleanField):
        def apply(self, search, value):
            return search.filter(ProductIndex.stock > 0) if value else search

    class ProductSearchForm(SearchForm):
        q = QueryField()
        brand = FacetField(ProductIndex.brand)
        price = RangeField(ProductIndex.price)
        in_stock = InStockField(required=False)
        sort = SortField({"relevance": ("Relevance", score.desc()),
                          "cheapest": ("Cheapest first", ProductIndex.price.asc())})

        class Meta:
            index = ProductIndex

The fields are in ``fields``, the form in ``form``, generated forms in
``factories`` and the admin's adjustments to forms in ``managed``.
"""

from django_sift.forms import managed
from django_sift.forms.factories import form_for, formfield_for, searchform_factory
from django_sift.forms.fields import (
    BoundsField,
    FacetField,
    Labels,
    PeriodField,
    QueryField,
    RangedField,
    RangeField,
    RangeWidget,
    SearchInput,
    SortField,
    TermsField,
)
from django_sift.forms.form import (
    CLEAR,
    MAX_FILTERS,
    REMOVE,
    RESET,
    SearchForm,
    Selected,
)

__all__ = [
    "CLEAR",
    "MAX_FILTERS",
    "REMOVE",
    "RESET",
    "BoundsField",
    "FacetField",
    "Labels",
    "PeriodField",
    "QueryField",
    "RangeField",
    "RangeWidget",
    "RangedField",
    "SearchForm",
    "SearchInput",
    "Selected",
    "SortField",
    "TermsField",
    "form_for",
    "formfield_for",
    "managed",
    "searchform_factory",
]
