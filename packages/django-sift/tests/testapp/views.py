from django_sift.views import (
    AsyncAutocompleteView,
    AsyncFacetValuesView,
    AsyncSearchJsonView,
    AsyncSearchView,
    AutocompleteView,
    FacetValuesView,
    SearchJsonView,
    SearchView,
)
from tests.testapp.filters import ArticleFilterSet
from tests.testapp.forms import (
    ArticleSearchForm,
    LongFacetForm,
    ManagedArticleForm,
    RankedArticleForm,
)
from tests.testapp.sift import ArticleIndex


class ArticleSearchView(SearchView):
    form_class = ArticleSearchForm
    template_name = "testapp/search.html"
    paginate_by = 2
    load_objects = True


class AsyncArticleSearchView(AsyncSearchView):
    form_class = ArticleSearchForm
    template_name = "testapp/search.html"
    paginate_by = 2
    load_objects = True


class ArticleSearchJsonView(SearchJsonView):
    form_class = ArticleSearchForm
    document_fields = ["title", "category"]


class UnconfiguredJsonView(SearchJsonView):
    form_class = ArticleSearchForm


class AsyncArticleSearchJsonView(AsyncSearchJsonView):
    form_class = ArticleSearchForm
    document_fields = "__all__"


class ArticleAutocomplete(AutocompleteView):
    index = ArticleIndex
    label_field = ArticleIndex.title
    document_fields = ["category"]


class AsyncArticleAutocomplete(AsyncAutocompleteView):
    index = ArticleIndex
    label_field = "title"


class FilteredJsonView(SearchJsonView):
    form_class = ArticleSearchForm
    filterset_class = ArticleFilterSet
    document_fields = ["title"]


class LiveSearchView(ArticleSearchView):
    template_name = "testapp/live.html"


class RankedSearchView(ArticleSearchView):
    form_class = RankedArticleForm


class PopularFirstView(ArticleSearchView):
    """Popular articles ranked higher, in the view rather than its form: only
    the view's own search shows it (for the checks' tests)."""

    def get_base_search(self, form):
        return super().get_base_search(form).boost(ArticleIndex.views)


class LiveWidgetsView(ArticleSearchView):
    form_class = LongFacetForm
    template_name = "testapp/live_widgets.html"


class ArticleFacetValuesView(FacetValuesView):
    form_class = ArticleSearchForm


class AsyncArticleFacetValuesView(AsyncFacetValuesView):
    form_class = ArticleSearchForm


class PagedJsonView(SearchJsonView):
    """Two hits a page, for the browser tests' JSON form page."""

    form_class = ArticleSearchForm
    document_fields = ["title", "category"]
    paginate_by = 2


class ConfiguredSearchView(SearchView):
    """No form class: the index's configured form."""

    index = ArticleIndex
    template_name = "testapp/search.html"


class ConfiguredJsonView(SearchJsonView):
    index = ArticleIndex
    document_fields = ["title", "category"]


class ManagedSearchView(SearchView):
    form_class = ManagedArticleForm
    template_name = "testapp/search.html"


class ManagedJsonView(SearchJsonView):
    form_class = ManagedArticleForm
    document_fields = ["title", "category", "views"]
