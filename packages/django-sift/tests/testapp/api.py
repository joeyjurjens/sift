from rest_framework import serializers, viewsets

from django_sift.contrib.drf import (
    SearchAPIView,
    SearchCursorPagination,
    SearchFilter,
    SearchPagination,
    SearchSchema,
)
from tests.testapp.filters import ArticleFilterSet
from tests.testapp.forms import ArticleSearchForm
from tests.testapp.models import Article
from tests.testapp.search import ArticleIndex


class ArticleSerializer(serializers.ModelSerializer):
    class Meta:  # ty: ignore[incompatible-attribute-override]
        model = Article
        fields = ["id", "title", "category"]


class ArticleSearchPagination(SearchPagination):
    page_size = 2
    page_size_query_param = "size"
    max_page_size = 50


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm
    pagination_class = ArticleSearchPagination
    document_fields = "__all__"


class ArticleObjectSearchAPI(ArticleSearchAPI):
    serializer_class = ArticleSerializer
    schema = SearchSchema(operation_id_base="ArticleObjectSearch")


class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    filter_backends = [SearchFilter]
    search_index = ArticleIndex


class ArticleCursorPagination(SearchCursorPagination):
    page_size = 1


class ArticleCursorSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm
    pagination_class = ArticleCursorPagination
    document_fields = ["title"]
    schema = SearchSchema(operation_id_base="ArticleCursorSearch")


class FilteredSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm
    filterset_class = ArticleFilterSet
    document_fields = ["title"]
    schema = SearchSchema(operation_id_base="FilteredSearch")
