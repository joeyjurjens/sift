from wagtail import hooks
from wagtail.admin.viewsets.model import ModelViewSet
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet

from django_sift_wagtail.views import SiftIndexView, SiftModelIndexView
from tests.site.models import Notice, Product, Region, Supplier


class ProductViewSet(SnippetViewSet):
    model = Product
    index_view_class = SiftIndexView


register_snippet(Notice)
register_snippet(ProductViewSet)


class SupplierViewSet(ModelViewSet):
    model = Supplier
    index_view_class = SiftModelIndexView
    icon = "group"
    form_fields = ["name"]
    add_to_admin_menu = True


class RegionViewSet(ModelViewSet):
    model = Region
    icon = "site"
    form_fields = ["name"]
    add_to_admin_menu = True


@hooks.register("register_admin_viewset")
def register_viewsets() -> list[ModelViewSet]:
    return [SupplierViewSet("suppliers"), RegionViewSet("regions")]
