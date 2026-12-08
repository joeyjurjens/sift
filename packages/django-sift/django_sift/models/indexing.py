"""The index registry's admin entry, recorded index jobs, pending changes
and the schema each backend was last given."""

from django.conf import settings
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
                "use_search_preview",
                "Can use the search preview, which shows every stored field",
            )
        ]
        verbose_name = _("search index")
        verbose_name_plural = _("search indexes")


class IndexJob(models.Model):
    """One run of an indexing action, for history and progress in the admin."""

    class Action(models.TextChoices):
        SETUP = "setup", _("Prepare storage")
        UPDATE = "update", _("Refresh items")
        REBUILD = "rebuild", _("Rebuild")
        CLEAR = "clear", _("Remove all items")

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
        help_text=_(
            "Where the job wrote: the name of the storage in the SEARCH_BACKENDS "
            "setting, e.g. “default”."
        ),
    )
    action = models.CharField(
        _("action"),
        max_length=20,
        choices=Action.choices,
        help_text=_(
            "What the job did. Prepare storage creates the place the items are "
            "stored in; refresh items reads every item from the site again and "
            "saves it in place; rebuild builds the search index again and switches "
            "over at once where the engine can; remove all items empties it."
        ),
    )
    partition = models.CharField(
        _("partition"),
        max_length=100,
        blank=True,
        help_text=_(
            "For a search index kept in parts (one per language, or per customer): "
            "the part the job ran on, e.g. “nl”. Empty: all of them."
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
        _("items"),
        default=0,
        help_text=_("Items written so far; updated after every batch while running."),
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
        indexes = [
            # The order a flush pages through the outbox in.
            models.Index(fields=["changed_at", "id"], name="django_sift_pending_order")
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "object_pk"],
                name="django_sift_pending_change_unique",
            )
        ]

    def __str__(self) -> str:
        return f"{self.index_name} #{self.object_pk}"


class AppliedSchema(models.Model):
    """The field configuration a backend's documents were last built with."""

    index_name = models.CharField(
        _("index"), max_length=200, help_text=_("The search index.")
    )
    backend = models.CharField(
        _("backend"),
        max_length=100,
        help_text=_("The backend's alias in SEARCH_BACKENDS."),
    )
    signature = models.JSONField(
        _("signature"),
        default=dict,
        help_text=_(
            "The fields' settings the documents were built with, compared with "
            "the current ones to tell when a rebuild is needed."
        ),
    )
    applied_at = models.DateTimeField(
        _("applied"), auto_now=True, help_text=_("When the last rebuild applied it.")
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "backend"],
                name="django_sift_applied_schema_unique",
            )
        ]
        verbose_name = _("applied schema")
        verbose_name_plural = _("applied schemas")

    def __str__(self) -> str:
        return f"{self.index_name} on {self.backend}"
