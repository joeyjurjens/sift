"""Wagtail admin listings searched with sift, for models that don't inherit
modelsearch's ``Indexed``: a model with a sift index is searchable in the
admin as it is, in a snippet's listing or a ``ModelViewSet``'s.

    class ProductViewSet(SnippetViewSet):
        model = Product
        index_view_class = SnippetIndexView


    class SupplierViewSet(ModelViewSet):
        model = Supplier
        index_view_class = ModelIndexView

Wagtail only uses a search backend for ``Indexed`` models (those already
search with sift, through ``WAGTAILSEARCH_BACKENDS``); other models'
listings filter with ``icontains`` in the database. With these views they
search the model's sift index instead.
"""

from functools import cached_property
from typing import Any, cast

from django.db.models import QuerySet

from modelsearch.backends import get_search_backend, import_backend
from modelsearch.conf import get_app_config
from wagtail.admin.views.generic.models import IndexView as WagtailModelIndexView
from wagtail.snippets.views.snippets import IndexView as WagtailSnippetIndexView

from django_sift_modelsearch import indexes
from django_sift_modelsearch.backend import SearchBackend


def search_backend() -> SearchBackend:
    """The project's sift backend from ``WAGTAILSEARCH_BACKENDS``, with its
    options (``CANDIDATES``, ``USING``): the default when it's sift's, else
    the first entry that is; plain sift when none is (the project searches
    its ``Indexed`` models another way)."""
    default = get_search_backend()
    if isinstance(default, SearchBackend):
        return default
    for alias, params in get_app_config().get_search_backend_config().items():
        # Some backends are factories rather than classes (the database's).
        found = import_backend(params["BACKEND"])
        if isinstance(found, type) and issubclass(found, SearchBackend):
            return cast(SearchBackend, get_search_backend(alias))
    return SearchBackend({})


class SearchMixin:
    """For an admin listing view: search with the model's sift index."""

    model: Any
    search_query: str
    is_searching: bool
    is_explicitly_ordered: bool

    @cached_property
    def is_searchable(self) -> bool:
        if indexes.index_for(self.model) is not None:
            return True
        return bool(super().is_searchable)  # ty: ignore[missing-attribute]

    def search_queryset(self, queryset: QuerySet[Any]) -> Any:
        index = indexes.index_for(queryset.model)
        if not self.is_searching or index is None:
            return super().search_queryset(queryset)  # ty: ignore[missing-attribute]
        backend = search_backend()
        typing = any(
            getattr(field, "autocomplete", False)
            for field in index.get_fields().values()
        )
        run = backend.autocomplete if typing else backend.search
        return run(
            self.search_query,
            queryset,
            order_by_relevance=not self.is_explicitly_ordered,
        )


class SnippetIndexView(SearchMixin, WagtailSnippetIndexView):
    """A snippet listing searched with sift."""


class ModelIndexView(SearchMixin, WagtailModelIndexView):
    """A ``ModelViewSet`` listing searched with sift."""
