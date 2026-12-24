from django.conf import settings

import django_sift as sift

from .models import Brand, Category, Product, Tag


def in_language(attribute: str):
    """A product's text in a language: its Dutch column, else the English."""

    def read(product: Product, language: str) -> str:
        if language == "nl":
            return getattr(product, f"{attribute}_nl") or getattr(product, attribute)
        return getattr(product, attribute)

    return read


@sift.register
class ProductIndex(sift.ModelIndex):
    # In English and Dutch, the site's LANGUAGES: an index per language
    # (Meta.translations), each searched in its own language's words.
    name = sift.TextField(
        boost=3, autocomplete=True, translate=sift.Translate(source=in_language("name"))
    )
    description = sift.TextField(
        translate=sift.Translate(source=in_language("description"))
    )
    brand = sift.KeywordField(source="brand.name", filterable=True, facetable=True)
    category = sift.KeywordField(
        source="category.name", filterable=True, facetable=True
    )
    tags = sift.ListField(sift.KeywordField(), filterable=True, facetable=True)
    # Shown as printed. How searches match them (with or without dashes,
    # as they're typed) is set in the search console: see seed_demo.
    part_number = sift.KeywordField(filterable=True, label="Part number")
    ean = sift.KeywordField(filterable=True, label="Barcode")
    # The file's name in storage: the suggestions show it as a picture.
    image = sift.KeywordField(null=True, label="Picture")
    price = sift.DecimalField(filterable=True, facetable=True, sortable=True)
    rating = sift.FloatField(null=True, filterable=True, sortable=True)
    in_stock = sift.BooleanField(filterable=True, facetable=True)
    released = sift.DateField(filterable=True, facetable=True, sortable=True)
    location = sift.GeoPointField(null=True, filterable=True)
    # What visitors click and buy comes a little higher (seed_demo makes some up).
    popularity = sift.PopularityField()
    # Which specs become fields (facets, filters) is chosen in the admin.
    specs = sift.Attributes("specs", description="The product's specifications.")

    class Meta:
        model = Product
        description = "Shop products"
        backends = tuple(settings.SEARCH_BACKENDS)
        translations = sift.Translations("partitions")
        related = {Brand: "brand", Category: "category", Tag: "tags"}

    @classmethod
    def get_queryset(cls):
        return (
            Product.objects.filter(published=True)
            .select_related("brand", "category")
            .prefetch_related("tags")
        )

    def prepare_tags(self, product: Product) -> list[str]:
        return sorted(tag.name for tag in product.tags.all())

    def prepare_image(self, product: Product) -> str | None:
        return product.image.name or None

    def prepare_in_stock(self, product: Product) -> bool:
        return product.stock > 0

    def prepare_location(self, product: Product) -> sift.GeoPoint | None:
        if product.latitude is None or product.longitude is None:
            return None
        return sift.GeoPoint(product.latitude, product.longitude)
