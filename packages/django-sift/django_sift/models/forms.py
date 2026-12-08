"""The admin's adjustments to managed search forms: entries, rules, picking."""

from django.db import models
from django.utils.translation import gettext_lazy as _

from django_sift.models.validators import validate_buckets


class FormSetting(models.Model):
    """An admin adjustment to one entry of a managed search form.

    Forms are defined in code; a form whose author made it manageable
    (``Meta.manageable``) can be adjusted here: entries hidden, relabelled,
    reordered, facets resized or shown as buckets or grouped values, and
    facets added for other index fields. The code stays the default: an
    empty setting keeps what it says.
    """

    class Kind(models.TextChoices):
        FACET = "facet", _("Filter list: values to tick, with counts")
        RANGE = "range", _("Range: boxes for a minimum and a maximum")

    class Values(models.TextChoices):
        RAW = "raw", _("Each value")
        GROUPED = "grouped", _("Value groups")

    class LastWord(models.TextChoices):
        PREFIX = "prefix", _("Also as the start of a word")
        WHOLE = "whole", _("As a whole word only")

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
        max_length=200,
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
            "index's search profiles, under Relevance), e.g. “lookup”. Empty keeps "
            "the form's, usually text search (“main”)."
        ),
    )
    last_word = models.CharField(
        _("last word"),
        max_length=10,
        blank=True,
        choices=LastWord.choices,
        help_text=_(
            "For the search box: how the last word typed is matched. “Also as "
            "the start of a word” finds “train” and “trail” from “trai”, so "
            "results show while visitors type; whole words still rank first. "
            "“As a whole word only” finds nothing for “trai”. Empty keeps the "
            "form's, which is usually the start of a word too."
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
        constraints = [
            models.UniqueConstraint(
                fields=["form", "name"], name="django_sift_form_setting_unique"
            )
        ]
        verbose_name = _("search form setting")
        verbose_name_plural = _("search form settings")

    def __str__(self) -> str:
        return f"{self.form}: {self.name}"


class FormRule(models.Model):
    """An entry of a managed search form adjusted on some pages only: when
    the visitor picked a value, or the page is about it (a category page).

    "When topic is travel, show region first and hide author" is two rules.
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
            "“travel”. Several picked values apply the rules of each."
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
        constraints = [
            models.UniqueConstraint(
                fields=["form", "when", "equals", "name"],
                name="django_sift_form_rule_unique",
            )
        ]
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
        max_length=200,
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
        constraints = [
            models.UniqueConstraint(
                fields=["form", "field"], name="django_sift_form_picking_unique"
            )
        ]
        verbose_name = _("search form picking")
        verbose_name_plural = _("search form pickings")

    def __str__(self) -> str:
        return f"{self.form}: {self.field} {'together' if self.together else 'apart'}"
