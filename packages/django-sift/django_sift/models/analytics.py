"""What visitors search for and what it leads to (``SEARCH_ANALYTICS``)."""

from decimal import Decimal
from typing import TYPE_CHECKING

from django.db import models
from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    pass


class SearchQuery(models.Model):
    """How often a query was searched, how often it found nothing, and how
    often (and how far down) a result was clicked.

    Recorded only with ``SEARCH_ANALYTICS = {"enabled": True}``. Queries are
    normalised (lowercase words) and nothing identifies who searched.
    """

    index_name = models.CharField(
        _("index"), max_length=200, help_text=_("The search index that was searched.")
    )
    query = models.CharField(
        _("query"),
        max_length=200,
        help_text=_("The search text, lowercased with punctuation removed."),
    )
    searches = models.PositiveIntegerField(
        _("searches"), default=0, help_text=_("How often this was searched.")
    )
    zero_results = models.PositiveIntegerField(
        _("no results"),
        default=0,
        help_text=_(
            "How often it found nothing: candidates for a synonym rule or a curation."
        ),
    )
    clicks = models.PositiveIntegerField(
        _("clicks"),
        default=0,
        help_text=_(
            "How often a result was clicked after this search (results marked "
            "with data-sift-hit): with searches, how often it found what people "
            "wanted."
        ),
    )
    click_positions = models.PositiveIntegerField(
        _("clicked positions"),
        default=0,
        help_text=_(
            "The clicked results' positions added up (1 for the first): over "
            "clicks, how far down people found it."
        ),
    )
    first_seen = models.DateTimeField(
        _("first searched"),
        auto_now_add=True,
        help_text=_("When it was first searched."),
    )
    last_seen = models.DateTimeField(
        _("last searched"),
        auto_now=True,
        db_index=True,
        help_text=_(
            "When it was last searched; rows older than the retention period are pruned."
        ),
    )

    class Meta:
        ordering = ["-searches"]
        verbose_name = _("search query")
        verbose_name_plural = _("search queries")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "query"], name="django_sift_search_query_unique"
            )
        ]

    def __str__(self) -> str:
        return self.query


class SearchQueryDay(models.Model):
    """How often a query was searched on one day, and how often it found
    nothing: the console's Insights compare periods with these. Recorded
    alongside ``SearchQuery``'s totals and pruned with them."""

    index_name = models.CharField(
        _("index"), max_length=200, help_text=_("The search index that was searched.")
    )
    query = models.CharField(
        _("query"),
        max_length=200,
        help_text=_("The search text, lowercased with punctuation removed."),
    )
    day = models.DateField(_("day"), help_text=_("The day it was searched on."))
    searches = models.PositiveIntegerField(
        _("searches"), default=0, help_text=_("How often it was searched that day.")
    )
    zero_results = models.PositiveIntegerField(
        _("no results"),
        default=0,
        help_text=_("How often it found nothing that day."),
    )
    clicks = models.PositiveIntegerField(
        _("clicks"),
        default=0,
        help_text=_("How often a result was clicked after it that day."),
    )
    click_positions = models.PositiveIntegerField(
        _("clicked positions"),
        default=0,
        help_text=_("The clicked results' positions that day, added up."),
    )

    class Meta:
        verbose_name = _("search query per day")
        verbose_name_plural = _("search queries per day")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "query", "day"],
                name="django_sift_search_query_day_unique",
            )
        ]
        indexes = [models.Index(fields=["index_name", "day"])]

    def __str__(self) -> str:
        return f"{self.query} ({self.day})"


class SuggestedSearch(models.Model):
    """An admin's decision about a search suggested as visitors type: hide a
    popular one (it's personal, embarrassing, or leads nowhere useful), or
    add one nobody typed yet (a campaign's name). Searches without a row
    follow the rule: popular enough, and finding something."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose autocomplete suggests it."),
    )
    query = models.CharField(
        _("search"),
        max_length=200,
        help_text=_(
            "The search as suggested, e.g. “summer sale”; matched lowercased, "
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
                fields=["index_name", "query"], name="django_sift_suggested_unique"
            )
        ]

    def __str__(self) -> str:
        return self.query


class SearchConversion(models.Model):
    """What searches led to on one day: a purchase, an add to cart, a
    booking, a sign-up, counted per search and kind.

    A visitor clicks a result after searching; when the project later
    records a conversion for that result (``django_sift.analytics.conversions``), it
    counts for the search, within ``attribution_hours`` of the click. A
    button on the result itself (``data-sift-convert``) counts at once.
    Nothing about the visitor is stored here.
    """

    index_name = models.CharField(
        _("index"), max_length=200, help_text=_("The search index that was searched.")
    )
    query = models.CharField(
        _("query"),
        max_length=200,
        help_text=_("The search text, lowercased with punctuation removed."),
    )
    day = models.DateField(_("day"), help_text=_("The day of the conversion."))
    kind = models.CharField(
        _("kind"),
        max_length=40,
        help_text=_(
            "What happened, as the project names it: “purchase”, “add_to_cart”, "
            "“booking”, “signup”."
        ),
    )
    count = models.PositiveIntegerField(
        _("conversions"),
        default=0,
        help_text=_("How often a result of this search led to it that day."),
    )
    value = models.DecimalField(
        _("value"),
        max_digits=14,
        decimal_places=2,
        default=Decimal(0),
        help_text=_(
            "What the conversions were worth added up, as the project reported "
            "them (an order line's total, say), in its own unit; 0 when none "
            "was given."
        ),
    )

    class Meta:
        ordering = ["-day", "-count"]
        verbose_name = _("search conversion")
        verbose_name_plural = _("search conversions")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "query", "day", "kind"],
                name="django_sift_search_conversion_unique",
            )
        ]
        indexes = [models.Index(fields=["index_name", "day"])]

    def __str__(self) -> str:
        return f"{self.query}: {self.count} {self.kind} on {self.day}"


class SearchReformulation(models.Model):
    """A search followed by another from the same visitor, soon after: what
    people try when the first didn't give them what they wanted ("couch",
    then "sofa"). Counted per pair, with nothing about who searched;
    Insights offers frequent pairs as synonyms. Recorded with
    ``SEARCH_ANALYTICS`` and pruned with it."""

    index_name = models.CharField(_("index"), max_length=200)
    from_query = models.CharField(
        _("first search"),
        max_length=200,
        help_text=_("What was searched first, lowercased, without punctuation."),
    )
    to_query = models.CharField(
        _("then"),
        max_length=200,
        help_text=_("What was searched next."),
    )
    count = models.PositiveIntegerField(
        _("times"), default=0, help_text=_("How often the one followed the other.")
    )
    last_seen = models.DateTimeField(
        _("last seen"),
        auto_now=True,
        db_index=True,
        help_text=_("Pairs not seen within the retention period are pruned."),
    )

    class Meta:
        ordering = ["-count"]
        verbose_name = _("search reformulation")
        verbose_name_plural = _("search reformulations")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "from_query", "to_query"],
                name="django_sift_reformulation_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.from_query} → {self.to_query}"
