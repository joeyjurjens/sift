"""The admin's settings per index field."""

from django.db import models
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _

from django_sift.models.analysis import Analyzer
from django_sift.models.choices import _language_choices, _preset_choices
from django_sift.models.validators import validate_groups

FLAG_HELP = _(
    "Leave empty to keep the default, as your developer set it up. Changing it may need a rebuild, which the index's page tells you."
)


class FieldConfig(models.Model):
    """One field of an index as the admin configures it: a field of the
    index's code with settings over the code's, or a field the admin added,
    read from one of the index's attribute sources.

    For the code's fields, empty settings follow the code, so changes to the
    code still arrive; for added fields every setting is the admin's.
    """

    class Origin(models.TextChoices):
        CODE = "code", _("Set up by your developer")
        ATTRIBUTE = "attribute", _("Added here, from the items' information")
        VARIANT = "variant", _("An extra way to match another field")

    class Type(models.TextChoices):
        KEYWORD = "keyword", _("Exact value: compared whole (colours, brands, sizes)")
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
            "{} {}",
            _(
                "Whether visitors find items by typing words from this field in the search box."
            ),
            FLAG_HELP,
        ),
    )
    filterable = models.BooleanField(
        _("filterable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}",
            _(
                "Whether visitors can narrow results to items with a chosen value of this field."
            ),
            FLAG_HELP,
        ),
    )
    facetable = models.BooleanField(
        _("facetable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}",
            _(
                "Whether search pages can list the field's values with how many items have each, for visitors to tick."
            ),
            FLAG_HELP,
        ),
    )
    sortable = models.BooleanField(
        _("sortable"),
        null=True,
        blank=True,
        help_text=format_lazy(
            "{} {}",
            _(
                "Whether visitors can put results in this field's order, e.g. lowest price first."
            ),
            FLAG_HELP,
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
            "case, accents, stray spaces or characters that don't matter, e.g. "
            '["lowercase", {"remove": " -/"}]. Needs a rebuild.'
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
                fields=["index_name", "name"], name="django_sift_field_config_unique"
            ),
            # What each origin needs, and what only added fields have.
            models.CheckConstraint(
                condition=~models.Q(origin="code")
                | models.Q(source="", key="", variant_of=""),
                name="django_sift_field_config_code",
            ),
            models.CheckConstraint(
                condition=~models.Q(origin="attribute")
                | (~models.Q(source="") & ~models.Q(key="") & ~models.Q(type="")),
                name="django_sift_field_config_attribute",
            ),
            models.CheckConstraint(
                condition=~models.Q(origin="variant") | ~models.Q(variant_of=""),
                name="django_sift_field_config_variant",
            ),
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
