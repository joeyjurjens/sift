from django.db import models

from wagtail.fields import RichTextField
from wagtail.models import Page
from wagtail.search import index


class BlogPage(Page):
    """A page type with its own search_fields on top of Page's."""

    body = RichTextField(blank=True)
    featured = models.BooleanField(default=False)
    region = models.ForeignKey(
        "site.Region", null=True, blank=True, on_delete=models.SET_NULL
    )

    search_fields = [
        *Page.search_fields,
        index.SearchField("body"),
        index.FilterField("featured"),
        # A relation only this page type has, searched and filtered.
        index.RelatedFields(
            "region", [index.SearchField("name"), index.FilterField("name")]
        ),
    ]


class Notice(index.Indexed, models.Model):
    """A snippet searched the Wagtail way: search_fields."""

    title = models.CharField(max_length=200)
    urgent = models.BooleanField(default=False)

    search_fields = [
        index.SearchField("title", boost=2),
        index.AutocompleteField("title"),
        index.FilterField("urgent"),
    ]

    def __str__(self) -> str:
        return self.title


class Product(models.Model):
    """A snippet with no search_fields: its sift index (tests/site/sift.py)
    is all it has."""

    name = models.CharField(max_length=200)

    def __str__(self) -> str:
        return self.name


class Supplier(models.Model):
    """Listed by a ModelViewSet, with a sift index and no search_fields."""

    name = models.CharField(max_length=200)
    city = models.CharField(max_length=200, blank=True)

    def __str__(self) -> str:
        return self.name


class Region(index.Indexed, models.Model):
    """Listed by a ModelViewSet, searched the modelsearch way."""

    name = models.CharField(max_length=200)

    search_fields = [index.SearchField("name"), index.AutocompleteField("name")]

    def __str__(self) -> str:
        return self.name
