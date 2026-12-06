from decimal import Decimal
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


class SearchIndex(models.Model):
    """Admin entry point for registered indexes; has no table.

    Indexes live in code (the registry), not the database. This unmanaged
    model only gives the admin a "Search indexes" section whose views read
    the registry and the backends directly.
    """

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            (
                "use_sandbox",
                "Can try searches in the admin, seeing every stored field",
            )
        ]
        verbose_name = _("search index")
        verbose_name_plural = _("search indexes")


class IndexJob(models.Model):
    """One run of an indexing action, for history and progress in the admin."""

    class Action(models.TextChoices):
        SETUP = "setup", _("Set up")
        UPDATE = "update", _("Update")
        REBUILD = "rebuild", _("Rebuild")
        CLEAR = "clear", _("Clear")

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending")
        RUNNING = "running", _("Running")
        SUCCEEDED = "succeeded", _("Succeeded")
        FAILED = "failed", _("Failed")

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_(
            "Name of the registered search index the job ran on, e.g. blog.article."
        ),
    )
    backend = models.CharField(
        _("backend"),
        max_length=100,
        help_text=_("Alias of the search backend in SEARCH_BACKENDS the job wrote to."),
    )
    action = models.CharField(
        _("action"),
        max_length=20,
        choices=Action.choices,
        help_text=_(
            "Set up creates storage; update re-indexes every document in place; rebuild "
            "replaces all documents (atomically where the backend supports it); clear "
            "removes all documents."
        ),
    )
    partition = models.CharField(
        _("partition"),
        max_length=100,
        blank=True,
        help_text=_(
            "For an index stored as several (per language, per customer): the "
            "one the job ran on, e.g. “nl”. Empty: all of them."
        ),
    )
    status = models.CharField(
        _("status"),
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        help_text=_("Pending until a worker (or the request) starts it."),
    )
    documents = models.PositiveIntegerField(
        _("documents"),
        default=0,
        help_text=_(
            "Documents written so far; updated after every batch while running."
        ),
    )
    error = models.TextField(
        _("error"),
        blank=True,
        help_text=_("The error that stopped the job, if it failed."),
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("requested by"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text=_(
            "The admin user who started the job; empty for jobs started from code."
        ),
    )
    created_at = models.DateTimeField(
        _("created"), auto_now_add=True, help_text=_("When the job was requested.")
    )
    started_at = models.DateTimeField(
        _("started"), null=True, blank=True, help_text=_("When the job began running.")
    )
    finished_at = models.DateTimeField(
        _("finished"),
        null=True,
        blank=True,
        help_text=_("When the job succeeded or failed."),
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("index job")
        verbose_name_plural = _("index jobs")

    def __str__(self) -> str:
        part = f" ({self.partition})" if self.partition else ""
        return f"{self.get_action_display()} {self.index_name}{part} on {self.backend}"

    @property
    def duration(self) -> float | None:
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None


class PendingChange(models.Model):
    """A changed object waiting to be synced to its search index (task mode's outbox).

    Written in the same transaction as the change itself, so a rolled-back
    save leaves nothing behind and a committed one survives crashes and search
    outages until a flush succeeds.
    """

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_(
            "Name of the registered search index to update, e.g. blog.article."
        ),
    )
    object_pk = models.CharField(
        _("object"),
        max_length=255,
        help_text=_(
            "Primary key of the changed object; it is re-read from the database when synced."
        ),
    )
    document_id = models.CharField(
        _("document id"),
        max_length=255,
        help_text=_(
            "The object's document id, used to remove it if it no longer belongs in the index."
        ),
    )
    changed_at = models.DateTimeField(
        _("changed"),
        help_text=_(
            "When the object last changed; a flush only removes rows it has fully synced."
        ),
    )
    attempts = models.PositiveIntegerField(
        _("failed attempts"),
        default=0,
        help_text=_(
            "How many flushes failed for this row; retries back off exponentially."
        ),
    )
    last_error = models.TextField(
        _("last error"),
        blank=True,
        help_text=_("The error of the last failed attempt."),
    )
    retry_at = models.DateTimeField(
        _("retry at"),
        null=True,
        blank=True,
        db_index=True,
        help_text=_("After a failure, the earliest time this row is tried again."),
    )

    class Meta:
        ordering = ["changed_at"]
        verbose_name = _("pending index change")
        verbose_name_plural = _("pending index changes")
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "object_pk"],
                name="django_sift_pending_change_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.index_name} #{self.object_pk}"


