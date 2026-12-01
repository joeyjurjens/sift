from rest_framework import serializers, viewsets

from django_sift.contrib.drf import SearchAPIView, SearchFilter

from .forms import ArticleSearchForm
from .models import Article
from .search import ArticleIndex


class ArticleSerializer(serializers.ModelSerializer):
    class Meta:  # ty: ignore[incompatible-attribute-override]
        model = Article
        fields = ["id", "title", "category"]


class ArticleSearchAPI(SearchAPIView):
    form_class = ArticleSearchForm
    paginate_by = 2
    page_size_query_param = "size"


class ArticleObjectSearchAPI(ArticleSearchAPI):
    serializer_class = ArticleSerializer


class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
    queryset = Article.objects.all()
    serializer_class = ArticleSerializer
    filter_backends = [SearchFilter]
    search_index = ArticleIndex
