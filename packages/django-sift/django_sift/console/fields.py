"""Fields: what an index stores and how. A list of every field, a page per
field, and adding fields from what the documents' attributes hold.

Everything saves through ``django_sift.configuration.changes``, so
a change looks the same wherever it was made.
"""

import dataclasses
import json
import re
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from django import forms
from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.configuration import changes, variants
from django_sift.configuration.looks import can_have_looks
from django_sift.console import access, cleaning, display, glossary, languages
from django_sift.console.base import IndexPage, index_title, pending_fields
from django_sift.console.capabilities import Capabilities
from django_sift.console.cleaning import CleaningForm
from django_sift.console.controls import (
    NO,
    YES,
    Switch,
    SwitchField,
    WeightField,
    WeightInput,
    on,
)
from django_sift.console.previews import variants as variant_previews
from django_sift.console.relevance import KEYWORD_MATCH_CHOICES
from django_sift.models import Analyzer, FieldConfig
from python_sift import configuration as sift_configuration
from python_sift.query import profiles
from python_sift.query.profiles import AUTOCOMPLETE, MAIN
from python_sift.schema.attributes import sample
from python_sift.schema.fields import Field, KeywordField, ListField, TextField
from python_sift.schema.index import Index
from python_sift.text.analysis import PRESETS
from python_sift.text.languages import LANGUAGES
from python_sift.text.normalizers import INSENSITIVE, Normalizer

FLAGS = glossary.FIELD_USES
DEFAULT = ""
CLEANING_PREVIEWED = 6
"""Values the cleaning preview shows."""
WHOLE = "whole"
"""The variant recipe that text searches match by whole value."""
FORM_ID = "sift-field-form"
"""The field page's form, which the settings under "Advanced" belong to."""
TYPES = {
    **{
        value: label.split(":")[0].split(" (")[0]
        for value, label in FieldConfig.Type.choices
    },
    "geo_point": _("Place on a map"),
}


def suggested_name(key: str) -> str:
    """A field name for an attribute key: lowercase, underscores."""
    name = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
    return name if name and name[0].isalpha() else f"attr_{name}"


def offered_recipes(
    declared: Field[Any], can: Capabilities
) -> list[variants.VariantRecipe]:
    """The variant recipes that fit the field and work on its engines."""
    return [
        recipe
        for recipe in variants.recipes_for(declared)
        if recipe.requires is None or can.can(recipe.requires)
    ]


def ignored_settings(declared: Field[Any], can: Capabilities) -> list[str]:
    """Settings the field has (from code or saved here) that its engines
    don't use, each as a sentence: the page shows these instead of
    controls that would change nothing."""
    inner = declared.element
    engines = can.engine_names
    found = []
    language = getattr(inner, "language", None)
    if language and not can.languages:
        name = LANGUAGES[language].name if language in LANGUAGES else language
        found.append(
            str(
                _(
                    "Its language is set to %(language)s, but %(engines)s doesn't "
                    "read text by language: its words match as they're written."
                )
            )
            % {"language": name, "engines": engines}
        )
    analyzer = getattr(inner, "analyzer", None)
    if analyzer is not None and not can.analyzers:
        found.append(
            str(
                _(
                    "It's set to the word handling “%(analyzer)s”, but %(engines)s "
                    "can't apply it: its words match the engine's own way."
                )
            )
            % {"analyzer": analyzer.label or analyzer.name, "engines": engines}
        )
    if declared.options and not can.field_options:
        found.append(
            str(_("It has search engine options, which %(engines)s doesn't read."))
            % {"engines": engines}
        )
    return found


def type_label(declared: Field[Any]) -> str:
    """The field's type in words, e.g. "Keyword" or "Whole number, several"."""
    kind = declared.element.type_name
    label = str(TYPES.get(kind, kind.replace("_", " ").capitalize()))
    if isinstance(declared, ListField):
        return str(_("%(type)s, several")) % {"type": label}
    return label


UNITS = {
    unit.lower(): unit
    for unit in (
        "g kg mg l ml cl dl m cm mm km A V W kW kWh Wh mAh Hz dB h ft lb oz px dpi"
    ).split()
}
"""Units a key often ends with ("weight_g"), written as units are."""


def key_label(key: str) -> str:
    """A label for an attribute's key: "weight_g" becomes "Weight (g)"."""
    words = key.replace(".", "_").split("_")
    unit = UNITS.get(words[-1].lower()) if len(words) > 1 else None
    if unit is not None:
        words = words[:-1]
    label = " ".join(words).capitalize()
    return f"{label} ({unit})" if unit else label


def _display_label(index: type[Index], name: str) -> str:
    """A field's label, or its name where it isn't a field (any more)."""
    declared = index.get_fields().get(name) if name else None
    return declared.display_label if declared is not None else name


@dataclass
class FieldSummary:
    name: str
    label: str
    type: str
    origin: str
    """``code``, ``customized`` (the admin changed it) or ``added``."""
    uses: list[dict[str, Any]] = field(default_factory=list)
    detail: str = ""
    pending: bool = False
    problem: str = ""
    url: str = ""
    members: list[dict[str, Any]] = field(default_factory=list)
    """For a field stored once per language or per key (``title_en``,
    ``price_retail``): each stored field, ``{"label": "en", "url": ...}``;
    the row stands for all of them."""
    stored_as: str = ""
    """What the members are, e.g. "per language"."""
    group: str = ""
    """For an object or nested field's sub-field: that field, under which
    the list shows it by its own name (``short``)."""
    group_kind: str = ""
    group_label: str = ""
    short: str = ""

    @property
    def used(self) -> bool:
        return any(use["on"] for use in self.uses)


