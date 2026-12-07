"""How values look on search pages."""

from django.db import models
from django.utils.translation import gettext_lazy as _


class ValueLook(models.Model):
    """One aspect of how one value of a field looks on search pages: its
    label, its colour, its image (``django_sift.configuration.looks`` lists the kinds).
    A row per value and kind, so kinds come and go without new columns.
    Presentation only: changes apply at once, without a rebuild."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose field's value this is."),
    )
    field = models.CharField(
        _("field"),
        max_length=200,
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
        ordering = ["index_name", "field", "kind", "value"]
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "field", "kind", "value"],
                name="django_sift_value_look_unique",
            )
        ]
        verbose_name = _("value look")
        verbose_name_plural = _("value looks")

    def __str__(self) -> str:
        return f"{self.index_name}.{self.field} {self.kind}: {self.value}"


class ValueLookSource(models.Model):
    """A source of looks a field uses for all its values, e.g. colours from
    colour names (``django_sift.configuration.looks.SOURCES``). Values with a look set by
    hand keep theirs."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose field uses the source."),
    )
    field = models.CharField(
        _("field"), max_length=200, help_text=_("The field, e.g. “color”.")
    )
    source = models.CharField(
        _("source"),
        max_length=60,
        help_text=_("Which source, e.g. “colour_names”: colours from colour names."),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "field", "source"]
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "field", "source"],
                name="django_sift_value_look_source_unique",
            )
        ]
        verbose_name = _("value look source")
        verbose_name_plural = _("value look sources")

    def __str__(self) -> str:
        return f"{self.index_name}.{self.field}: {self.source}"
