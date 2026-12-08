from django.urls import reverse_lazy

from project.sorting import best_match
from wagtail.models import Page

from django_sift.forms import FacetField, QueryField, RangeField, SearchForm, SortField
from django_sift.suggestions import Line, Show, Suggestions
from django_sift_modelsearch.indexes import index_of

PageIndex = index_of(Page)
"""Every page type's index, made from their ``search_fields``. Its fields are
read when Django starts (``PageIndex.date``), so type checkers see ``Any``."""


class ArticleSearchForm(SearchForm):
    q = QueryField(
        label="Search the journal",
        autocomplete_url=reverse_lazy("journal-autocomplete"),
    )
    category = FacetField(PageIndex.category_name, label="Section")
    # The keyword copies of fields that are searched as text too.
    author = FacetField(
        PageIndex.author_name_filter,
        label="Author",
        widget_options={"visible": 5, "search": "always"},
    )
    tags = FacetField(
        PageIndex.tags_name_filter,
        label="Topics",
        size=20,
        widget_options={"visible": 8},
    )
    featured = FacetField(
        PageIndex.featured, label="Featured", labels={True: "Featured", False: "Other"}
    )
    date = RangeField(PageIndex.date, label="Published")
    sort = SortField(
        {
            "relevance": ("Best match", best_match(PageIndex.date.desc())),
            "newest": ("Newest first", PageIndex.date.desc()),
            "oldest": ("Oldest first", PageIndex.date.asc()),
        }
    )

    class Meta:
        index = PageIndex
        # Adjustable in the search console, on top of this code.
        manageable = True
        key = "journal.articles"
        title = "Journal search"
        locked = ["q", "sort"]
        # The dropdown under the search box: set up in code here, and
        # adjustable in the search console like the rest.
        suggestions = Suggestions(
            searches=3,
            items=5,
            lines=(
                Line(PageIndex.title, Show.TITLE),
                Line(PageIndex.category_name, Show.TEXT),
                Line(PageIndex.date, Show.TEXT),
            ),
        )