class SynonymRule(models.Model):
    """One synonym rule, applied to searches by query expansion on every backend."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        blank=True,
        help_text=_(
            "The search index this rule applies to. Leave empty to apply it to every index."
        ),
    )
    rule = models.CharField(
        _("rule"),
        max_length=500,
        help_text=_(
            "Equivalent terms separated by commas, e.g. “tv, television, telly”: "
            "searching any of them finds all of them. Or a one-way rule with =>, e.g. "
            "“i-pod, ipod touch => ipod”: the terms on the left are searched as the "
            "terms on the right. Terms may have up to four words; case and punctuation "
            "are ignored."
        ),
    )
    enabled = models.BooleanField(
        _("enabled"),
        default=True,
        help_text=_("Turn the rule off without deleting it."),
    )
    note = models.CharField(
        _("note"),
        max_length=200,
        blank=True,
        help_text=_(
            "Why this rule exists, for whoever edits it next. Not used in search."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "rule"]
        verbose_name = _("synonym rule")
        verbose_name_plural = _("synonym rules")

    def __str__(self) -> str:
        return self.rule

    def clean(self) -> None:
        from sift.query.synonyms import InvalidRule, parse

        try:
            parse([self.rule])
        except InvalidRule as exc:
            raise ValidationError({"rule": str(exc)}) from exc


class StopwordList(models.Model):
    """Common words left out of searches, so they don't match nearly everything."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        blank=True,
        help_text=_(
            "The search index these stopwords apply to. Leave empty to apply them to "
            "every index."
        ),
    )
    words = models.TextField(
        _("words"),
        help_text=_(
            "The words to leave out of searches, separated by spaces, commas or new "
            "lines, e.g. “the, a, of, and”. Case is ignored. Phrase searches keep "
            "every word, and a search made only of these words is kept as typed. "
            "PostgreSQL's text search already leaves out its language's stopwords."
        ),
    )
    enabled = models.BooleanField(
        _("enabled"),
        default=True,
        help_text=_("Turn the list off without deleting it."),
    )
    note = models.CharField(
        _("note"),
        max_length=200,
        blank=True,
        help_text=_("Why these words are left out, for whoever edits the list next."),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name"]
        verbose_name = _("stopword list")
        verbose_name_plural = _("stopword lists")

    def __str__(self) -> str:
        return self.index_name or str(_("All indexes"))

    def clean(self) -> None:
        from sift.query.stopwords import parse

        if not parse(self.words):
            raise ValidationError({"words": _("Enter at least one word.")})


class Curation(models.Model):
    """Hand-picked results: documents pinned to the top of, or hidden from, a
    search, a category's pages, or both; or a search sent to a page."""

    class MatchType(models.TextChoices):
        EXACT = "exact", _("Query is exactly")
        CONTAINS = "contains", _("Query contains")

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose results this curation changes."),
    )
    query = models.CharField(
        _("query"),
        max_length=200,
        blank=True,
        help_text=_(
            "The search text this curation is for, e.g. “summer sale”. Case and "
            "punctuation are ignored. Empty: pages without search text, such as "
            "a category page (with “where”), or every listing."
        ),
    )
    when_field = models.CharField(
        _("where field"),
        max_length=100,
        blank=True,
        help_text=_(
            "Only where the results are narrowed to one value of this field, by "
            "the page (a category page) or a ticked filter, e.g. “category”. "
            "Empty: wherever the search is."
        ),
    )
    when_value = models.CharField(
        _("where value"),
        max_length=200,
        blank=True,
        help_text=_("The field's value, as stored, e.g. “shoes”."),
    )
    redirect = models.CharField(
        _("redirect to"),
        max_length=500,
        blank=True,
        help_text=_(
            "Send visitors who search this to a page instead of results, e.g. "
            "“/returns/” for “returns”, or a full URL. JSON responses carry it "
            "as “redirect”, for the page's script to follow."
        ),
    )
    match_type = models.CharField(
        _("match"),
        max_length=20,
        choices=MatchType.choices,
        default=MatchType.EXACT,
        help_text=_(
            "“Exactly” applies only when the visitor typed these words and nothing "
            "else; “contains” also applies when they typed more around them, in order."
        ),
    )
    pinned = models.JSONField(
        _("pinned"),
        default=list,
        blank=True,
        help_text=_(
            "Document ids to show first, in this order. They're shown only if they "
            "also match the search's filters."
        ),
    )
    hidden = models.JSONField(
        _("hidden"),
        default=list,
        blank=True,
        help_text=_("Document ids to leave out of the results."),
    )
    enabled = models.BooleanField(
        _("enabled"),
        default=True,
        help_text=_("Turn the curation off without deleting it."),
    )
    active_from = models.DateTimeField(
        _("active from"),
        null=True,
        blank=True,
        help_text=_("Optional start, e.g. for a campaign. Empty means right away."),
    )
    active_until = models.DateTimeField(
        _("active until"),
        null=True,
        blank=True,
        help_text=_("Optional end. Empty means until it's disabled or deleted."),
    )
    note = models.CharField(
        _("note"),
        max_length=200,
        blank=True,
        help_text=_("Why this curation exists, for whoever edits it next."),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "query"]
        verbose_name = _("curation")
        verbose_name_plural = _("curations")

    def __str__(self) -> str:
        return f"{self.described} ({self.index_name})"

    @property
    def described(self) -> str:
        """What it's for, in words: “summer sale”, “category: shoes”,
        “summer sale · category: shoes”, or “pages without search text”."""
        from sift.query.synonyms import words

        parts = [f"“{self.query}”"] if words(self.query) else []
        if self.when_field:
            parts.append(f"{self.when_field}: {self.when_value}")
        return " · ".join(parts) or str(_("pages without search text"))

    def clean(self) -> None:
        from sift.query.synonyms import words

        errors = {}
        if self.query.strip() and not words(self.query):
            errors["query"] = _(
                "Enter at least one word, or leave it empty for pages without "
                "search text."
            )
        if bool(self.when_field) != bool(self.when_value):
            errors["when_value"] = _("Give both the field and its value, or neither.")
        if self.redirect:
            if not words(self.query):
                errors["redirect"] = _("A redirect needs the search it's for.")
            elif self.when_field:
                errors["redirect"] = _(
                    "A redirect is for a search wherever it's typed; leave “where” "
                    "empty."
                )
            elif not self.redirect.startswith(("/", "https://", "http://")):
                errors["redirect"] = _(
                    "A path on this site (“/returns/”) or a full URL."
                )
        elif not self.pinned and not self.hidden:
            errors["pinned"] = _("Pin or hide at least one document, or redirect.")
        overlap = set(self.pinned) & set(self.hidden)
        if overlap:
            errors["hidden"] = _("Pinned and hidden at once: %(ids)s") % {
                "ids": ", ".join(sorted(overlap))
            }
        if (
            self.active_from
            and self.active_until
            and self.active_until <= self.active_from
        ):
            errors["active_until"] = _("Must be after “active from”.")
        if errors:
            raise ValidationError(errors)

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Ids as text, each once, in order: whatever wrote them.
        self.pinned = list(
            dict.fromkeys(str(i).strip() for i in self.pinned or () if str(i).strip())
        )
        self.hidden = list(
            dict.fromkeys(str(i).strip() for i in self.hidden or () if str(i).strip())
        )
        super().save(*args, **kwargs)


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
    records a conversion for that result (``django_sift.conversions``), it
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


