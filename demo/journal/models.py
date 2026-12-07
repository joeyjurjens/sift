"""A small Wagtail magazine whose searching runs on sift: articles say what's
searched and filtered with Wagtail's ``search_fields`` and nothing else;
django-sift-modelsearch makes the sift index from them."""

from typing import Any

from django.core.paginator import Paginator
from django.db import models
from django.http import HttpRequest

from modelcluster.contrib.taggit import ClusterTaggableManager
from modelcluster.fields import ParentalKey
from taggit.models import TaggedItemBase
from wagtail import blocks
from wagtail.fields import StreamField
from wagtail.models import Page
from wagtail.search import index


class Author(models.Model):
    """A snippet with no ``search_fields``: its listing in Wagtail's admin
    searches the sift index in ``journal/sift.py``."""

    name = models.CharField(
        max_length=100, unique=True, help_text="Shown in each article's byline."
    )
    role = models.CharField(
        max_length=100,
        blank=True,
        help_text="What the author does for the journal, e.g. 'Food editor'.",
    )
    bio = models.TextField(
        blank=True,
        help_text="A few sentences about the author, shown under their articles.",
    )

    def __str__(self) -> str:
        return self.name


class Category(models.Model):
    """The journal's sections, listed in Wagtail's admin by a ``ModelViewSet``
    that searches with sift."""

    name = models.CharField(
        max_length=60,
        unique=True,
        help_text="The section's name, as visitors see it in the search page's facets.",
    )
    description = models.TextField(
        blank=True, help_text="What the section covers, for editors choosing one."
    )

    class Meta:
        verbose_name_plural = "categories"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class ArticleTag(TaggedItemBase):
    content_object = ParentalKey(
        "journal.ArticlePage", related_name="tagged_items", on_delete=models.CASCADE
    )


class ArticleBody(blocks.StreamBlock):
    heading = blocks.CharBlock(
        form_classname="title", icon="title", template="journal/blocks/heading.html"
    )
    paragraph = blocks.RichTextBlock(features=["bold", "italic", "link"])
    quote = blocks.StructBlock(
        [
            ("text", blocks.TextBlock()),
            ("attribution", blocks.CharBlock(required=False)),
        ],
        icon="openquote",
        template="journal/blocks/quote.html",
    )


class JournalIndexPage(Page):
    """The journal's home: the latest and featured articles. Its ``?q=``
    searches with Wagtail's own API (``.search()``), which runs on sift too;
    the search page (``/journal/search/``) uses sift's API for facets and
    highlights."""

    intro = models.TextField(
        blank=True, help_text="A sentence or two shown above the articles."
    )

    content_panels = [*Page.content_panels, "intro"]
    subpage_types = ["journal.ArticlePage"]
    max_count = 1

    def get_context(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        context = super().get_context(request, *args, **kwargs)
        articles: Any = ArticlePage.objects.live().descendant_of(self)
        query = request.GET.get("q", "").strip()
        if query:
            articles = articles.search(query)
        else:
            articles = articles.select_related("author", "category").order_by("-date")
            context["featured"] = articles.filter(featured=True)[:3]
        context["query"] = query
        context["articles"] = Paginator(articles, 12).get_page(request.GET.get("page"))
        return context


class ArticlePage(Page):
    date = models.DateField(help_text="The publication date shown to readers.")
    author = models.ForeignKey(
        Author,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="articles",
        help_text="Who wrote it; a facet on the search page.",
    )
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="articles",
        help_text="The section it appears in; a facet on the search page.",
    )
    intro = models.TextField(
        help_text="The standfirst: one or two sentences under the title, searched "
        "with more weight than the body."
    )
    body = StreamField(
        ArticleBody(),
        blank=True,
        help_text="Headings, paragraphs and quotes; all of it is searched.",
    )
    tags = ClusterTaggableManager(
        through=ArticleTag,
        blank=True,
        help_text="Topics; a facet on the search page.",
    )
    featured = models.BooleanField(
        default=False,
        help_text="Featured articles lead the journal's home and can be filtered "
        "on in the search page.",
    )

    search_fields = [
        *Page.search_fields,
        index.SearchField("intro", boost=2),
        index.SearchField("body"),
        index.FilterField("date"),
        index.FilterField("featured"),
        index.RelatedFields(
            "author", [index.SearchField("name"), index.FilterField("name")]
        ),
        index.RelatedFields("category", [index.FilterField("name")]),
        index.RelatedFields(
            "tags", [index.SearchField("name"), index.FilterField("name")]
        ),
    ]

    content_panels = [
        *Page.content_panels,
        "date",
        "author",
        "category",
        "intro",
        "body",
        "tags",
        "featured",
    ]
    parent_page_types = ["journal.JournalIndexPage"]
    subpage_types: list[str] = []
