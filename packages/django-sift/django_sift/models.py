from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _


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
        return f"{self.get_action_display()} {self.index_name} on {self.backend}"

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
    """Hand-picked results for a query: documents pinned to the top, or hidden."""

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
        help_text=_(
            "The search text this curation is for, e.g. “summer sale”. Case and "
            "punctuation are ignored."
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
    pinned_ids = models.TextField(
        _("pinned documents"),
        blank=True,
        help_text=_(
            "Document ids to show first, one per line, in the order they should appear. "
            "They are shown only if they also match the search's filters."
        ),
    )
    hidden_ids = models.TextField(
        _("hidden documents"),
        blank=True,
        help_text=_("Document ids to leave out of the results, one per line."),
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
        return f"{self.query} ({self.index_name})"

    def clean(self) -> None:
        from sift.query.synonyms import words

        errors = {}
        if not words(self.query):
            errors["query"] = _("Enter at least one word.")
        if not self.pinned and not self.hidden:
            errors["pinned_ids"] = _("Pin or hide at least one document.")
        overlap = set(self.pinned) & set(self.hidden)
        if overlap:
            errors["hidden_ids"] = _("Pinned and hidden at once: %(ids)s") % {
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

    @staticmethod
    def split_ids(text: str) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(line.strip() for line in text.splitlines() if line.strip())
        )

    @property
    def pinned(self) -> tuple[str, ...]:
        return self.split_ids(self.pinned_ids)

    @property
    def hidden(self) -> tuple[str, ...]:
        return self.split_ids(self.hidden_ids)


class SearchQuery(models.Model):
    """How often a query was searched, and how often it found nothing.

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
