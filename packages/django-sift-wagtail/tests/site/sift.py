import django_sift as sift
from tests.site.models import Product, Supplier


@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField(searchable=True, autocomplete=True)

    class Meta:
        model = Product


@sift.register
class SupplierIndex(sift.ModelIndex):
    name = sift.TextField(searchable=True, autocomplete=True)
    city = sift.TextField(searchable=True)

    class Meta:
        model = Supplier
