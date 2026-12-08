"""What the dropdown under a search box suggests as visitors type
(``django_sift.suggestions``)."""

from typing import TYPE_CHECKING

from django.db import models
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from django_sift.suggestions.definition import SIZES, Show

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


class SuggestedSearch(models.Model):
    """An admin's decision about a search suggested as visitors type: add
    one nobody typed yet (a campaign's name), or hide a popular one (it's
    personal, embarrassing, or leads nowhere useful). Without a row, a
    search is suggested only when a source of popular searches offers it,
    such as ``django_sift.contrib.analytics``."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose autocomplete suggests it."),
    )
    query = models.CharField(
        _("search"),
        max_length=200,
        help_text=_(
            "The search as suggested, e.g. “opening hours”; matched lowercased, "
            "without punctuation."
        ),
    )
    hidden = models.BooleanField(
        _("hidden"),
        default=False,
        help_text=_(
            "Never suggest it, however often it's searched. Unticked: always "
            "suggest it to those who type its start, even if nobody searched it yet."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "query"]
        verbose_name = _("suggested search")
        verbose_name_plural = _("suggested searches")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "query"],
                name="django_sift_suggested_search_unique",
            )
        ]

    def __str__(self) -> str:
        return self.query


class SearchSuggestions(models.Model):
    """What the dropdown under one search page's search box shows as
    visitors type: searches others made, and items from the index, each in
    the lines below (``SuggestionLine``). The form's code is the default
    (``django_sift.suggestions.definition``): what's left empty here
    follows it."""

    form = models.CharField(
        _("search page"),
        max_length=200,
        unique=True,
        help_text=_(
            "The search page's key, e.g. “shop.products”; an index's name for "
            "the index's default page."
        ),
    )
    searches_shown = models.BooleanField(
        _("suggest searches"),
        null=True,
        blank=True,
        help_text=_(
            "Whether the dropdown starts with searches: ones you added, and "
            "with search analytics, popular ones that found something. "
            "Typing “win” offers “winter coat”. Empty keeps what the page's "
            "code says."
        ),
    )
    searches = models.PositiveSmallIntegerField(
        _("how many searches"),
        null=True,
        blank=True,
        help_text=_(
            "At most this many searches, most popular first. Empty keeps what "
            "the page's code says, usually 5."
        ),
    )
    items_shown = models.BooleanField(
        _("suggest items"),
        null=True,
        blank=True,
        help_text=_(
            "Whether the dropdown shows items that match what's typed so far, "
            "e.g. products or articles, so visitors can go straight to one. "
            "Empty keeps what the page's code says."
        ),
    )
    items = models.PositiveSmallIntegerField(
        _("how many items"),
        null=True,
        blank=True,
        help_text=_(
            "At most this many items, best match first. Empty keeps what the "
            "page's code says, usually 5."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    if TYPE_CHECKING:
        lines: "RelatedManager[SuggestionLine]"

    class Meta:
        ordering = ["form"]
        verbose_name = _("search suggestions")
        verbose_name_plural = _("search suggestions")

    def __str__(self) -> str:
        return self.form


class SuggestionLine(models.Model):
    """One line of every item a search page suggests: which field, and how
    it shows. Lines replace the code's as a whole: with none, the page's
    code decides."""

    suggestions = models.ForeignKey(
        SearchSuggestions,
        on_delete=models.CASCADE,
        related_name="lines",
        verbose_name=_("search suggestions"),
        help_text=_("The search page whose suggested items show this line."),
    )
    field = models.CharField(
        _("field"),
        max_length=200,
        help_text=_("The index field whose value the line shows, e.g. “name”."),
    )
    show = models.CharField(
        _("shown as"),
        max_length=10,
        choices=[(show.value, show.label) for show in Show],
        default=Show.TEXT.value,
        help_text=_(
            "Title: larger, with what the visitor typed marked. Text: a smaller "
            "line under the title. Picture: a small image at the start of the "
            "item. Price: an amount of money at the end of the item."
        ),
    )
    position = models.PositiveSmallIntegerField(
        _("position"),
        default=0,
        help_text=_(
            "Order of the lines, lowest first. Pictures go at the start and "
            "prices at the end of an item whatever their place; text lines "
            "show in this order."
        ),
    )
    labelled = models.BooleanField(
        _("with its name"),
        default=False,
        help_text=_(
            "Put the field's name before the value, e.g. “Brand: Acme” rather "
            "than “Acme”."
        ),
    )
    size = models.PositiveSmallIntegerField(
        _("picture size"),
        choices=[
            (size, format_lazy("{} ({} px)", label, size))
            for size, label in SIZES.items()
        ],
        default=48,
        help_text=_(
            "For pictures: the width and height of the square it fills, in "
            "pixels. Images are made smaller to fit where the site can resize "
            "them, e.g. Wagtail's images."
        ),
    )
    currency = models.CharField(
        _("currency"),
        max_length=10,
        blank=True,
        help_text=_(
            "For prices: what goes before the amount, e.g. “€” or “USD”. Empty "
            "shows the number alone."
        ),
    )

    class Meta:
        ordering = ["suggestions", "position", "pk"]
        verbose_name = _("suggestion line")
        verbose_name_plural = _("suggestion lines")

    def __str__(self) -> str:
        return f"{self.suggestions.form}: {self.field} ({self.show})"
