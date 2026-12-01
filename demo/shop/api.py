from rest_framework import serializers, viewsets

from django_sift.contrib.drf import SearchAPIView, SearchFilter, SearchPagination

from .filters import ProductFilterSet
from .forms import ProductSearchForm
from .models import Product
from .search import ProductIndex


class ProductSerializer(serializers.ModelSerializer):
    brand = serializers.StringRelatedField()
    category = serializers.StringRelatedField()

    class Meta:  # ty: ignore[incompatible-attribute-override]
        model = Product
        fields = ["id", "name", "brand", "category", "price", "rating", "stock"]


class ProductSearchPagination(SearchPagination):
    page_size = 10
    page_size_query_param = "size"
    max_page_size = 50


class ProductSearchAPI(SearchAPIView):
    """Search with facets, using the same form as the HTML page."""

    form_class = ProductSearchForm
    filterset_class = ProductFilterSet
    pagination_class = ProductSearchPagination
    serializer_class = ProductSerializer


class ProductViewSet(viewsets.ReadOnlyModelViewSet):
    """A normal model viewset; SearchFilter adds ?q= full-text search."""

    queryset = Product.objects.select_related("brand", "category")
    serializer_class = ProductSerializer
    filter_backends = [SearchFilter]
    search_index = ProductIndex