class FieldList(IndexPage):
    tab = "fields"
    template_name = "sift/console/fields/list.html"
    can: Capabilities

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        index_name = self.index._meta.name
        rows = FieldConfig.objects.filter(index_name=index_name)
        customized = {row.name: row for row in rows if not row.added}
        added = {row.name: row for row in rows if row.added}
        effective = self.index.get_fields()
        summaries = []
        self.can = self.capabilities()
        for field_name, declared in self.index._fields.items():
            if not configuration.editable(declared):
                continue
            current = effective.get(field_name, declared)
            setting = customized.get(field_name)
            summaries.append(
                self._summary(
                    field_name,
                    current,
                    "customized" if setting else "code",
                    changed={
                        f for f in FLAGS if setting and getattr(setting, f) is not None
                    },
                )
            )
        for field_name, row in added.items():
            current = effective.get(field_name)
            summary = self._summary(
                field_name, current, "added", changed=set(), row=row
            )
            if current is None:
                summary.problem = configuration.added_problem(
                    self.index,
                    configuration.added_field(row),
                    {name for name, other in added.items() if not other.variant_of},
                ) or str(_("Not in the index."))
            summaries.append(summary)
        context = self.context(request)
        pending = pending_fields(context)
        for summary in summaries:
            summary.pending = (
                summary.name in pending or f"{summary.name}_grouped" in pending
            )
        summaries = self._grouped(summaries)
        self._under_objects(summaries)
        context.update(
            fields=summaries,
            can_edit=access.has_perm(request, *access.EDIT_FIELDS),
            add_url=self.host.url("add_field", name),
        )
        return self.respond(request, context)

    def _grouped(self, summaries: list[FieldSummary]) -> list[FieldSummary]:
        """Fields stored once per language (``python_sift.schema.translations``) or per key
        (``python_sift.schema.dimensions``) as one row under their declared name, listing
        the stored ones; each keeps its own page and settings."""
        fields = self.index.get_fields()
        found: list[FieldSummary] = []
        rows: dict[str, FieldSummary] = {}
        for summary in summaries:
            declared = fields.get(summary.name)
            origin = (
                getattr(declared, "translated_from", None)
                or getattr(declared, "varies_from", None)
                if declared is not None
                else None
            )
            if not origin:
                found.append(summary)
                continue
            base, part = origin[0], origin[-1]
            row = rows.get(base)
            if row is None:
                row = dataclasses.replace(
                    summary,
                    name=base,
                    stored_as=str(_("one per language"))
                    if getattr(declared, "translated_from", None)
                    else str(_("per %(dimension)s") % {"dimension": origin[1]}),
                    members=[],
                )
                rows[base] = row
                found.append(row)
            row.members.append(
                {"label": part, "url": summary.url, "name": summary.name}
            )
            row.pending = row.pending or summary.pending
            if summary.origin == "customized":
                row.origin = "customized"
        return found

    def _under_objects(self, summaries: list[FieldSummary]) -> None:
        """Sub-fields of an object or nested field, marked to show together
        under it (they are declared together, so already adjacent)."""
        for summary in summaries:
            declared = self.index._fields.get(summary.name)
            parent = getattr(declared, "parent", None)
            if parent is None:
                continue
            summary.group = parent.name
            summary.group_label = parent.name.replace("_", " ").capitalize()
            summary.group_kind = (
                str(_("a list of objects, each kept whole"))
                if parent.nested
                else str(_("object"))
            )
            summary.short = summary.name.removeprefix(f"{parent.name}.")

    def _summary(
        self,
        field_name: str,
        current: Field[Any] | None,
        origin: str,
        *,
        changed: set[str],
        row: FieldConfig | None = None,
    ) -> FieldSummary:
        url = self.host.url("field", self.index._meta.name, field_name)
        if current is None:  # an added field the index can't take right now
            assert row is not None
            return FieldSummary(
                field_name, row.label or field_name, row.type, origin, url=url
            )
        uses = [
            {
                "label": label,
                "on": bool(getattr(current, flag)),
                "changed": flag in changed,
            }
            for flag, label in glossary.FIELD_USE_CHIPS.items()
        ]
        inner = current.element
        detail = []
        if isinstance(inner, TextField):
            if inner.analyzer is not None and self.can.analyzers:
                detail.append(
                    str(_("word handling: %(name)s"))
                    % {"name": inner.analyzer.label or inner.analyzer.name}
                )
            if inner.language and self.can.languages:
                detail.append(
                    LANGUAGES[inner.language].name
                    if inner.language in LANGUAGES
                    else inner.language
                )
            if inner.boost not in (None, 1, 1.0):
                detail.append(str(_("importance ×%(value)g")) % {"value": inner.boost})
        grouped = self.index.get_fields().get(f"{field_name}_grouped")
        if (
            grouped is not None
            and grouped.grouping is not None
            and grouped.variant_of == field_name
        ):
            count = len(grouped.grouping.groups)
            detail.append(str(_("%(count)d value groups")) % {"count": count})
        if getattr(current, "summaries", None):
            detail.append(str(_("sorts by its lowest or highest value")))
        if row is not None and row.variant_of:
            detail.append(
                str(_("an extra way to match %(field)s"))
                % {"field": _display_label(self.index, row.variant_of)}
            )
        elif row is not None:
            detail.append(
                str(_("from %(source)s.%(key)s"))
                % {"source": row.source, "key": row.key}
            )
        return FieldSummary(
            field_name,
            current.display_label,
            type_label(current),
            origin,
            uses=uses,
            detail=" · ".join(detail),
            url=url,
        )


