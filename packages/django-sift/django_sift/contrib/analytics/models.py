"""What visitors search for and what it leads to, counted per day.

Every row but ``DocumentPopularity``'s is for one day, so the retention period (``retention_days``)
removes whole days, and the console's Insights compare periods. Queries
are normalised (lowercase words, no punctuation), and nothing identifies
who searched.
"""

from decimal import Decimal

from django.db import models
from django.utils.translation import gettext_lazy as _

INDEX_HELP = _("The search index that was searched.")
QUERY_HELP = _("The search text, lowercased with punctuation removed.")


class SearchQueryDay(models.Model):
    """How often a query was searched on one day, by how many visitors,
    how often it found nothing, and how often (and how far down) a result
    was clicked."""

    index_name = models.CharField(_("index"), max_length=200, help_text=INDEX_HELP)
    query = models.CharField(_("query"), max_length=200, help_text=QUERY_HELP)
    day = models.DateField(_("day"), help_text=_("The day it was searched on."))
    searches = models.PositiveIntegerField(
        _("searches"), default=0, help_text=_("How often it was searched that day.")
    )
    visitors = models.PositiveIntegerField(
        _("visitors"),
        default=0,
        help_text=_(
            "How many different visitors searched it that day. Only searches "
            "enough visitors made are suggested as others type."
        ),
    )
    zero_results = models.PositiveIntegerField(
        _("no results"),
        default=0,
        help_text=_(
            "How often it found nothing that day: candidates for a synonym rule "
            "or a curation."
        ),
    )
    clicks = models.PositiveIntegerField(
        _("clicks"),
        default=0,
        help_text=_(
            "How often a result was clicked after it that day (results marked "
            "with data-sift-hit)."
        ),
    )
    click_positions = models.PositiveIntegerField(
        _("clicked positions"),
        default=0,
        help_text=_(
            "The clicked results' positions that day, added up (1 for the "
            "first). Divided by the clicks, it says how far down people found "
            "what they wanted."
        ),
    )

    class Meta:
        ordering = ["-day", "-searches"]
        verbose_name = _("recorded search")
        verbose_name_plural = _("recorded searches")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "query", "day"],
                name="django_sift_analytics_query_day_unique",
            )
        ]
        indexes = [
            models.Index(fields=["index_name", "day"], name="django_sift_analytics_day")
        ]

    def __str__(self) -> str:
        return f"{self.query} ({self.day})"


class SearchConversion(models.Model):
    """What searches led to on one day: a purchase, an add to cart, a
    booking, a sign-up, counted per search and kind
    (``django_sift.contrib.analytics.conversions``)."""

    index_name = models.CharField(_("index"), max_length=200, help_text=INDEX_HELP)
    query = models.CharField(_("query"), max_length=200, help_text=QUERY_HELP)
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
                name="django_sift_analytics_conversion_unique",
            )
        ]
        indexes = [
            models.Index(
                fields=["index_name", "day"], name="django_sift_analytics_conv_day"
            )
        ]

    def __str__(self) -> str:
        return f"{self.query}: {self.count} {self.kind} on {self.day}"


class SearchReformulation(models.Model):
    """A search followed soon by another from the same visitor, on one
    day: what people try when the first didn't give them what they wanted
    ("couch", then "sofa"). Counted per pair, with nothing about who
    searched. Insights offers frequent pairs as synonyms."""

    index_name = models.CharField(_("index"), max_length=200, help_text=INDEX_HELP)
    from_query = models.CharField(
        _("first search"),
        max_length=200,
        help_text=_("What was searched first, lowercased, without punctuation."),
    )
    to_query = models.CharField(
        _("then"), max_length=200, help_text=_("What was searched next.")
    )
    day = models.DateField(_("day"), help_text=_("The day it happened."))
    count = models.PositiveIntegerField(
        _("times"),
        default=0,
        help_text=_("How often the one followed the other that day."),
    )

    class Meta:
        ordering = ["-day", "-count"]
        verbose_name = _("search reformulation")
        verbose_name_plural = _("search reformulations")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "from_query", "to_query", "day"],
                name="django_sift_analytics_reformulation_unique",
            )
        ]
        indexes = [
            models.Index(
                fields=["index_name", "day"], name="django_sift_analytics_ref_day"
            )
        ]

    def __str__(self) -> str:
        return f"{self.from_query} → {self.to_query} ({self.day})"


class SearchResultDay(models.Model):
    """How often one document was clicked in search results on one day, or
    led to one kind of conversion. A visitor counts once a day for each.
    ``popularity`` makes a score of these."""

    index_name = models.CharField(_("index"), max_length=200, help_text=INDEX_HELP)
    document_id = models.CharField(
        _("document"), max_length=200, help_text=_("The result's id in the index.")
    )
    day = models.DateField(_("day"), help_text=_("The day it happened."))
    kind = models.CharField(
        _("kind"),
        max_length=40,
        blank=True,
        help_text=_("The kind of conversion, e.g. “purchase”. Empty: clicks."),
    )
    count = models.PositiveIntegerField(
        _("times"),
        default=0,
        help_text=_("How many visitors did it that day."),
    )
    weight = models.FloatField(
        _("weight"),
        default=0,
        help_text=_(
            "What those say about its popularity, added up: a click on a lower "
            "result says more than one on the first, and a conversion a browser "
            "reported says less than one the site recorded."
        ),
    )

    class Meta:
        ordering = ["-day", "-count"]
        verbose_name = _("clicked search result")
        verbose_name_plural = _("clicked search results")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "document_id", "day", "kind"],
                name="django_sift_analytics_result_unique",
            )
        ]
        indexes = [
            models.Index(
                fields=["index_name", "day"], name="django_sift_analytics_res_day"
            )
        ]

    def __str__(self) -> str:
        return f"{self.document_id}: {self.count} {self.kind or 'click'} on {self.day}"


class DocumentPopularity(models.Model):
    """The popularity a document has in the index: written when it's
    refreshed, and read whenever the document is indexed again, so both
    always agree."""

    index_name = models.CharField(_("index"), max_length=200, help_text=INDEX_HELP)
    document_id = models.CharField(
        _("document"), max_length=200, help_text=_("The document's id in the index.")
    )
    score = models.FloatField(
        _("popularity"), help_text=_("From 0 (nobody) to 1 (the most popular).")
    )
    pending = models.BooleanField(
        _("pending"),
        default=True,
        help_text=_("Not in the index yet; the next refresh tries again."),
    )

    class Meta:
        verbose_name = _("document popularity")
        verbose_name_plural = _("document popularity")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "document_id"],
                name="django_sift_analytics_popularity_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.document_id}: {self.score:g}"
