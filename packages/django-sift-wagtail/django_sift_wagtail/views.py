"""Wagtail admin listings and choosers searched with sift, for models that
don't inherit modelsearch's ``Indexed``: a model with a sift index is
searchable in the admin as it is.

Wagtail only uses a search backend for ``Indexed`` models (those already
search with sift, through ``WAGTAILSEARCH_BACKENDS``). Other models'
listings filter their ``search_fields`` with ``icontains`` in the
database, and their snippet choosers have no search box. These views
search the model's sift index instead. ``django_sift_wagtail.viewsets``
puts them together.
"""

from functools import cached_property
from typing import Any, cast

from django import forms
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _

from modelsearch.backends import get_search_backend, import_backend
from modelsearch.conf import get_app_config
from modelsearch.index import class_is_indexed
from wagtail.admin.views.generic.models import IndexView as WagtailModelIndexView
from wagtail.snippets.views.chooser import ChooseResultsView as WagtailResultsView
from wagtail.snippets.views.chooser import ChooseView as WagtailChooseView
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


def search(
    backend: SearchBackend,
    queryset: QuerySet[Any],
    query: str,
    *,
    fields: list[str] | None = None,
    order_by_relevance: bool = True,
) -> Any:
    """``queryset`` searched for ``query`` in its model's sift index: as you
    type when the index has ``autocomplete=True`` fields, as Wagtail's own
    listings do for ``AutocompleteField``, else by whole words."""
    index = indexes.index_of(queryset.model)
    typing = any(
        getattr(field, "autocomplete", False) for field in index.get_fields().values()
    )
    run = backend.autocomplete if typing else backend.search
    return run(query, queryset, fields=fields, order_by_relevance=order_by_relevance)


class SearchMixin:
    """For a Wagtail admin listing view: search with the model's sift index.

    Honours the view's ``search_fields`` (the index fields to search; all
    searchable ones when unset) and ``search_backend_name``: a sift backend
    of that name, or the project's sift backend for ``"default"``. Without
    a backend name, or with another kind of backend, the listing searches
    as Wagtail's would."""

    model: Any
    search_query: str
    search_fields: list[str] | None
    search_backend_name: str | None
    is_searching: bool
    is_explicitly_ordered: bool
    index_results_url: str | None
    search_url: str | None

    def get_search_backend(self) -> SearchBackend | None:
        name = self.search_backend_name
        if not name:
            return None
        if name == "default":
            return search_backend()
        found = get_search_backend(name)
        return found if isinstance(found, SearchBackend) else None

    @cached_property
    def is_searchable(self) -> bool:
        if indexes.index_for(self.model) is None or self.get_search_backend() is None:
            return bool(super().is_searchable)  # ty: ignore[missing-attribute]
        # Wagtail needs the results view to search in.
        return bool(self.index_results_url or self.search_url)

    def search_queryset(self, queryset: QuerySet[Any]) -> Any:
        backend = self.get_search_backend()
        if (
            not self.is_searching
            or backend is None
            or indexes.index_for(queryset.model) is None
        ):
            return super().search_queryset(queryset)  # ty: ignore[missing-attribute]
        return search(
            backend,
            queryset,
            self.search_query,
            fields=self.search_fields or None,
            order_by_relevance=not self.is_explicitly_ordered,
        )


class SnippetIndexView(SearchMixin, WagtailSnippetIndexView):
    """A snippet listing searched with sift."""


class ModelIndexView(SearchMixin, WagtailModelIndexView):
    """A ``ModelViewSet`` listing searched with sift."""


class SearchFilter(forms.Form):
    """A chooser's search box, searching the model's sift index."""

    q = forms.CharField(
        label=_("Search term"),
        widget=forms.TextInput(attrs={"placeholder": _("Search")}),
        required=False,
    )

    def filter(self, objects: QuerySet[Any]) -> Any:
        objects = super().filter(objects)  # ty: ignore[missing-attribute]
        query = self.cleaned_data.get("q")
        if query:
            objects = search(search_backend(), objects, query)
            self.is_searching = True
            self.search_query = query
        return objects


class ChooserSearchMixin:
    """For a Wagtail chooser view: a search box over the model's sift index
    when Wagtail offers none (the model isn't ``Indexed``)."""

    model_class: Any
    filter_form_class: type[forms.Form] | None

    def get_filter_form_class(self) -> type[forms.Form]:
        found = super().get_filter_form_class()  # ty: ignore[missing-attribute]
        model = self.model_class
        if (
            self.filter_form_class
            or model is None
            or class_is_indexed(model)
            or indexes.index_for(model) is None
        ):
            return found
        return type("FilterForm", (SearchFilter, found), {})


class ChooseView(ChooserSearchMixin, WagtailChooseView):
    """A snippet chooser searched with sift."""


class ChooseResultsView(ChooserSearchMixin, WagtailResultsView):
    """A snippet chooser's results, searched with sift."""
