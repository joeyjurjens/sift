"""Analyzers the admin defines, step by step."""

from typing import TYPE_CHECKING, Any

from django.db import models
from django.utils.translation import gettext_lazy as _

from django_sift.models.choices import (
    _language_choices,
    _step_choices,
    _tokenizer_choices,
)
from django_sift.models.validators import _not_a_preset

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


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
        """The analyzer as ``python_sift.text.analysis.Analyzer``."""
        from python_sift.text.analysis import Analyzer as Spec
        from python_sift.text.analysis import Step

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
        from python_sift.text.analysis import Step

        options: dict[str, Any] = {}
        if self.kind in ("stop", "stemmer") and self.language:
            options["language"] = self.language
        if self.kind in ("prefixes", "infixes", "length"):
            if self.minimum is not None:
                options["min"] = self.minimum
            if self.maximum is not None:
                options["max"] = self.maximum
        return Step(self.kind, options)