def _language_choices() -> list[tuple[str, str]]:
    from sift.languages import LANGUAGES

    return [(code, language.name) for code, language in LANGUAGES.items()]


FLAG_HELP = _(
    "Leave empty to keep what the code says (shown as the default). Changing it "
    "may need a rebuild, which the index's page tells you."
)


def _tokenizer_choices() -> list[tuple[str, str]]:
    from sift.analysis import TOKENIZERS

    return [(name, kind.label) for name, kind in TOKENIZERS.items()]


def _step_choices() -> list[tuple[str, str]]:
    from sift.analysis import FILTERS

    return [(name, kind.label) for name, kind in FILTERS.items()]


def validate_groups(value: Any) -> None:
    """The shape and rules of value groups, as ``sift.grouping`` checks them."""
    from sift.grouping import Grouping

    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValidationError(_("Value groups are a list of groups."))
    try:
        Grouping.from_json(value)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc


MAX_BUCKETS = 20


def validate_buckets(value: Any) -> None:
    """The shape of a buckets list; whether bounds fit the field's type is
    checked where the field is known (``django_sift.changes``)."""
    if not isinstance(value, list):
        raise ValidationError(_("Buckets are a list."))
    if len(value) > MAX_BUCKETS:
        raise ValidationError(
            _("At most %(limit)d buckets."), params={"limit": MAX_BUCKETS}
        )
    for position, bucket in enumerate(value, start=1):
        if not isinstance(bucket, dict) or not str(bucket.get("label", "")).strip():
            raise ValidationError(
                _("Bucket %(n)d needs a label."), params={"n": position}
            )
        if len(str(bucket["label"])) > 60:
            raise ValidationError(
                _("Bucket %(n)d's label is too long (60 characters at most)."),
                params={"n": position},
            )
        unknown = set(bucket) - {"label", "from", "to"}
        if unknown:
            raise ValidationError(
                _("Bucket %(n)d has unknown keys: %(keys)s."),
                params={"n": position, "keys": ", ".join(sorted(unknown))},
            )


def _preset_choices() -> list[tuple[str, str]]:
    from sift.analysis import PRESETS

    return [(name, preset.label) for name, preset in PRESETS.items()]


