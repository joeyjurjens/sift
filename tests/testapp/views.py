from django_sift.views import (
    AsyncSearchJsonView,
    AsyncSearchView,
    SearchJsonView,
    SearchView,
)

from .forms import ArticleSearchForm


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