class FieldForm(forms.Form):
    """One field's settings. For a code field, "Default" keeps the code's."""

    label = forms.CharField(required=False, max_length=100)
    boost = WeightField(required=False, min_value=0)
    language = forms.ChoiceField(required=False)
    analyzer = forms.ChoiceField(required=False)
    groups = forms.CharField(required=False, widget=forms.HiddenInput)
    options = forms.CharField(
        required=False, widget=forms.Textarea(attrs={"rows": 6, "spellcheck": "false"})
    )

    def __init__(
        self,
        *args: Any,
        code: dict[str, Any] | None,
        declared: Field[Any],
        can: Capabilities,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.code = code
        for flag in FLAGS:
            # On or off as a switch; "" (the code's value) is still taken.
            self.fields[flag] = forms.ChoiceField(
                required=False,
                choices=[(DEFAULT, ""), (YES, _("Yes")), (NO, _("No"))],
                widget=Switch,
            )
        if isinstance(declared, ListField):
            self.fields["sortable"].disabled = True
            self.fields["sortable"].help_text = _(
                "A list of values can't be sorted by."
            )
        language_default = (
            _("Default (%(value)s)")
            % {
                "value": LANGUAGES[code["language"]].name
                if code["language"] in LANGUAGES
                else _("as the search engine reads it")
            }
            if code is not None
            else _("As the search engine reads it")
        )
        self._choices("language").choices = [
            ("", language_default),
            *((key, language.name) for key, language in LANGUAGES.items()),
        ]
        yours = [(a.name, str(a)) for a in Analyzer.objects.all()]
        self._choices("analyzer").choices = [
            ("", _("Default") if code is not None else _("None")),
            (_("Built in"), [(key, preset.label) for key, preset in PRESETS.items()]),
            *([(_("Yours"), yours)] if yours else []),
        ]
        # Settings the engines don't use aren't offered; saving keeps theirs.
        for name, used in (
            ("language", can.languages),
            ("analyzer", can.analyzers),
            ("options", can.field_options),
        ):
            if not used:
                del self.fields[name]
            else:
                # Shown under "Advanced", outside the form's element.
                self.fields[name].widget.attrs["form"] = FORM_ID
        # Empty, the field shows by its own label: the code's, else its name made readable.
        self.fields["label"].widget.attrs["placeholder"] = declared.display_label
        self.fields["boost"].widget.attrs["aria-label"] = _("Importance")

    def _choices(self, name: str) -> forms.ChoiceField:
        field = self.fields[name]
        assert isinstance(field, forms.ChoiceField)
        return field

    def clean_groups(self) -> list[dict[str, Any]]:
        try:
            value = json.loads(self.cleaned_data.get("groups") or "[]")
        except ValueError:
            raise forms.ValidationError(
                _("The value groups aren't valid JSON.")
            ) from None
        if not isinstance(value, list):
            raise forms.ValidationError(_("Value groups are a list."))
        return value

    def offers(self, name: str) -> bool:
        return name in self.fields

    def clean_options(self) -> dict[str, Any]:
        raw = (self.cleaned_data.get("options") or "").strip()
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except ValueError as exc:
            raise forms.ValidationError(
                _("Not valid JSON: %(error)s") % {"error": exc}
            ) from None
        if not isinstance(value, dict) or not all(
            isinstance(v, dict) for v in value.values()
        ):
            raise forms.ValidationError(
                _('Options are per engine: {"elasticsearch": {...}, "solr": {...}}.')
            )
        return value


def code_boost(code: dict[str, Any] | None) -> float:
    """The weight the code gives a field: 1 unless it says otherwise."""
    boost = code.get("boost") if code is not None else None
    return 1.0 if boost is None else float(boost)


def _lists_values(declared: Field[Any]) -> bool:
    """Whether visitors may see the field's values (groups and looks
    matter): not for a variant that's only matched or sorted on."""
    return not declared.variant_of or declared.facetable


def _switch(value: bool | None, default: bool) -> str:
    return YES if (default if value is None else value) else NO


class FieldPage(IndexPage):
    tab = "fields"
    template_name = "sift/console/fields/field.html"
    edit_permissions = access.EDIT_FIELDS

    def setup(self, request: HttpRequest, *args: Any, **kwargs: Any) -> None:
        super().setup(request, *args, **kwargs)
        self.field_name = kwargs["field"]

    @cached_property
    def row(self) -> FieldConfig | None:
        """The admin's row for the field, of any origin: read once a request."""
        return (
            FieldConfig.objects.filter(
                index_name=self.index._meta.name, name=self.field_name
            )
            .select_related("analyzer")
            .first()
        )

    @cached_property
    def loaded(self) -> tuple[Field[Any], dict[str, Any] | None, FieldConfig | None]:
        """The field, the code's defaults (for a code field) and the added
        field's row (for one the admin added)."""
        index_name = self.index._meta.name
        row = self.row
        if row is not None and row.origin != FieldConfig.Origin.CODE:
            declared = self.index.get_fields().get(self.field_name)
            if declared is None:
                declared = sift_configuration.build(
                    self.index,
                    configuration.added_field(row),
                    fields=self.index.get_fields(),
                )
            return declared, None, row
        declared = self.index._fields.get(self.field_name)
        if declared is None or not configuration.editable(declared):
            raise Http404(f"{index_name} has no field {self.field_name!r}.")
        return declared, configuration.code_defaults(declared), None

    def _values(self) -> changes.FieldValues:
        """The field's settings as saved, a fresh copy to change."""
        return (
            changes.FieldValues.of(self.row)
            if self.row is not None
            else changes.FieldValues()
        )

    def _display(self, data: Any = None) -> Any:
        """The rows of how values look, for a keyword field; else ``None``."""
        declared, _code, _added = self.loaded
        if not can_have_looks(declared) or not _lists_values(declared):
            return None
        values = self._values()
        return display.DisplayFormSet(
            data,
            prefix="display",
            initial=display.rows(
                self.index, self.request, self.field_name, values.groups or []
            ),
        )

    def _sources(self, data: Any = None) -> Any:
        declared, _code, _added = self.loaded
        if not can_have_looks(declared) or not _lists_values(declared):
            return None
        return display.SourcesForm(
            data,
            prefix="looks",
            initial={
                "sources": configuration.look_sources(
                    self.index._meta.name, self.field_name
                )
            },
        )

    def _form(self, data: Any = None) -> FieldForm:
        declared, code, added = self.loaded
        values = self._values()
        initial = {
            **{
                flag: _switch(
                    getattr(values, flag), bool(code[flag]) if code else False
                )
                for flag in FLAGS
            },
            "label": values.label,
            "boost": values.boost if values.boost is not None else code_boost(code),
            "language": values.language,
            "analyzer": values.analyzer.name
            if values.analyzer
            else values.analyzer_preset,
            "groups": json.dumps(values.groups or []),
            "options": json.dumps(values.options, indent=2) if values.options else "",
        }
        return FieldForm(
            data,
            initial=initial,
            code=code,
            declared=declared,
            can=self.capabilities(),
        )

    def get(self, request: HttpRequest, name: str, field: str) -> HttpResponse:
        return self._page(request, self._form(), self._display())

    def post(self, request: HttpRequest, name: str, field: str) -> HttpResponse:
        action = request.POST.get("action", "save")
        here = self.host.url("field", name, field)
        if action == "add_variant":
            declared, _code, _added = self.loaded
            offered = {r.name for r in offered_recipes(declared, self.capabilities())}
            if request.POST.get("recipe", "") not in offered:
                return self._page(
                    request,
                    self._form(),
                    self._display(),
                    variant_error=str(_("Pick one of the recipes shown.")),
                )
            return self._add_variant(request, field)
        if action == "use_main":
            variant = request.POST.get("variant", "")
            declared = self.index.get_fields().get(variant)
            if declared is None or declared.variant_of != field:
                raise Http404(f"{field} has no variant {variant!r}.")
            try:
                changes.add_to_profile(
                    self.index, MAIN, variant, match="words", replace=True
                )
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request,
                    _(
                        "The search box now looks in %(name)s. Its importance is "
                        "under Ranking and synonyms."
                    )
                    % {"name": declared.display_label},
                )
            return HttpResponseRedirect(here)
        if action == "use_typing":
            variant = request.POST.get("variant", "")
            declared = self.index.get_fields().get(variant)
            if declared is None or declared.variant_of != field:
                raise Http404(f"{field} has no variant {variant!r}.")
            try:
                changes.add_to_profile(self.index, AUTOCOMPLETE, variant)
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request,
                    _(
                        "The “As you type” search now reads %(name)s, matching "
                        "the start of words. Its importance is under Ranking and "
                        "synonyms."
                    )
                    % {"name": variant},
                )
            return HttpResponseRedirect(here)
        if action == "reset":
            changes.reset_field(self.index, field)
            messages.success(
                request,
                _("%(field)s is as your developer set it up again.") % {"field": field},
            )
            return HttpResponseRedirect(here)
        if action == "remove":
            try:
                changes.remove_added_field(self.index, field)
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
                return HttpResponseRedirect(here)
            messages.success(
                request,
                _("Removed %(field)s. A rebuild takes it out of the items.")
                % {"field": field},
            )
            return HttpResponseRedirect(self.host.url("fields", name))
        form = self._form(request.POST)
        # Posts without the switches (not from the page) keep the cleaning.
        cleans = (
            self._cleaning(request.POST)
            if any(key.startswith("clean-") for key in request.POST)
            else None
        )
        if cleans is not None and not cleans.is_valid():
            return self._page(request, form, self._display(), cleans=cleans)
        # Pages without the card (a field that's not keyword) send no rows.
        shown = (
            self._display(request.POST)
            if "display-TOTAL_FORMS" in request.POST
            else None
        )
        sources = self._sources(request.POST) if shown is not None else None
        if (
            form.is_valid()
            and (shown is None or shown.is_valid())
            and (sources is None or sources.is_valid())
        ):
            try:
                with transaction.atomic():
                    if sources is not None:
                        changes.save_look_sources(
                            self.index, self.field_name, sources.cleaned_data["sources"]
                        )
                    if shown is not None:
                        for kind, values in display.submitted(shown).items():
                            changes.save_looks(
                                self.index, self.field_name, kind, values
                            )
                    self._save(form, cleans)
            except changes.ChangeError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, _("Saved %(field)s.") % {"field": field})
                return HttpResponseRedirect(here)
        return self._page(
            request, form, shown or self._display(), sources, cleans=cleans
        )

    def _add_variant(self, request: HttpRequest, field: str) -> HttpResponse:
        chosen = variants.RECIPES[request.POST.get("recipe", "")]
        keyword = chosen.type == "keyword"
        # A post without the switches (not from the page) keeps the recipe's.
        cleans = (
            CleaningForm(request.POST, prefix="variant-clean")
            if keyword and any(key.startswith("variant-clean-") for key in request.POST)
            else None
        )
        searching = (
            VariantSearchForm(request.POST)
            if keyword and chosen.flags.get("searchable")
            else None
        )
        if (cleans is not None and not cleans.is_valid()) or (
            searching is not None and not searching.is_valid()
        ):
            return self._page(
                request,
                self._form(),
                self._display(),
                variant_error=str(_("Check the marked settings.")),
                variant_forms=(cleans, searching),
            )
        try:
            with transaction.atomic():
                made = changes.add_variant(
                    self.index,
                    field,
                    chosen.name,
                    name=request.POST.get("name", "").strip(),
                    language=request.POST.get("language", ""),
                    normalizer=cleans.normalizer()
                    if cleans is not None
                    else changes.Recipe.NORMALIZER,
                )
                configuration.loader.invalidate()
                if searching is not None and searching.cleaned_data["search"]:
                    changes.add_to_profile(
                        self.index,
                        MAIN,
                        made.name,
                        match=searching.cleaned_data["match"],
                        boost=searching.cleaned_data["boost"],
                        replace=True,
                    )
        except changes.ChangeError as exc:
            return self._page(
                request,
                self._form(),
                self._display(),
                variant_error=str(exc),
                variant_forms=(cleans, searching),
            )
        searched = searching is not None and searching.cleaned_data["search"]
        messages.success(
            request,
            (
                _(
                    "Added %(name)s, and the search box looks in it. A rebuild fills it in."
                )
                if searched
                else _("Added %(name)s. A rebuild fills it in.")
            )
            % {"name": made.name},
        )
        return HttpResponseRedirect(
            self.host.url("field", self.index._meta.name, made.name)
        )

    def _save(self, form: FieldForm, cleans: CleaningForm | None = None) -> None:
        declared, code, added = self.loaded
        data = form.cleaned_data
        values = self._values()
        for flag in FLAGS:
            if form.fields[flag].disabled:
                continue
            choice = data.get(flag) or DEFAULT
            # The code's own value, chosen again, follows the code.
            follows = code is not None and (
                choice == DEFAULT or (choice == YES) == bool(code[flag])
            )
            setattr(values, flag, None if follows else choice == YES)
        values.label = data["label"]
        boost = data["boost"]
        values.boost = None if boost is None or boost == code_boost(code) else boost
        if form.offers("language"):
            values.language = data["language"] or ""
        if form.offers("analyzer"):
            values.analyzer, values.analyzer_preset = changes.resolve_analyzer(
                data["analyzer"] or None
            )
        values.groups = data["groups"]
        if form.offers("options"):
            values.options = data["options"]
        if cleans is not None:
            normalizer = cleans.normalizer()
            values.normalizer = normalizer.as_data() if normalizer is not None else []
        changes.save_field(self.index, self.field_name, values)

    def _cleaning(self, data: Any = None) -> CleaningForm | None:
        """How an added keyword field's values are cleaned; the code's
        fields keep their code's."""
        row = self.row
        if row is None or not row.added or row.type != FieldConfig.Type.KEYWORD:
            return None
        current = Normalizer.from_data(row.normalizer or ())
        return CleaningForm(data, initial=CleaningForm.initial_of(current))

    def _cleaned_values(self) -> list[str]:
        """Values to show cleaning on: a variant's field's, as people typed
        them, else the field's own."""
        row = self.row
        name = (
            row.variant_of
            if row is not None and row.added and row.variant_of
            else self.field_name
        )
        return variant_previews.samples(
            self.index, name, self.request, limit=CLEANING_PREVIEWED
        )

    def _page(
        self,
        request: HttpRequest,
        form: FieldForm,
        shown: Any = None,
        sources: Any = None,
        variant_error: str = "",
        cleans: CleaningForm | None = None,
        variant_forms: tuple[Any, Any] = (None, None),
    ) -> HttpResponse:
        declared, code, added = self.loaded
        inner = declared.element
        data = self.context(request)
        setting = (
            self.row
            if self.row is not None and self.row.origin == FieldConfig.Origin.CODE
            else None
        )
        pending = pending_fields(data)
        current = self.index.get_fields().get(self.field_name, declared)
        data["crumbs"][-1]["url"] = self.host.url("fields", self.index._meta.name)
        data["crumbs"].append({"label": current.display_label, "url": ""})
        values = self._values()
        flags = {
            flag: {
                "field": form[flag],
                "label": label,
                "help": help_text,
                "code": bool(code[flag]) if code is not None else None,
                "changed": code is not None
                and getattr(values, flag) is not None
                and getattr(values, flag) != bool(code[flag]),
            }
            for flag, (label, help_text) in FLAGS.items()
        }
        searched = on(form["searchable"].value())
        variants_context = self._variants(declared, variant_forms, request)
        cleans = cleans if cleans is not None else self._cleaning()
        advanced_set = bool(
            values.language
            or values.analyzer
            or values.analyzer_preset
            or values.options
            or variant_error
            or request.GET.get("variant") == WHOLE
            or any(name in form.errors for name in ("language", "analyzer", "options"))
        )
        found_languages = languages.of_index(self.index)
        per_language = (
            found_languages.names
            if found_languages is not None
            and found_languages.kind == languages.Kind.PARTITIONS
            and isinstance(inner, TextField)
            else ""
        )
        hint = [
            str(part)
            for shown, part in (
                (
                    isinstance(inner, TextField) and form.offers("language"),
                    _("language"),
                ),
                (
                    isinstance(inner, TextField) and form.offers("analyzer"),
                    _("word handling"),
                ),
                (
                    variants_context["variants"] is not None,
                    _("extra ways to match"),
                ),
                (form.offers("options"), _("search engine options")),
            )
            if shown
        ]
        data.update(
            {
                "title": f"{current.display_label} · {index_title(self.index)}",
                "field_name": self.field_name,
                "field_label": current.display_label,
                "flags": flags,
                "searched": searched,
                "code_boost": f"{code_boost(code):g}",
                "boost_changed": values.boost is not None
                and values.boost != code_boost(code),
                "main_weight": self._main_weight(),
                "weights_url": self.host.url("relevance", self.index._meta.name),
                "has_advanced": bool(hint)
                or bool(ignored_settings(current, data["can"])),
                "advanced_open": advanced_set,
                "advanced_hint": ", ".join(hint).capitalize(),
                "siblings": self._siblings(declared),
                "per_language": per_language,
                "declared": declared,
                "type_label": type_label(declared),
                "added": added,
                "customized": setting is not None,
                "form": form,
                "display": shown,
                "sources": sources if sources is not None else self._sources(),
                "source_cards": display.source_cards(
                    sources if sources is not None else self._sources(),
                    [form.initial for form in shown.forms],
                )
                if shown is not None
                else [],
                "looks_preview": display.saved_preview(
                    self.index, request, self.field_name
                )
                if shown is not None
                else None,
                "looks_url": self.host.url(
                    "field_looks", self.index._meta.name, self.field_name
                ),
                "is_text": isinstance(inner, TextField),
                "ignored": ignored_settings(
                    self.index.get_fields().get(self.field_name, declared), data["can"]
                ),
                "groupable": changes.can_have_groups(declared)
                and _lists_values(declared),
                "field_pending": self.field_name in pending
                or f"{self.field_name}_grouped" in pending,
                "field_notices": [
                    n for n in data["notices"] if n.subject == self.field_name
                ],
                "can_edit": access.has_perm(request, *access.EDIT_FIELDS),
                "groups_url": self.host.url("groups", self.index._meta.name),
                "fields_url": self.host.url("fields", self.index._meta.name),
                "analyzers_url": self.host.url("analyzers"),
                "variant_error": variant_error,
                "cleaning": cleans,
                "cleaning_preview": cleaning.preview(
                    cleans.shown(), self._cleaned_values()
                )
                if cleans is not None
                else None,
                "cleaning_url": self.host.url(
                    "field_cleaning", self.index._meta.name, self.field_name
                ),
                "typed_by": self._typed_by(variants_context),
                "value_match": self._value_match(declared),
                "matches_typed": isinstance(inner, KeywordField)
                and added is None
                and any(r.name == WHOLE for r in variants_context.get("recipes", ())),
                "variant_of_label": self._label_of(
                    added.variant_of if added is not None else ""
                ),
                "variant_of_url": self.host.url(
                    "field", self.index._meta.name, added.variant_of
                )
                if added is not None and added.variant_of
                else "",
                **variants_context,
            }
        )
        return self.respond(request, data)

    def _typed_by(self, variants_context: dict[str, Any]) -> dict[str, Any] | None:
        """The variant text searches find a keyword field through, as typed."""
        return next(
            (
                variant
                for variant in variants_context.get("variants") or ()
                if variant["keyword"] and variant["searchable"]
            ),
            None,
        )

    def _value_match(self, declared: Field[Any]) -> dict[str, Any] | None:
        """For a searched keyword field matched by value: its weight and way
        of matching in the main search."""
        if (
            not isinstance(declared.element, KeywordField)
            or not self.capabilities().keyword_values
        ):
            return None
        main = self.index.get_profiles().get(MAIN)
        entries = [
            entry
            for entry in (main.entries if main is not None else ())
            if entry.name == self.field_name
        ]
        if not entries:
            return {"weight": 0.0, "match": ""}
        choices = dict(KEYWORD_MATCH_CHOICES)
        best = max(entries, key=lambda entry: entry.boost)
        return {
            "weight": best.boost,
            "match": str(choices.get(best.match.value, choices["words"])).lower(),
        }

    def _label_of(self, name: str) -> str:
        """Another field's label, for naming it on this one's page."""
        return _display_label(self.index, name)

    def _main_weight(self) -> float | None:
        """The field's weight in the main search where that search lists
        its fields itself (the code's or the admin's), so its own weight
        doesn't count there: ``None`` where the field's weight is the one."""
        if profiles.declared(self.index, MAIN) is None:
            return None
        main = self.index.get_profiles().get(MAIN)
        weights = [
            entry.boost
            for entry in (main.entries if main is not None else ())
            if entry.name == self.field_name
        ]
        return max(weights) if weights else 0.0

    def _siblings(self, declared: Field[Any]) -> dict[str, Any] | None:
        """For a field stored once per language or key: what it's one of,
        and the others, to move between them."""
        origin = declared.translated_from or declared.varies_from
        if not origin:
            return None
        name = self.index._meta.name
        return {
            "base": origin[0],
            "part": origin[-1],
            "language": bool(declared.translated_from),
            "dimension": origin[1] if declared.varies_from else "",
            "members": [
                {
                    "label": (other.translated_from or other.varies_from or ("", ""))[
                        -1
                    ],
                    "url": self.host.url("field", name, other_name),
                    "current": other_name == self.field_name,
                }
                for other_name, other in self.index.get_fields().items()
                if (other.translated_from or other.varies_from or ("",))[0] == origin[0]
            ],
        }

    def _variants(
        self,
        declared: Field[Any],
        forms: tuple[Any, Any] = (None, None),
        request: HttpRequest | None = None,
    ) -> dict[str, Any]:
        """This field's variants, and the recipes for a new one; none for a
        field that's itself a variant."""
        if declared.variant_of or declared.grouped_from:
            return {"variants": None}
        cleans, searching = forms
        index_name = self.index._meta.name
        added = set(
            FieldConfig.objects.filter(
                index_name=index_name, origin=FieldConfig.Origin.VARIANT
            ).values_list("name", flat=True)
        )
        presets = {key: preset.label for key, preset in PRESETS.items()}
        typing_profile = self.index.get_profiles().get(AUTOCOMPLETE)
        typing = (
            {entry.name for entry in typing_profile.entries}
            if typing_profile is not None
            else set()
        )
        main_profile = self.index.get_profiles().get(MAIN)
        in_main = (
            {entry.name for entry in main_profile.entries}
            if main_profile is not None
            else set()
        )
        found = []
        for name, other in self.index.get_fields().items():
            if other.variant_of != self.field_name or other.grouping is not None:
                continue
            inner = other.element
            analyzer = getattr(inner, "analyzer", None)
            used = [flag for flag in FLAGS if getattr(other, flag)]
            found.append(
                {
                    "name": name,
                    "label": other.display_label,
                    "url": self.host.url("field", index_name, name),
                    "added": name in added,
                    "searchable": other.searchable,
                    "in_typing": name in typing,
                    "keyword": isinstance(other.element, KeywordField),
                    "in_main": name in in_main,
                    "description": ", ".join(
                        [
                            type_label(other),
                            *(
                                [str(presets.get(analyzer.name, analyzer.name))]
                                if analyzer is not None
                                else []
                            ),
                            *(str(glossary.FIELD_USE_CHIPS[flag]) for flag in used),
                        ]
                    ),
                }
            )
        recipes = offered_recipes(declared, self.capabilities())
        chosen = (request.GET.get("variant", "") if request is not None else "") or (
            request.POST.get("recipe", "") if request is not None else ""
        )
        if chosen not in {recipe.name for recipe in recipes}:
            chosen = recipes[0].name if recipes else ""
        keyword_recipes = any(recipe.type == "keyword" for recipe in recipes)
        variant_cleaning = (
            cleans
            if cleans is not None
            else CleaningForm(
                prefix="variant-clean",
                # Set up to match codes however they're typed: their
                # separators left out too.
                initial={
                    **CleaningForm.initial_of(INSENSITIVE),
                    "remove": chosen == WHOLE,
                },
            )
            if keyword_recipes
            else None
        )
        return {
            "variants": found,
            "recipes": recipes,
            "chosen_recipe": chosen,
            "chosen_suffix": next(
                (
                    f"{self.field_name}{recipe.suffix}"
                    for recipe in recipes
                    if recipe.name == chosen
                ),
                "",
            ),
            "variant_cleaning": variant_cleaning,
            "variant_cleaning_preview": cleaning.preview(
                variant_cleaning.shown(),
                variant_previews.samples(
                    self.index, self.field_name, self.request, limit=CLEANING_PREVIEWED
                ),
            )
            if variant_cleaning is not None
            else None,
            "variant_search": searching
            if searching is not None
            else VariantSearchForm()
            if any(recipe.name == WHOLE for recipe in recipes)
            else None,
            "recipe_previews": variant_previews.preview(
                self.index,
                recipes,
                variant_previews.samples(self.index, self.field_name, self.request),
            ),
            "variants_preview_url": self.host.url(
                "field_variants", index_name, self.field_name
            ),
            "picks_language": any(recipe.language for recipe in recipes),
            "languages": sorted(
                ((code, language.name) for code, language in LANGUAGES.items()),
                key=lambda item: item[1],
            ),
        }