def _not_a_preset(name: str) -> None:
    from sift.analysis import PRESETS

    if name in PRESETS:
        raise ValidationError(
            _(
                "“%(name)s” is a built-in analyzer, which fields can use as it is. "
                "Pick another name for your own, e.g. “my_%(name)s”."
            ),
            params={"name": name},
        )


class Analyzer(models.Model):
    """How text becomes the tokens searches compare: a tokenizer, then steps."""

    name = models.SlugField(
        _("name"),
        max_length=63,
        unique=True,
        validators=[_not_a_preset],
        help_text=_(
            "A short name, e.g. “product_names” (lowercase letters, digits and "
            "underscores). Engines know it with “sift_” in front, e.g. “sift_product_names”. "
            "Built-in analyzers' names (“standard”, “names”, …) are taken."
        ),
    )
    label = models.CharField(
        _("label"),
        max_length=100,
        blank=True,
        help_text=_(
            "What it's called in lists, e.g. “Product names, search as you type”."
        ),
    )
    description = models.TextField(
        _("description"),
        blank=True,
        help_text=_(
            "What it's for and why it's set up this way, for whoever edits it next."
        ),
    )
    tokenizer = models.CharField(
        _("split text into"),
        max_length=30,
        choices=_tokenizer_choices,
        default="standard",
        help_text=_(
            "How text is cut into words before the steps below: at spaces and "
            "punctuation (usual), at spaces only (keeps codes like “AB-12/3” "
            "together), or not at all (the whole value as one token)."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    if TYPE_CHECKING:
        steps: "RelatedManager[AnalyzerStep]"

    class Meta:
        ordering = ["name"]
        verbose_name = _("analyzer")
        verbose_name_plural = _("analyzers")

    def __str__(self) -> str:
        return self.label or self.name

    def to_spec(self) -> Any:
        """The analyzer as ``sift.analysis.Analyzer``."""
        from sift.analysis import Analyzer as Spec
        from sift.analysis import Step

        return Spec(
            self.name,
            tokenizer=Step(self.tokenizer),
            filters=tuple(step.to_step() for step in self.steps.all()),
            label=self.label,
        )


class AnalyzerStep(models.Model):
    """One step of an analyzer, applied to every word in order."""

    analyzer = models.ForeignKey(
        Analyzer,
        on_delete=models.CASCADE,
        related_name="steps",
        verbose_name=_("analyzer"),
    )
    position = models.PositiveIntegerField(
        _("position"),
        default=0,
        help_text=_("Steps run in this order, lowest first."),
    )
    kind = models.CharField(
        _("step"),
        max_length=30,
        choices=_step_choices,
        help_text=_("What the step does; the page explains each one."),
    )
    language = models.CharField(
        _("language"),
        max_length=10,
        blank=True,
        choices=_language_choices,
        help_text=_("For stopwords and stemming: whose words and grammar."),
    )
    minimum = models.PositiveSmallIntegerField(
        _("minimum"),
        null=True,
        blank=True,
        help_text=_(
            "For prefixes: the shortest prefix (2). For lengths: the shortest word."
        ),
    )
    maximum = models.PositiveSmallIntegerField(
        _("maximum"),
        null=True,
        blank=True,
        help_text=_(
            "For prefixes: the longest prefix (15). For lengths: the longest word."
        ),
    )

    class Meta:
        ordering = ["analyzer", "position", "pk"]
        verbose_name = _("step")
        verbose_name_plural = _("steps")

    def __str__(self) -> str:
        return self.get_kind_display()

    def to_step(self) -> Any:
        from sift.analysis import Step

        options: dict[str, Any] = {}
        if self.kind in ("stop", "stemmer") and self.language:
            options["language"] = self.language
        if self.kind in ("prefixes", "length"):
            if self.minimum is not None:
                options["min"] = self.minimum
            if self.maximum is not None:
                options["max"] = self.maximum
        return Step(self.kind, options)


class FieldConfig(models.Model):
    """One field of an index as the admin configures it: a field of the
    index's code with settings over the code's, or a field the admin added,
    read from one of the index's attribute sources.

    For the code's fields, empty settings follow the code, so changes to the
    code still arrive; for added fields every setting is the admin's.
    """

    class Origin(models.TextChoices):
        CODE = "code", _("Defined in code")
        ATTRIBUTE = "attribute", _("Read from an attribute source")
        VARIANT = "variant", _("A variant: another field's value stored another way")

    class Type(models.TextChoices):
        KEYWORD = "keyword", _("Keyword: exact values (colors, brands, sizes)")
        TEXT = "text", _("Text: words to search in")
        INTEGER = "integer", _("Whole number")
        FLOAT = "float", _("Number with decimals")
        DECIMAL = "decimal", _("Exact decimal (prices)")
        BOOLEAN = "boolean", _("Yes/no")
        DATE = "date", _("Date")
        DATETIME = "datetime", _("Date and time")

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index the field belongs to."),
    )
    name = models.CharField(
        _("name"),
        max_length=200,
        help_text=_(
            "The field's name in the index (sub-fields like “author.name”). An "
            "added field's is lowercase letters, digits and underscores, e.g. "
            "“color”, and can't be a name the code uses."
        ),
    )
    origin = models.CharField(
        _("origin"),
        max_length=20,
        choices=Origin.choices,
        default=Origin.CODE,
        help_text=_(
            "Where the field comes from: the index's code, an attribute source "
            "(added here), or another field (a variant, added here)."
        ),
    )
    source = models.CharField(
        _("attribute source"),
        max_length=100,
        blank=True,
        help_text=_(
            "For added fields: where the values come from, one of the index's "
            "attribute sources declared in its code (e.g. a JSON field or an "
            "attribute table)."
        ),
    )
    key = models.CharField(
        _("attribute"),
        max_length=200,
        blank=True,
        help_text=_(
            "For added fields: the attribute to read from the source, e.g. "
            "“color”. The index's fields page lists the attributes found in its "
            "documents."
        ),
    )
    variant_of = models.CharField(
        _("variant of"),
        max_length=200,
        blank=True,
        help_text=_(
            "For variants: the field whose value this stores another way, e.g. "
            "“title” for a title searched as you type."
        ),
    )
    type = models.CharField(
        _("type"),
        max_length=20,
        choices=Type.choices,
        blank=True,
        help_text=_(
            "For added fields: how values are stored and compared. Values that "
            "don't fit (text in a number field) are left out of that document."
        ),
    )
    many = models.BooleanField(
        _("several values"),
        default=False,
        help_text=_(
            "For added fields: whether a document can have several values (e.g. "
            "several colors). Such fields can't be sorted on."
        ),
    )
    searchable = models.BooleanField(
        _("searchable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}", _("Whether search text is matched against this field."), FLAG_HELP
        ),
    )
    filterable = models.BooleanField(
        _("filterable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}", _("Whether searches can be filtered by this field."), FLAG_HELP
        ),
    )
    facetable = models.BooleanField(
        _("facetable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}",
            _(
                "Whether the field's values can be counted as a facet (and shown as one "
                "in search forms)."
            ),
            FLAG_HELP,
        ),
    )
    sortable = models.BooleanField(
        _("sortable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}", _("Whether results can be sorted by this field."), FLAG_HELP
        ),
    )
    boost = models.FloatField(
        _("boost"),
        null=True,
        blank=True,
        help_text=_(
            "For text fields: how much a match here weighs against other fields, "
            "e.g. 3 for a title. Empty keeps the code's (1 for added fields). "
            "Applies at once."
        ),
    )
    language = models.CharField(
        _("language"),
        max_length=10,
        blank=True,
        choices=_language_choices,
        help_text=_(
            "For text fields: the language whose stemming and stopwords apply, on "
            "engines that analyse text per language. Empty keeps the code's. "
            "Needs a rebuild."
        ),
    )
    analyzer = models.ForeignKey(
        Analyzer,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name=_("analyzer"),
        help_text=_(
            "For text fields, on engines with custom analysis (Elasticsearch, "
            "OpenSearch, Solr): your analyzer for how the text becomes tokens. "
            "Empty: the built-in one below, the language's or the code's. "
            "Needs a rebuild."
        ),
    )
    analyzer_preset = models.CharField(
        _("built-in analyzer"),
        max_length=40,
        blank=True,
        choices=_preset_choices,
        help_text=_(
            "A built-in analyzer, used as it is, when no analyzer of your own is "
            "chosen above: e.g. “Names”, so accents don't matter. Needs a rebuild."
        ),
    )
    label = models.CharField(
        _("label"),
        max_length=100,
        blank=True,
        help_text=_(
            "The name people see, e.g. a facet's heading on the search page. Empty "
            "keeps the code's label, or the field's name."
        ),
    )
    groups = models.JSONField(
        _("value groups"),
        default=list,
        blank=True,
        validators=[validate_groups],
        help_text=_(
            "For keyword fields: raw values shown as one facet value, e.g. "
            "“navy”, “marine blue” and “sky blue” as “Blue”. Each is "
            '{"label": …, "values": […], "contains": […]}: '
            "exact values, then words a value contains. Values in no group "
            "stay as they are. Needs a rebuild."
        ),
    )
    options = models.JSONField(
        _("engine options"),
        default=dict,
        blank=True,
        help_text=_(
            "Settings per engine, for experts, merged over the code's: e.g. "
            '{"elasticsearch": {"analyzer": "my_analyzer"}}. Needs a rebuild.'
        ),
    )
    normalizer = models.JSONField(
        _("normalizer"),
        default=list,
        blank=True,
        help_text=_(
            "For added keyword fields: steps that store and compare values without "
            'case, accents or stray spaces, e.g. ["lowercase", "asciifolding"]. '
            "Needs a rebuild."
        ),
    )
    enabled = models.BooleanField(
        _("enabled"),
        default=True,
        help_text=_(
            "For added fields: turn the field off without deleting it. Adding or "
            "removing a field takes effect for documents after a rebuild."
        ),
    )
    code_defaults = models.JSONField(
        _("code defaults when saved"),
        default=dict,
        editable=False,
        help_text=_(
            "For the code's fields: what the code said when this was last saved, "
            "to notice when the code changes under the settings."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "name"], name="sift_field_config_unique"
            )
        ]
        verbose_name = _("field configuration")
        verbose_name_plural = _("field configurations")

    def __str__(self) -> str:
        return f"{self.index_name}.{self.name}"

    @property
    def added(self) -> bool:
        return self.origin != self.Origin.CODE

    @property
    def analyzer_name(self) -> str | None:
        """The analyzer in use: your own, else a built-in one, else none."""
        if self.analyzer is not None:
            return self.analyzer.name
        return self.analyzer_preset or None


