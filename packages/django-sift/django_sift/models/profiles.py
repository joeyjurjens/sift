"""Search profiles: which fields a kind of search reads."""

from typing import TYPE_CHECKING

from django.db import models
from django.utils.translation import gettext_lazy as _

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


class SearchProfile(models.Model):
    """What one kind of search reads, set in the admin (``python_sift.query.profiles``):
    the fields it looks in, how much each counts and how each matches. It
    replaces the code's profile of the same key (``main`` for text search,
    ``autocomplete`` as you type) or adds one; deleting it goes back to the
    code's. Applies at once, without a rebuild."""

    class Words(models.TextChoices):
        ANY = "any", _("Any of them, best matches first")
        ALL = "all", _("All of them")
        ALL_BUT_ONE = "all_but_one", _("All but one of them")
        MOST = "most", _("Three in four of them")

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
        help_text=_("What people call it, e.g. “Reference numbers”."),
    )
    description = models.CharField(
        _("description"),
        max_length=300,
        blank=True,
        help_text=_("What it's for, for whoever edits it next."),
    )
    words = models.CharField(
        _("words a result needs"),
        max_length=20,
        choices=Words.choices,
        default=Words.ANY,
        help_text=_(
            "Of the words visitors type, how many a result must contain, in "
            "fields matched by their words. “All but one” keeps a stray word "
            "from emptying the results; “Three in four” suits long searches."
        ),
    )
    relax = models.BooleanField(
        _("leave out words when nothing matches"),
        default=False,
        help_text=_(
            "When no result has enough of the words, search again without the "
            "last word, and so on, so “blue linen shirt xl” still shows the "
            "blue linen shirts."
        ),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    if TYPE_CHECKING:
        fields: "RelatedManager[ProfileField]"

    class Meta:
        ordering = ["index_name", "key"]
        constraints = [
            models.UniqueConstraint(
                fields=["index_name", "key"], name="django_sift_search_profile_unique"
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
        PREFIX = "prefix", _("While typing: the last word may be unfinished")
        FUZZY = "fuzzy", _("Despite typos")
        PHRASE = "phrase", _("The words together, in order")

    profile = models.ForeignKey(
        SearchProfile,
        on_delete=models.CASCADE,
        related_name="fields",
        verbose_name=_("profile"),
        help_text=_("The search profile that reads this field."),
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
                fields=["profile", "field", "match"],
                name="django_sift_profile_field_unique",
            )
        ]
        verbose_name = _("profile field")
        verbose_name_plural = _("profile fields")

    def __str__(self) -> str:
        return f"{self.field} ×{self.boost:g}"