class VariantSearchForm(forms.Form):
    """For a variant text searches read by its value: whether the main
    search reads it, how, and at which weight."""

    search = SwitchField(
        label=_("In the search box"),
        initial=True,
        help_text=_("What visitors type in the search box is looked for here too."),
    )
    match = forms.ChoiceField(
        label=_("Matches when visitors type"),
        choices=KEYWORD_MATCH_CHOICES,
        initial="prefix",
        widget=forms.RadioSelect,
    )
    boost = WeightField(
        label=_("Importance"),
        min_value=0.01,
        initial=10.0,
        widget=WeightInput(attrs={"data-min": "0.5"}),
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("prefix", "variant-search")
        super().__init__(*args, **kwargs)


class NewFieldForm(forms.Form):
    add = forms.BooleanField(required=False)
    name = forms.CharField(max_length=63)
    label = forms.CharField(required=False, max_length=100)
    type = forms.ChoiceField(
        choices=[
            (value, label.split(":")[0]) for value, label in FieldConfig.Type.choices
        ]
    )
    many = forms.BooleanField(required=False)


class AddFieldPage(IndexPage):
    """Fields from what the documents hold: each attribute the index's
    sources find, with how many documents have it and example values."""

    tab = "fields"
    template_name = "sift/console/fields/add.html"
    permissions = (access.VIEW, *access.EDIT_FIELDS)

    def _candidates(self, data: Any = None) -> tuple[list[dict[str, Any]], list[str]]:
        used = {
            (row.source, row.key)
            for row in FieldConfig.objects.filter(
                index_name=self.index._meta.name
            ).exclude(origin=FieldConfig.Origin.CODE)
        }
        found, errors = [], []
        for source_name, source in self.index._attributes.items():
            try:
                documents = self.index.iterate_objects(
                    self.index.get_documents(), batch_size=100
                )
                entries = sample(source, documents, limit=100)
            except Exception as exc:  # noqa: BLE001 - shown on the page
                errors.append(f"{source_name}: {type(exc).__name__}: {exc}")
                continue
            for entry in entries:
                if (source_name, entry.key) in used:
                    continue
                form = NewFieldForm(
                    data,
                    prefix=f"n-{source_name}-{entry.key}",
                    initial={
                        "name": suggested_name(entry.key),
                        "label": key_label(entry.key),
                        "type": entry.type,
                        "many": entry.many,
                    },
                )
                for name, what in (
                    ("name", _("Field name for %(key)s")),
                    ("label", _("Label for %(key)s")),
                    ("type", _("Type of %(key)s")),
                    ("many", _("%(key)s has several values")),
                ):
                    form.fields[name].widget.attrs["aria-label"] = what % {
                        "key": entry.key
                    }
                found.append({"source": source_name, "entry": entry, "form": form})
        return found, errors

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        found, errors = self._candidates()
        return self._page(request, found, errors)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        found, errors = self._candidates(request.POST)
        chosen = [
            item
            for item in found
            if item["form"].is_valid() and item["form"].cleaned_data["add"]
        ]
        created = []
        for item in chosen:
            data = item["form"].cleaned_data
            try:
                changes.add_field(
                    self.index,
                    source=item["source"],
                    key=item["entry"].key,
                    name=data["name"],
                    type=data["type"],
                    many=data["many"],
                    label=data["label"],
                )
            except changes.ChangeError as exc:
                item["form"].add_error("name", str(exc))
            else:
                created.append(data["name"])
        if created and len(created) == len(chosen):
            messages.success(
                request,
                _("Added %(names)s. A rebuild fills them in.")
                % {"names": ", ".join(created)},
            )
            target = (
                self.host.url("field", name, created[0])
                if len(created) == 1
                else self.host.url("fields", name)
            )
            return HttpResponseRedirect(target)
        if not chosen:
            messages.info(request, _("Tick the fields to add."))
        return self._page(request, found, errors)

    def _page(
        self, request: HttpRequest, found: list[dict[str, Any]], errors: list[str]
    ) -> HttpResponse:
        context = self.context(request)
        context["crumbs"][-1]["url"] = self.host.url("fields", self.index._meta.name)
        context["crumbs"].append({"label": "Add a field", "url": ""})
        context.update(
            title=f"{_('Add a field')} · {index_title(self.index)}",
            candidates=found,
            sample_errors=errors,
            fields_url=self.host.url("fields", self.index._meta.name),
        )
        return self.respond(request, context)


class FieldLooksPreview(FieldPage):
    """The field's facet as visitors see it, with the looks on its page as
    they stand, saved or not: an HTML fragment."""

    template_name = "sift/console/fields/looks_preview.html"
    edit_permissions = ()

    def post(self, request: HttpRequest, name: str, field: str) -> HttpResponse:
        shown = self._display(request.POST)
        sources = self._sources(request.POST)
        if shown is None or sources is None:
            raise Http404(f"{field}'s values have no looks.")
        if not shown.is_valid() or not sources.is_valid():
            result = {"error": _("Fix the marked values to preview them.")}
        else:
            result = display.preview(
                self.index,
                request,
                self.field_name,
                shown,
                sources.cleaned_data["sources"],
            )
        return TemplateResponse(request, self.template_name, {"preview": result})


class FieldVariantsPreview(FieldPage):
    """Each recipe's tokens for the field's values, and whether a typed
    search finds them: an HTML fragment."""

    template_name = "sift/console/fields/variants_preview.html"
    edit_permissions = ()

    def post(self, request: HttpRequest, name: str, field: str) -> HttpResponse:
        declared, _code, _added = self.loaded
        recipes = offered_recipes(declared, self.capabilities())
        previews = variant_previews.preview(
            self.index,
            recipes,
            variant_previews.samples(self.index, self.field_name, request),
            request.POST.get("q", ""),
        )
        return TemplateResponse(
            request, self.template_name, {"recipe_previews": previews}
        )


class FieldCleaningPreview(FieldPage):
    """What the cleaning switches make of the field's values, and of what a
    visitor types: an HTML fragment."""

    template_name = "sift/console/fields/cleaning_preview.html"
    edit_permissions = ()

    def post(self, request: HttpRequest, name: str, field: str) -> HttpResponse:
        prefix = request.POST.get("prefix", "clean")
        if prefix not in ("clean", "variant-clean"):
            raise Http404("No such cleaning.")
        cleans = CleaningForm(request.POST, prefix=prefix)
        if not cleans.is_valid():
            return TemplateResponse(
                request,
                self.template_name,
                {"preview": None, "error": _("Type the characters to leave out.")},
            )
        values = (
            variant_previews.samples(
                self.index, self.field_name, request, limit=CLEANING_PREVIEWED
            )
            if prefix == "variant-clean"
            else self._cleaned_values()
        )
        return TemplateResponse(
            request,
            self.template_name,
            {
                "preview": cleaning.preview(
                    cleans.normalizer(), values, request.POST.get("try", "")
                )
            },
        )
