import django_sift as sift
from tests.site.models import Product


@sift.register
class ProductIndex(sift.ModelIndex):
    name = sift.TextField(searchable=True, autocomplete=True)

    class Meta:
        model = Product
