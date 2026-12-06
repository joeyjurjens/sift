from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet

from django_sift_wagtail.views import SiftIndexView
from tests.site.models import Notice, Product


class ProductViewSet(SnippetViewSet):
    model = Product
    index_view_class = SiftIndexView


register_snippet(Notice)
register_snippet(ProductViewSet)
