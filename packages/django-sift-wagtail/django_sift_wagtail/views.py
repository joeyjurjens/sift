"""Wagtail admin listings searched with sift, for models that don't inherit
modelsearch's ``Indexed``: a snippet with a sift index is searchable in
the admin as it is.

    class ProductViewSet(SnippetViewSet):
        model = Product
        index_view_class = SiftIndexView

Wagtail only uses a search backend for ``Indexed`` models; other models'
listings filter with ``icontains`` in the database. With this view they
search the model's sift index instead.
"""

from functools import cached_property
from typing import Any

from django.db.models import QuerySet

from wagtail.snippets.views.snippets import IndexView

from django_sift_modelsearch import indexes
from django_sift_modelsearch.backend import SiftSearchBackend


class SiftSearchMixin:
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
        backend = SiftSearchBackend({})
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


class SiftIndexView(SiftSearchMixin, IndexView):
    """A snippet listing searched with sift."""
