from django_sift.views import (
    AsyncSearchView,
    AutocompleteView,
    SearchJsonView,
    SearchView,
)

from .forms import ProductSearchForm
from .search import ProductIndex


class ProductSearchView(SearchView):
    form_class = ProductSearchForm
    template_name = "shop/search.html"
    paginate_by = 12
    load_objects = True

    def get_search(self, form):
        return (
            super()
            .get_search(form)
            .highlight(ProductIndex.name, ProductIndex.description)
        )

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


class ProductSearchJsonView(SearchJsonView):
    form_class = ProductSearchForm
    document_fields = ["name", "brand", "category", "price", "rating", "in_stock"]


class ProductAutocomplete(AutocompleteView):
    index = ProductIndex
    label_field = ProductIndex.name
    document_fields = ["brand", "category", "price"]
