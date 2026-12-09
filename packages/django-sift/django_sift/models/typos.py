"""Typo rules per index, set in the admin (``python_sift.query.typos``)."""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from python_sift.query.typos import Typos
from python_sift.text.words import words


class TypoRules(models.Model):
    """Which typos an index's searches forgive. They replace the code's
    (``Meta.typos``); deleting them goes back to the code's, or to each
    engine's own. Applies at once, without a rebuild."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        unique=True,
        help_text=_("The search index whose searches follow these rules."),
    )
    one_from = models.PositiveSmallIntegerField(
        _("letters before one typo"),
        default=4,
        validators=[MinValueValidator(1), MaxValueValidator(30)],
        help_text=_(
            "A word this long or longer may have one typo: with 4, “lmap” finds "
            "“lamp”, but “tv” never finds “to”."
        ),
    )
    two_from = models.PositiveSmallIntegerField(
        _("letters before two typos"),
        null=True,
        blank=True,
        default=8,
        validators=[MinValueValidator(2), MaxValueValidator(30)],
        help_text=_(
            "A word this long or longer may have two. Leave it empty to forgive "
            "one at most."
        ),
    )
    numbers = models.BooleanField(
        _("typos in words with digits"),
        default=False,
        help_text=_(
            "Whether “iphone 15” may find “iphone 16”. Usually not: a typo there "
            "is another model, size or year."
        ),
    )
    exact = models.TextField(
        _("words kept exact"),
        blank=True,
        help_text=_(
            "Words never read as a typo of another, one per line or separated by "
            "commas: brand names close to common words, say."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name"]
        verbose_name = _("typo rules")
        verbose_name_plural = _("typo rules")

    def __str__(self) -> str:
        return self.index_name

    def clean(self) -> None:
        if self.two_from is not None and self.two_from <= self.one_from:
            raise ValidationError(
                {"two_from": _("Two typos need more letters than one.")}
            )

    def exact_words(self) -> list[str]:
        return sorted(set(words(self.exact)))

    def to_typos(self) -> Typos:
        return Typos(
            self.one_from,
            self.two_from,
            numbers=self.numbers,
            exact=self.exact_words(),
        )
