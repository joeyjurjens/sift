from wagtail import hooks
from wagtail.snippets.models import register_snippet

from django_sift_wagtail.viewsets import ModelViewSet, SnippetViewSet
from tests.site.models import Notice, Product, Region, Supplier


class ProductViewSet(SnippetViewSet):
    model = Product


register_snippet(Notice)
register_snippet(ProductViewSet)


class SupplierViewSet(ModelViewSet):
    model = Supplier
    icon = "group"
    form_fields = ["name", "city"]
    search_fields = ["name"]
    add_to_admin_menu = True


class RegionViewSet(ModelViewSet):
    model = Region
    icon = "site"
    form_fields = ["name"]
    add_to_admin_menu = True


@hooks.register("register_admin_viewset")
def register_viewsets() -> list[ModelViewSet]:
    return [SupplierViewSet("suppliers"), RegionViewSet("regions")]