class SearchProfile(models.Model):
    """What one kind of search reads, set in the admin (``sift.profiles``):
    the fields it looks in, how much each counts and how each matches. It
    replaces the code's profile of the same key (``main`` for text search,
    ``autocomplete`` as you type) or adds one; deleting it goes back to the
    code's. Applies at once, without a rebuild."""

    index_name = models.CharField(
        _("index"), max_length=200, help_text=_("The search index it searches.")
    )
    key = models.SlugField(
        _("key"),
        max_length=60,
        help_text=_(
            "Its name in code and in search pages' settings: “main” is text "
            "search, “autocomplete” is as you type; another adds a kind of search."
        ),
    )
    label = models.CharField(
        _("label"),
        max_length=100,
        blank=True,
        help_text=_("What people call it, e.g. “Product codes”."),
    )
    description = models.CharField(
        _("description"),
        max_length=300,
        blank=True,
        help_text=_("What it's for, for whoever edits it next."),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    if TYPE_CHECKING:
        fields: "RelatedManager[ProfileField]"

    class Meta:
        ordering = ["index_name", "key"]
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "key"], name="sift_search_profile_unique"
            )
        ]
        verbose_name = _("search profile")
        verbose_name_plural = _("search profiles")

    def __str__(self) -> str:
        return f"{self.index_name}: {self.key}"


