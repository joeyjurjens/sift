from typing import Any

from wagtail.models import Locale

import django_sift as sift
from django_sift.views import AutocompleteView, SearchView

from .forms import ArticleSearchForm, PageIndex
from .models import ArticlePage


class LiveArticles:
    """What visitors may find, decided by Wagtail (live articles in their
    language), searched by sift: drafts and unpublished pages are indexed
    for Wagtail's admin, but never reach the site's search. One mixin for
    the page and its suggestions, so they can't disagree."""

    def get_base_search(self) -> Any:
        live = ArticlePage.objects.live().filter(locale=Locale.get_active())
        return (
            super()  # ty: ignore[missing-attribute]
            .get_base_search()
            .filter(sift.in_queryset(live))
        )


class ArticleSearchView(LiveArticles, SearchView):
    form_class = ArticleSearchForm
    template_name = "journal/search.html"
    load_objects = True
    paginate_by = 10

    def get_search(self, form):
        return (
            super()
            .get_search(form)
            # Short fields come back whole, the body as fragments around matches.
            .highlight(PageIndex.title, PageIndex.intro, PageIndex.body, snippets=True)
        )

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        # Each hit (score, highlights) with its page, as its own type.
        pages = {str(page.pk): page for page in context.get("object_list", [])}
        context["rows"] = [
            (hit, pages[hit.id]) for hit in context["hits"] if hit.id in pages
        ]
        return context


class ArticleAutocomplete(LiveArticles, AutocompleteView):
    """The search box's suggestions, as the form's code says
    (``ArticleSearchForm.Meta.suggestions``)."""

    form_class = ArticleSearchForm
