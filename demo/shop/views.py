from django_sift.views import (
    AsyncSearchView,
    AutocompleteView,
    SearchJsonView,
    SearchView,
)

from .forms import ProductSearchForm
from .sift import ProductIndex


class Highlighted:
    """Both pages mark matches in the name and description."""

    paginate_by = 12

    def get_search(self, form):
        return (
            super()  # ty: ignore[missing-attribute]
            .get_search(form)
            .highlight(ProductIndex.name, ProductIndex.description)
        )


class ProductSearchView(Highlighted, SearchView):
    form_class = ProductSearchForm
    template_name = "shop/search.html"
    load_objects = True

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Pair each hit (score, highlights) with its product, in hit order.
        products = {
            str(product.pk): product for product in context.get("object_list", [])
        }
        context["rows"] = [(hit, products.get(hit.id)) for hit in context["hits"]]
        return context


class AsyncProductSearchView(AsyncSearchView, ProductSearchView):
    """The same page, served by the async view (works under runserver too)."""


class ProductSearchJsonView(Highlighted, SearchJsonView):
    """What the JSON mode page renders: the same search as the HTML page."""

    form_class = ProductSearchForm
    document_fields = [
        "name",
        "description",
        "brand",
        "category",
        "price",
        "rating",
        "in_stock",
        "tags",
    ]


class ProductAutocomplete(AutocompleteView):
    """The search box's suggestions: what they show is set up in the search
    console (Search pages → Shop search → Search suggestions)."""

    form_class = ProductSearchForm


class ConfiguredSearchView(Highlighted, SearchView):
    """No form in code: the form follows the index's configuration in the
    admin (field settings, added fields), so new facets appear here at once."""

    index = ProductIndex
    template_name = "shop/configured.html"
