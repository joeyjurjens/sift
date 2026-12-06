from wagtail.models import Locale, Page

import django_sift as sift
from django_sift.views import SearchView
from django_sift_modelsearch.indexes import index_of

PageIndex = index_of(Page)


class SiteSearchView(SearchView):
    """The site's search page, as the docs show it: Wagtail scopes, sift searches."""

    index = PageIndex
    template_name = "site/search.html"
    load_objects = True

    def get_base_search(self, form):
        # restrict() first, as search_for(request) does; then Wagtail's scope.
        live = Page.objects.live().filter(locale=Locale.get_active())
        return super().get_base_search(form).filter(sift.in_queryset(live))