class ProfileField(models.Model):
    """One field a search profile reads."""

    class Match(models.TextChoices):
        WORDS = "words", _("Its words, in any order")
        PREFIX = "prefix", _("As you type: the last word may be unfinished")
        FUZZY = "fuzzy", _("Despite typos")
        PHRASE = "phrase", _("The words together, in order")

    profile = models.ForeignKey(
        SearchProfile, on_delete=models.CASCADE, related_name="fields"
    )
    field = models.CharField(
        _("field"),
        max_length=200,
        help_text=_("A searchable field of the index, or a variant of one."),
    )
    boost = models.FloatField(
        _("weight"),
        default=1.0,
        help_text=_(
            "How much a match here counts against the others: 3 counts a match "
            "three times one at weight 1."
        ),
    )
    match = models.CharField(
        _("matching"),
        max_length=10,
        choices=Match.choices,
        default=Match.WORDS,
        help_text=_("How search text matches this field."),
    )

    class Meta:
        ordering = ["profile", "-boost", "field"]
        constraints = [
            models.UniqueConstraint(
                fields=["profile", "field", "match"], name="sift_profile_field_unique"
            )
        ]
        verbose_name = _("profile field")
        verbose_name_plural = _("profile fields")

    def __str__(self) -> str:
        return f"{self.field} ×{self.boost:g}"


