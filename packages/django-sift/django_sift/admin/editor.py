"""The index's Fields tab: every field on one page, edited and saved at once.

Code fields and added fields share one table, in form order; attributes
the documents have but no field uses yet can be ticked to add them. Saving
writes ``FieldSetting`` and ``AddedField`` rows in one transaction; a
setting left with nothing but defaults is removed, so the code applies.
"""

import json
from dataclasses import dataclass
from typing import Any

from django import forms
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from django_sift import changes, configuration
from django_sift.admin.status import suggested_name
from django_sift.models import AddedField, Analyzer, FieldSetting
from sift.analysis import PRESETS
from sift.attributes import Sample, sample
from sift.fields import Field, ListField, TextField
from sift.index import Index
from sift.languages import LANGUAGES
from sift.params import RANGED_TYPES

FLAGS = changes.FLAGS
DEFAULT, YES, NO = "", "yes", "no"
BUILT_IN = "preset:"
"""Marks a built-in analyzer in the choice; yours are slugs, so never clash."""


def _analyzer_choice(row: FieldSetting | AddedField | None) -> str:
    if row is None:
        return ""
    if row.analyzer is not None:
        return row.analyzer.name
    return BUILT_IN + row.analyzer_preset if row.analyzer_preset else ""


def _analyzer_values(
    choice: str, analyzers: dict[str, Analyzer]
) -> tuple[Analyzer | None, str]:
    if choice.startswith(BUILT_IN):
        return None, choice.removeprefix(BUILT_IN)
    return analyzers.get(choice), ""


def _tri(value: bool | None) -> str:
    return DEFAULT if value is None else YES if value else NO


def _from_tri(value: str) -> bool | None:
    return None if value == DEFAULT else value == YES


def _languages(default: str) -> list[tuple[str, str]]:
    return [
        ("", default),
        *((code, language.name) for code, language in LANGUAGES.items()),
    ]


