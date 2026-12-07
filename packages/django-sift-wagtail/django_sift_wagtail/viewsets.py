"""Wagtail's viewsets with listings and choosers that search with sift, for
models that have a sift index but no ``search_fields``::

    class AuthorViewSet(SnippetViewSet):
        model = Author


    register_snippet(AuthorViewSet)

They're used as Wagtail's own are; the views are in ``django_sift_wagtail.views``.
"""

from wagtail.admin.viewsets.model import ModelViewSet as WagtailModelViewSet
from wagtail.snippets.views.chooser import (
    SnippetChooserViewSet as WagtailSnippetChooserViewSet,
)
from wagtail.snippets.views.snippets import SnippetViewSet as WagtailSnippetViewSet

from django_sift_wagtail.views import (
    ChooseResultsView,
    ChooseView,
    ModelIndexView,
    SnippetIndexView,
)


class SnippetChooserViewSet(WagtailSnippetChooserViewSet):
    """A snippet chooser with a search box over the model's sift index."""

    choose_view_class = ChooseView
    choose_results_view_class = ChooseResultsView


class SnippetViewSet(WagtailSnippetViewSet):
    """A snippet's listing and chooser, searched with sift."""

    index_view_class = SnippetIndexView
    chooser_viewset_class = SnippetChooserViewSet


class ModelViewSet(WagtailModelViewSet):
    """A model's listing, searched with sift."""

    index_view_class = ModelIndexView