class FormSetting(models.Model):
    """An admin adjustment to one entry of a managed search form.

    Forms are defined in code; a form whose author made it manageable
    (``Meta.manageable``) can be adjusted here: entries hidden, relabelled,
    reordered, facets resized or shown as buckets or grouped values, and
    facets added for other index fields. The code stays the default: an
    empty setting keeps what it says.
    """

    class Kind(models.TextChoices):
        FACET = "facet", _("Facet: checkboxes of values")
        RANGE = "range", _("Range: minimum and maximum")

    class Values(models.TextChoices):
        RAW = "raw", _("Each value")
        GROUPED = "grouped", _("Value groups")

    form = models.CharField(
        _("form"),
        max_length=200,
        help_text=_(
            "The form's key, e.g. “shop.products”; an index's name for the "
            "index's default form."
        ),
    )
    name = models.CharField(
        _("entry"),
        max_length=100,
        help_text=_(
            "The form field's name, which is also its name in URLs, e.g. “color”."
        ),
    )
    field = models.CharField(
        _("index field"),
        max_length=100,
        blank=True,
        help_text=_(
            "For entries the admin adds: the index field they filter on. Empty "
            "for the form's own entries."
        ),
    )
    kind = models.CharField(
        _("kind"),
        max_length=10,
        blank=True,
        choices=Kind.choices,
        help_text=_("For entries the admin adds: how visitors pick values."),
    )
    label = models.CharField(
        _("label"),
        max_length=100,
        blank=True,
        help_text=_("The name visitors see. Empty keeps the form's."),
    )
    position = models.IntegerField(
        _("position"),
        null=True,
        blank=True,
        help_text=_("Order in the form, lowest first. Empty keeps the form's."),
    )
    hidden = models.BooleanField(
        _("hidden"),
        default=False,
        help_text=_("Leave this entry out of the form."),
    )
    facet_size = models.PositiveSmallIntegerField(
        _("facet size"),
        null=True,
        blank=True,
        help_text=_(
            "How many values the facet shows, most common first. Empty keeps the "
            "form's."
        ),
    )
    buckets = models.JSONField(
        _("buckets"),
        default=list,
        blank=True,
        validators=[validate_buckets],
        help_text=_(
            "For number and date fields: named ranges shown as checkboxes with "
            "counts instead of minimum and maximum inputs, e.g. “4 stars & up” "
            'from 4. Each is {"label": …, "from": …, "to": …}; “from” is '
            "included, “to” is not. The field has to be a facet."
        ),
    )
    values = models.CharField(
        _("values"),
        max_length=10,
        blank=True,
        choices=Values.choices,
        help_text=_(
            "For keyword fields with value groups: whether the facet offers the "
            "groups or each raw value. Empty keeps the form's."
        ),
    )
    widget = models.CharField(
        _("widget"),
        max_length=40,
        blank=True,
        help_text=_(
            "How a facet shows its values: “checkboxes”, “toggle” (one box for "
            "a yes/no field), “dropdown”, or one the project registers. Colours "
            "and images set for values show beside their labels. Empty keeps the "
            "form's."
        ),
    )
    profile = models.CharField(
        _("search profile"),
        max_length=60,
        blank=True,
        help_text=_(
            "For the search box: which kind of search its text is read with (the "
            "index's search profiles, under Relevance), e.g. “codes”. Empty keeps "
            "the form's, usually text search (“main”)."
        ),
    )
    widget_options = models.JSONField(
        _("widget options"),
        default=dict,
        blank=True,
        help_text=_(
            "The widget's own settings, as each widget defines them: for "
            'checkboxes {"visible": 5} (values shown before “Show more”) and '
            '{"search": "always"} (a box to find values; “auto” when the '
            'list is cut short, “never”); for stars {"out_of": 10}. Empty keeps '
            "the form's."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["form", "position", "name"]
        unique_together = [("form", "name")]
        verbose_name = _("search form setting")
        verbose_name_plural = _("search form settings")

    def __str__(self) -> str:
        return f"{self.form}: {self.name}"


class FormRule(models.Model):
    """An entry of a managed search form adjusted on some pages only: when
    the visitor picked a value, or the page is about it (a category page).

    "When category is shoes, show size first and hide wattage" is two rules.
    The form's settings (``FormSetting``) stay the default; a rule changes
    an entry only where it applies, so a size filter hidden everywhere can
    show on shoe pages alone.
    """

    class Show(models.TextChoices):
        SHOW = "show", _("Show")
        HIDE = "hide", _("Hide")

    form = models.CharField(
        _("form"),
        max_length=200,
        help_text=_(
            "The form's key, e.g. “shop.products”; an index's name for the "
            "index's default form."
        ),
    )
    when = models.CharField(
        _("when"),
        max_length=100,
        help_text=_(
            "What the rule depends on: an entry of the form, e.g. “category”, "
            "applying when the visitor picked the value; or a name the page "
            "gives its form (its URL's, e.g. “category” in /c/<category>/), "
            "applying on pages about the value."
        ),
    )
    equals = models.CharField(
        _("is"),
        max_length=200,
        help_text=_(
            "The value it applies for, as stored (the value in URLs), e.g. "
            "“shoes”. Several picked values apply the rules of each."
        ),
    )
    name = models.CharField(
        _("entry"),
        max_length=100,
        help_text=_("The form entry the rule changes, e.g. “size”."),
    )
    show = models.CharField(
        _("show"),
        max_length=4,
        blank=True,
        choices=Show.choices,
        help_text=_(
            "Show an entry hidden elsewhere, or hide one shown elsewhere. Empty "
            "keeps the form's. Where rules disagree, showing wins: a filter "
            "too many beats one missing."
        ),
    )
    position = models.IntegerField(
        _("position"),
        null=True,
        blank=True,
        help_text=_(
            "Order in the form where the rule applies, lowest first (the form's "
            "entries are 10, 20, 30, …). Empty keeps the form's."
        ),
    )
    label = models.CharField(
        _("label"),
        max_length=100,
        blank=True,
        help_text=_(
            "The name visitors see where the rule applies, e.g. “Shoe size”. "
            "Empty keeps the form's."
        ),
    )
    facet_size = models.PositiveSmallIntegerField(
        _("facet size"),
        null=True,
        blank=True,
        help_text=_(
            "How many values the facet shows where the rule applies. Empty "
            "keeps the form's."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["form", "when", "equals", "name"]
        unique_together = [("form", "when", "equals", "name")]
        verbose_name = _("search form rule")
        verbose_name_plural = _("search form rules")

    def __str__(self) -> str:
        return f"{self.form}: {self.name} when {self.when} is {self.equals}"


class FormPicking(models.Model):
    """Whether a managed search form's facets on one nested field pick
    within one element of it.

    With facets for a variant's colour and size, a visitor ticking "red"
    and "M" usually wants a red M variant; that's what the form does by
    default (or what its code says). A row here decides instead, for forms
    where each facet should stand on its own: a cottage with a sea view
    from one room and a balcony on another still has both.
    """

    form = models.CharField(
        _("form"),
        max_length=200,
        help_text=_(
            "The form's key, e.g. “shop.products”; an index's name for the "
            "index's default form."
        ),
    )
    field = models.CharField(
        _("nested field"),
        max_length=100,
        help_text=_("The nested field whose facets this is about, e.g. “variants”."),
    )
    together = models.BooleanField(
        _("pick within one element"),
        help_text=_(
            "On: values ticked in this field's facets must hold for one "
            "element together (a red M variant), and each facet counts what "
            "the others leave. Off: each facet filters on its own (a red S "
            "variant next to a blue M one also matches)."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["form", "field"]
        unique_together = [("form", "field")]
        verbose_name = _("search form picking")
        verbose_name_plural = _("search form pickings")

    def __str__(self) -> str:
        return f"{self.form}: {self.field} {'together' if self.together else 'apart'}"


class ValueLook(models.Model):
    """One aspect of how one value of a field looks on search pages: its
    label, its colour, its image (``django_sift.looks`` lists the kinds).
    A row per value and kind, so kinds come and go without new columns.
    Presentation only: changes apply at once, without a rebuild."""

    index_name = models.CharField(_("index"), max_length=200)
    field_name = models.CharField(
        _("field"),
        max_length=100,
        help_text=_("The field whose value this is, e.g. “color”."),
    )
    kind = models.CharField(
        _("kind"),
        max_length=40,
        help_text=_("What this sets: “label”, “colour”, “image”, or a project's own."),
    )
    value = models.CharField(
        _("value"),
        max_length=200,
        help_text=_(
            "The value as stored, or a value group's label, e.g. “navy”, “Blue” "
            "or “True”."
        ),
    )
    data = models.CharField(
        _("data"),
        max_length=300,
        help_text=_(
            "The look itself: the label's text, a colour like #1e40af, an "
            "image's address."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "field_name", "kind", "value"]
        unique_together = [("index_name", "field_name", "kind", "value")]
        verbose_name = _("value look")
        verbose_name_plural = _("value looks")

    def __str__(self) -> str:
        return f"{self.index_name}.{self.field_name} {self.kind}: {self.value}"


class ValueLookSource(models.Model):
    """A source of looks a field uses for all its values, e.g. colours from
    colour names (``django_sift.looks.SOURCES``). Values with a look set by
    hand keep theirs."""

    index_name = models.CharField(_("index"), max_length=200)
    field_name = models.CharField(
        _("field"), max_length=100, help_text=_("The field, e.g. “color”.")
    )
    source = models.CharField(
        _("source"),
        max_length=60,
        help_text=_("Which source, e.g. “colour_names”: colours from colour names."),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "field_name", "source"]
        unique_together = [("index_name", "field_name", "source")]
        verbose_name = _("value look source")
        verbose_name_plural = _("value look sources")

    def __str__(self) -> str:
        return f"{self.index_name}.{self.field_name}: {self.source}"


class AppliedSchema(models.Model):
    """The field configuration a backend's documents were last built with."""

    index_name = models.CharField(_("index"), max_length=200)
    backend = models.CharField(_("backend"), max_length=100)
    signature = models.JSONField(_("signature"), default=dict)
    applied_at = models.DateTimeField(_("applied"), auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "backend"], name="sift_applied_schema_unique"
            )
        ]
        verbose_name = _("applied schema")
        verbose_name_plural = _("applied schemas")

    def __str__(self) -> str:
        return f"{self.index_name} on {self.backend}"
