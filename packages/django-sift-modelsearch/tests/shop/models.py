from django.db import models

from modelsearch import index
from modelsearch.queryset import SearchableQuerySetMixin


class SearchableQuerySet(SearchableQuerySetMixin, models.QuerySet):
    pass


class Country(models.Model):
    name = models.CharField(max_length=100)


class Brand(models.Model):
    name = models.CharField(max_length=100)
    country = models.ForeignKey(Country, null=True, on_delete=models.SET_NULL)


class Product(index.Indexed, models.Model):
    """Searched the modelsearch way: search_fields."""

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    price = models.IntegerField(default=0)
    available = models.BooleanField(default=True)
    brand = models.ForeignKey(Brand, null=True, on_delete=models.SET_NULL)

    objects = SearchableQuerySet.as_manager()

    search_fields = [
        index.SearchField("title", boost=2),
        index.AutocompleteField("title"),
        index.SearchField("description"),
        index.FilterField("price"),
        index.FilterField("available"),
        index.FilterField("brand"),
        # Searched and filtered by the same name, as tags usually are.
        index.RelatedFields(
            "brand",
            [
                index.SearchField("name", boost=3),
                index.AutocompleteField("name"),
                index.FilterField("name"),
                # A relation of the related model, as nested RelatedFields.
                index.RelatedFields("country", [index.SearchField("name")]),
            ],
        ),
    ]

    def __str__(self) -> str:
        return self.title


class Ebook(Product):
    """A subclass, sharing Product's index with a field of its own."""

    file_format = models.CharField(max_length=10)

    search_fields = [*Product.search_fields, index.SearchField("file_format")]
