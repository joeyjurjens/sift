"""Synonyms, stopwords, curations and ranking rules the admin manages."""

from typing import Any

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

from python_sift.query.ranking import MAX_FACTOR, MIN_FACTOR


class ForAWhile(models.Model):
    """What applies from one moment to another. One stored near the end of
    the calendar has no local time in some zones, which every page showing
    it would fail on: it's read as the nearest one that has, which starts
    or ends it just the same."""

    class Meta:
        abstract = True

    @classmethod
    def from_db(cls, db: Any, field_names: Any, values: Any, **kwargs: Any) -> Any:
        from django_sift.configuration.ranking_rules import FIRST_YEAR, LAST_YEAR

        found = super().from_db(db, field_names, values, **kwargs)
        for name in ("active_from", "active_until"):
            moment = found.__dict__.get(name)
            if moment is None:
                continue
            if moment.year < FIRST_YEAR:
                setattr(found, name, moment.replace(FIRST_YEAR, 1, 1))
            elif moment.year > LAST_YEAR:
                setattr(found, name, moment.replace(LAST_YEAR, 12, 31))
        return found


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
    language = models.CharField(
        _("language"),
        max_length=20,
        blank=True,
        help_text=_(
            "Only for searches in this language, as a code such as “nl” or “en”. "
            "Leave empty to apply the rule in every language. Useful where a site "
            "searches in several languages: “fiets, rijwiel” is Dutch only."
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
        ordering = ["index_name", "language", "rule"]
        verbose_name = _("synonym rule")
        verbose_name_plural = _("synonym rules")

    def __str__(self) -> str:
        return self.rule

    def clean(self) -> None:
        from python_sift.exceptions import InvalidRule
        from python_sift.query.synonyms import parse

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
    language = models.CharField(
        _("language"),
        max_length=20,
        blank=True,
        help_text=_(
            "Only for searches in this language, as a code such as “nl” or “en”. "
            "Leave empty to leave the words out in every language: “de” is a "
            "common Dutch word, but an English search for “de” means something."
        ),
    )
    words = models.TextField(
        _("words"),
        help_text=_(
            "The words to leave out of searches, separated by spaces, commas or new "
            "lines, e.g. “the, a, of, and”. Case is ignored. Phrase searches keep "
            "every word, and a search made only of these words is kept as typed."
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
        ordering = ["index_name", "language"]
        verbose_name = _("stopword list")
        verbose_name_plural = _("stopword lists")

    def __str__(self) -> str:
        return self.index_name or str(_("All indexes"))

    def clean(self) -> None:
        from python_sift.query.stopwords import parse

        if not parse(self.words):
            raise ValidationError({"words": _("Enter at least one word.")})


class Curation(ForAWhile):
    """Hand-picked results: documents pinned to the top of, or hidden from, a
    search, a category's pages, or both; or a search sent to a page."""

    class MatchType(models.TextChoices):
        EXACT = "exact", _("The search is exactly")
        CONTAINS = "contains", _("The search contains")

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
            "The search text this curation is for, e.g. “opening hours”. Case and "
            "punctuation are ignored. Empty: pages without search text, such as "
            "a category page (with “where”), or every listing."
        ),
    )
    when_field = models.CharField(
        _("where field"),
        max_length=200,
        blank=True,
        help_text=_(
            "Only where the results are narrowed to one value of a field, by the "
            "page (a category page) or a ticked filter: pick the field, then type "
            "its value. Empty: wherever the search is."
        ),
    )
    when_value = models.CharField(
        _("where value"),
        max_length=200,
        blank=True,
        help_text=_("The field's value, as stored, e.g. “travel”."),
    )
    redirect = models.CharField(
        _("send visitors to"),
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
            "The ids of the items to show first, in this order. They show only if they also match the visitor's filters."
        ),
    )
    hidden = models.JSONField(
        _("hidden"),
        default=list,
        blank=True,
        help_text=_("The ids of the items to leave out of the results."),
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
        """What it's for, in words: “opening hours”, “topic: travel”,
        “opening hours · topic: travel”, or “pages without search text”."""
        from python_sift.text.words import words

        parts = [f"“{self.query}”"] if words(self.query) else []
        if self.when_field:
            parts.append(f"{self.when_field}: {self.when_value}")
        return " · ".join(parts) or str(_("pages without search text"))

    def clean(self) -> None:
        from python_sift.text.words import words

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
            errors["pinned"] = _(
                "Pin or hide at least one item, or send visitors to a page."
            )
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


class RankingRule(ForAWhile):
    """Items that match some conditions move up or down in results ranked by
    relevance. All rules for a search count together."""

    index_name = models.CharField(
        _("index"),
        max_length=200,
        help_text=_("The search index whose results this rule reorders."),
    )
    conditions = models.JSONField(
        _("conditions"),
        default=list,
        help_text=_(
            "Which items it moves: a list of conditions that are all true of them, "
            "each a field, how to compare it and the values, e.g. "
            "[{“field”: “in_stock”, “op”: “is”, “values”: [true]}]."
        ),
    )
    factor = models.FloatField(
        _("effect"),
        default=2.0,
        validators=[MinValueValidator(MIN_FACTOR), MaxValueValidator(MAX_FACTOR)],
        help_text=_(
            "What an item's relevance is multiplied by: above 1 moves it up, below "
            "1 down. A much better match can still come first."
        ),
    )
    query = models.CharField(
        _("query"),
        max_length=200,
        blank=True,
        help_text=_(
            "Only for searches of these words. Case and punctuation are ignored. "
            "Empty: every search, and pages without search text."
        ),
    )
    match_type = models.CharField(
        _("match"),
        max_length=20,
        choices=Curation.MatchType.choices,
        default=Curation.MatchType.CONTAINS,
        help_text=_(
            "“Exactly” applies only when the visitor typed these words and nothing "
            "else; “contains” also applies when they typed more around them, in order."
        ),
    )
    when_field = models.CharField(
        _("where field"),
        max_length=200,
        blank=True,
        help_text=_(
            "Only where the results are narrowed to one value of a field, by the "
            "page (a category page) or a ticked filter. Empty: wherever the search is."
        ),
    )
    when_value = models.CharField(
        _("where value"),
        max_length=200,
        blank=True,
        help_text=_("The field's value, as stored, e.g. “travel”."),
    )
    enabled = models.BooleanField(
        _("enabled"),
        default=True,
        help_text=_("Turn the rule off without deleting it."),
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
        help_text=_("Why this rule exists, for whoever edits it next."),
    )
    updated_at = models.DateTimeField(_("updated"), auto_now=True)

    class Meta:
        ordering = ["index_name", "pk"]
        verbose_name = _("ranking rule")
        verbose_name_plural = _("ranking rules")

    def __str__(self) -> str:
        return f"{self.described} ({self.index_name})"

    @property
    def described(self) -> str:
        """The items it moves and which way, in words: "In stock is yes:
        much higher"."""
        from django_sift.configuration import ranking_rules
        from python_sift.registry import registry

        name = self.index_name
        index = registry.get(name) if name in registry else None
        items = ranking_rules.in_words(index, self.conditions)
        return f"{items}: {ranking_rules.effect_label(self.factor).lower()}"

    def clean(self) -> None:
        from django_sift.configuration import ranking_rules
        from python_sift.registry import registry
        from python_sift.text.words import words

        errors: dict[str, Any] = {}
        if self.index_name not in registry:
            errors["index_name"] = _("There's no such search index.")
        else:
            index = registry.get(self.index_name)
            try:
                parsed = ranking_rules.parse_all(index, self.conditions)
            except ranking_rules.ConditionError as exc:
                errors["conditions"] = str(exc)
            else:
                self.conditions = [ranking_rules.as_json(index, c) for c in parsed]
            if self.when_field and self.when_field not in ranking_rules.usable_fields(
                index
            ):
                errors["when_field"] = _("Visitors can't narrow results by this field.")
        if self.factor == 1:
            errors["factor"] = _("×1 changes nothing: go above it, or below.")
        if self.query.strip() and not words(self.query):
            errors["query"] = _("Enter at least one word, or leave it empty.")
        if bool(self.when_field) != bool(self.when_value):
            errors["when_value"] = _("Give both the field and its value, or neither.")
        if (
            self.active_from
            and self.active_until
            and self.active_until <= self.active_from
        ):
            errors["active_until"] = _("Must be after “active from”.")
        for name in ("active_from", "active_until"):
            moment = getattr(self, name)
            try:
                if moment is not None:
                    ranking_rules.checked_day(moment.date())
            except ranking_rules.ConditionError as exc:
                errors[name] = str(exc)
        if errors:
            raise ValidationError(errors)
