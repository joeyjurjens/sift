from django import forms

import django_sift as sift
from django_sift.forms import (
    FacetField,
    QueryField,
    RangeField,
    SearchForm,
    SearchInput,
    SortField,
)
from django_sift.suggestions import Line, Show, Suggestions
from tests.testapp.sift import ArticleIndex


class PopularOnlyField(SearchInput, forms.BooleanField):
    def apply(self, search, value):
        return search.filter(ArticleIndex.views >= 100) if value else search


class ArticleSearchForm(SearchForm):
    q = QueryField()
    category = FacetField(ArticleIndex.category, labels={"dev": "Development"})
    tags = FacetField(ArticleIndex.tags, multi=False)
    views = RangeField(ArticleIndex.views)
    popular = PopularOnlyField(required=False)
    sort = SortField(
        {
            "relevance": ("Relevance", sift.score.desc()),
            "popular": ("Most viewed", ArticleIndex.views.desc()),
        }
    )

    class Meta:
        index = ArticleIndex
        suggestions = Suggestions(
            searches=5,
            items=10,
            lines=(
                Line(ArticleIndex.title, Show.TITLE),
                Line(ArticleIndex.category, Show.TEXT),
            ),
        )


class RankedArticleForm(SearchForm):
    """Relevance, then views: fine on most engines, refused by Meilisearch,
    which sorts by fields before relevance (for the checks' tests)."""

    q = QueryField()
    sort = SortField({"best": ("Best", (sift.score.desc(), ArticleIndex.views.desc()))})

    class Meta:
        index = ArticleIndex


class LongFacetForm(SearchForm):
    """A facet cut short (three categories, two shown), so it offers a
    search box for the rest, and shows one before “Show more”."""

    q = QueryField()
    category = FacetField(ArticleIndex.category, size=2, widget_options={"visible": 1})

    class Meta:
        index = ArticleIndex


class ManagedArticleForm(ArticleSearchForm):
    """The same form, made adjustable in the admin."""

    class Meta(ArticleSearchForm.Meta):
        manageable = True
        key = "testapp.articles"
        title = "Article search"
        locked = ["q"]