class FieldRowForm(forms.Form):
    """One field's settings. For code fields, empty choices keep the code's."""

    label = forms.CharField(required=False, max_length=100)
    boost = forms.FloatField(required=False, min_value=0)
    language = forms.ChoiceField(required=False, choices=_languages("—"))
    in_form = forms.BooleanField(required=False)
    position = forms.IntegerField(widget=forms.HiddenInput)
    facet_size = forms.IntegerField(required=False, min_value=1, max_value=1000)
    remove = forms.BooleanField(required=False)
    buckets = forms.CharField(required=False, widget=forms.HiddenInput)
    """JSON, kept in step by the bucket editor's script."""
    groups = forms.CharField(required=False, widget=forms.HiddenInput)
    """JSON, kept in step by the value-group editor's script."""

    def clean_groups(self) -> list[dict[str, Any]]:
        raw = self.cleaned_data.get("groups") or "[]"
        try:
            value = json.loads(raw)
        except ValueError:
            raise forms.ValidationError(
                _("The value groups aren't valid JSON.")
            ) from None
        if not isinstance(value, list):
            raise forms.ValidationError(_("Value groups are a list."))
        return value

    def clean_buckets(self) -> list[dict[str, Any]]:
        raw = self.cleaned_data.get("buckets") or "[]"
        try:
            value = json.loads(raw)
        except ValueError:
            raise forms.ValidationError(_("The buckets aren't valid JSON.")) from None
        if not isinstance(value, list):
            raise forms.ValidationError(_("Buckets are a list."))
        return value

    def __init__(
        self,
        *args: Any,
        code: dict[str, Any] | None,
        analyzers: list[tuple[str, str]] = (),  # ty: ignore[invalid-parameter-default]
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        default = _("Default") if code is not None else _("None")
        self.fields["analyzer"] = forms.ChoiceField(
            required=False, choices=[("", default), *analyzers]
        )
        for flag in FLAGS:
            if code is None:  # an added field: its own value, no code default
                choices = [(YES, _("Yes")), (NO, _("No"))]
            else:
                shown = _("yes") if code[flag] else _("no")
                choices = [
                    (DEFAULT, _("Default (%(value)s)") % {"value": shown}),
                    (YES, _("Yes")),
                    (NO, _("No")),
                ]
            self.fields[flag] = forms.ChoiceField(required=False, choices=choices)
        if code is not None:
            if code["boost"] is not None:
                self.fields["boost"].widget.attrs["placeholder"] = f"{code['boost']:g}"
            if code["label"]:
                self.fields["label"].widget.attrs["placeholder"] = code["label"]
            name = (
                LANGUAGES[code["language"]].name
                if code["language"] in LANGUAGES
                else _("backend")
            )
            self.fields["language"] = forms.ChoiceField(
                required=False,
                choices=_languages(_("Default (%(value)s)") % {"value": name}),
            )


class NewFieldForm(forms.Form):
    """An attribute the documents have, to add as a field."""

    add = forms.BooleanField(required=False)
    name = forms.CharField(max_length=63)
    label = forms.CharField(required=False, max_length=100)
    type = forms.ChoiceField(
        choices=[
            (value, label.split(":")[0]) for value, label in AddedField.Type.choices
        ]
    )
    many = forms.BooleanField(required=False)


@dataclass
class Row:
    name: str
    form: FieldRowForm
    type: str
    origin: str
    """``code`` or ``added``."""
    text: bool
    """Whether boost and language apply."""
    ranged: bool = False
    """Whether it can have buckets: one number or date value."""
    groupable: bool = False
    """Whether its values can be grouped: keywords."""
    setting: FieldSetting | None = None
    added: AddedField | None = None
    source: str = ""

    @property
    def advanced_url(self) -> str:
        if self.added is not None:
            return reverse("admin:django_sift_addedfield_change", args=[self.added.pk])
        if self.setting is not None:
            return reverse(
                "admin:django_sift_fieldsetting_change", args=[self.setting.pk]
            )
        return ""


@dataclass
class NewRow:
    source: str
    found: Sample
    form: NewFieldForm


def _type_of(declared: Field[Any]) -> str:
    inner = declared.inner if isinstance(declared, ListField) else declared
    return inner.type_name + ("[]" if isinstance(declared, ListField) else "")


class FieldsEditor:
    def __init__(
        self, index: type[Index], data: Any = None, *, samples: bool = True
    ) -> None:
        self.index = index
        name = index._meta.name
        settings = {
            row.field_name: row
            for row in FieldSetting.objects.filter(index_name=name).select_related(
                "analyzer"
            )
        }
        added = {
            row.name: row
            for row in AddedField.objects.filter(index_name=name).select_related(
                "analyzer"
            )
        }
        self.analyzers = {
            analyzer.name: analyzer for analyzer in Analyzer.objects.all()
        }
        choices: list[Any] = [
            (
                _("Built in"),
                [(BUILT_IN + name, preset.label) for name, preset in PRESETS.items()],
            )
        ]
        if self.analyzers:
            choices.append(
                (
                    _("Yours"),
                    [
                        (name, str(analyzer))
                        for name, analyzer in self.analyzers.items()
                    ],
                )
            )
        self.rows: list[Row] = []
        self.default_positions = configuration.default_positions(index)
        for field_name, declared in index._fields.items():
            if not configuration.editable(declared):
                continue
            setting = settings.get(field_name)
            code = configuration.code_defaults(declared)
            initial: dict[str, Any] = {
                "position": setting.position
                if setting
                else self.default_positions[field_name],
                "in_form": setting.in_form if setting else True,
            }
            if setting is not None:
                initial.update(
                    {flag: _tri(getattr(setting, flag)) for flag in FLAGS},
                    label=setting.label,
                    boost=setting.boost,
                    language=setting.language,
                    facet_size=setting.facet_size,
                    analyzer=_analyzer_choice(setting),
                    buckets=json.dumps(setting.buckets or []),
                    groups=json.dumps(setting.groups or []),
                )
            inner = declared.inner if isinstance(declared, ListField) else declared
            self.rows.append(
                Row(
                    field_name,
                    FieldRowForm(
                        data,
                        prefix=f"f-{field_name}",
                        initial=initial,
                        code=code,
                        analyzers=choices,
                    ),
                    _type_of(declared),
                    "code",
                    isinstance(inner, TextField),
                    ranged=configuration.can_have_buckets(declared),
                    groupable=changes.can_have_groups(declared),
                    setting=setting,
                )
            )
        for field_name, row in added.items():
            initial = {
                **{flag: YES if getattr(row, flag) else NO for flag in FLAGS},
                "label": row.label,
                "boost": row.boost,
                "language": row.language,
                "in_form": row.in_form,
                "position": row.position,
                "facet_size": row.facet_size,
                "analyzer": _analyzer_choice(row),
                "buckets": json.dumps(row.buckets or []),
                "groups": json.dumps(row.groups or []),
            }
            self.rows.append(
                Row(
                    field_name,
                    FieldRowForm(
                        data,
                        prefix=f"a-{field_name}",
                        initial=initial,
                        code=None,
                        analyzers=choices,
                    ),
                    row.type + ("[]" if row.many else ""),
                    "added",
                    row.type == AddedField.Type.TEXT,
                    ranged=not row.many and row.type in RANGED_TYPES,
                    groupable=row.type == AddedField.Type.KEYWORD,
                    added=row,
                    source=f"{row.source}.{row.key}",
                )
            )
        self.rows.sort(key=lambda row: int(row.form["position"].value() or 0))
        self.new_rows: list[NewRow] = []
        self.sample_errors: list[str] = []
        if samples:
            self._offer_attributes(data, added)

    def _offer_attributes(self, data: Any, added: dict[str, AddedField]) -> None:
        used = {(row.source, row.key) for row in added.values()}
        for source_name, source in self.index._attributes.items():
            try:
                found = sample(source, self.index.get_documents(), limit=100)
            except Exception as exc:  # noqa: BLE001 - shown in the admin
                self.sample_errors.append(f"{source_name}: {type(exc).__name__}: {exc}")
                continue
            for entry in found:
                if (source_name, entry.key) in used:
                    continue
                initial = {
                    "name": suggested_name(entry.key),
                    "label": entry.key.replace("_", " ").capitalize(),
                    "type": entry.type,
                    "many": entry.many,
                }
                prefix = f"n-{source_name}-{entry.key}"
                self.new_rows.append(
                    NewRow(
                        source_name,
                        entry,
                        NewFieldForm(data, prefix=prefix, initial=initial),
                    )
                )

    def is_valid(self) -> bool:
        valid = all(row.form.is_valid() for row in self.rows)
        effective = self.index.get_fields()
        for row in self.rows:
            if not row.form.is_valid() or not row.form.cleaned_data.get("groups"):
                continue
            declared = effective.get(row.name)
            try:
                if declared is None:
                    raise changes.ChangeError(_("Rebuild before grouping values."))
                row.form.cleaned_data["groups"] = changes.checked_groups(
                    self.index, declared, row.form.cleaned_data["groups"]
                )
            except changes.ChangeError as exc:
                row.form.add_error(None, str(exc))
                valid = False
        for row in self.rows:
            if not row.form.is_valid() or not row.form.cleaned_data.get("buckets"):
                continue
            declared = effective.get(row.name)
            try:
                if declared is None:
                    raise changes.ChangeError(_("Rebuild before adding buckets."))
                chosen = row.form.cleaned_data.get("facetable") or ""
                facetable = (
                    chosen == YES
                    if row.origin == "added" or chosen
                    else self.index._fields[row.name].facetable
                )
                row.form.cleaned_data["buckets"] = changes.checked_buckets(
                    declared, row.form.cleaned_data["buckets"], facetable=facetable
                )
            except changes.ChangeError as exc:
                row.form.add_error(None, str(exc))
                valid = False
        names = set(self.index._fields) | {
            row.name for row in self.rows if row.origin == "added"
        }
        for new in self.new_rows:
            if not new.form.is_valid():
                valid = False
                continue
            if not new.form.cleaned_data["add"]:
                continue
            name = new.form.cleaned_data["name"]
            if not changes.NAME.match(name):
                new.form.add_error(
                    "name",
                    _(
                        "Lowercase letters, digits and underscores, starting with a letter."
                    ),
                )
                valid = False
            elif name in names:
                new.form.add_error("name", _("A field with this name exists."))
                valid = False
            names.add(name)
        return valid

    @transaction.atomic
    def save(self) -> list[str]:
        """Write the rows; the names of fields added, for the message."""
        for row in self.rows:
            data = row.form.cleaned_data
            if row.added is not None and data["remove"]:
                changes.remove_added_field(self.index, row.name)
                continue
            analyzer, preset = _analyzer_values(
                data.get("analyzer") or "", self.analyzers
            )
            flags = {
                flag: _from_tri(data.get(flag) or "")
                if row.added is None
                else data.get(flag) == YES
                for flag in FLAGS
            }
            changes.save_field(
                self.index,
                row.name,
                changes.FieldValues(
                    **flags,
                    label=data["label"],
                    boost=data["boost"],
                    language=data["language"] or "",
                    analyzer=analyzer,
                    analyzer_preset=preset,
                    facet_size=data["facet_size"],
                    in_form=data["in_form"],
                    position=data["position"],
                    buckets=data.get("buckets") or [],
                    groups=data.get("groups") or [],
                ),
            )
        created = []
        for new in self.new_rows:
            data = new.form.cleaned_data
            if not data.get("add"):
                continue
            changes.add_field(
                self.index,
                source=new.source,
                key=new.found.key,
                name=data["name"],
                type=data["type"],
                many=data["many"],
                label=data["label"],
            )
            created.append(data["name"])
        return created
