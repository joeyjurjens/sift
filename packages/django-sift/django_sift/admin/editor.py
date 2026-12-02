"""The index's Fields tab: every field on one page, edited and saved at once.

Code fields and added fields share one table, in form order; attributes
the documents have but no field uses yet can be ticked to add them. Saving
writes ``FieldSetting`` and ``AddedField`` rows in one transaction; a
setting left with nothing but defaults is removed, so the code applies.
"""

from dataclasses import dataclass
from typing import Any

from django import forms
from django.db import transaction
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift.admin.status import suggested_name
from django_sift.models import AddedField, Analyzer, FieldSetting
from sift.analysis import PRESETS
from sift.attributes import Sample, sample
from sift.fields import Field, ListField, TextField
from sift.index import Index
from sift.languages import LANGUAGES

FLAGS = ("searchable", "filterable", "facetable", "sortable")
DEFAULT, YES, NO = "", "yes", "no"
BUILT_IN = "preset:"
"""Marks a built-in analyzer in the choice; yours are slugs, so never clash."""


def _analyzer_choice(row: FieldSetting | AddedField | None) -> str:
    if row is None:
        return ""
    if row.analyzer is not None:
        return row.analyzer.name
    return BUILT_IN + row.analyzer_preset if row.analyzer_preset else ""


def _analyzer_values(choice: str, analyzers: dict[str, Analyzer]) -> dict[str, Any]:
    if choice.startswith(BUILT_IN):
        return {"analyzer": None, "analyzer_preset": choice.removeprefix(BUILT_IN)}
    return {"analyzer": analyzers.get(choice), "analyzer_preset": ""}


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
            if not configuration_name_ok(name):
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
        name = self.index._meta.name
        for row in self.rows:
            data = row.form.cleaned_data
            if row.added is not None:
                self._save_added(row.added, data, self.analyzers)
                continue
            values = {
                **{flag: _from_tri(data.get(flag) or "") for flag in FLAGS},
                "label": data["label"],
                "boost": data["boost"] if row.text else None,
                "language": (data["language"] or "") if row.text else "",
                **_analyzer_values(
                    (data.get("analyzer") or "") if row.text else "", self.analyzers
                ),
                "facet_size": data["facet_size"],
                "in_form": data["in_form"],
                "position": data["position"],
            }
            declared = self.index._fields[row.name]
            options = row.setting.options if row.setting else {}
            if not options and self._all_defaults(
                values, self.default_positions[row.name]
            ):
                FieldSetting.objects.filter(
                    index_name=name, field_name=row.name
                ).delete()
                continue
            FieldSetting.objects.update_or_create(
                index_name=name,
                field_name=row.name,
                defaults={
                    **values,
                    "code_defaults": configuration.code_defaults(declared),
                },
            )
        created = []
        for new in self.new_rows:
            data = new.form.cleaned_data
            if not data.get("add"):
                continue
            AddedField.objects.create(
                index_name=name,
                name=data["name"],
                label=data["label"],
                source=new.source,
                key=new.found.key,
                type=data["type"],
                many=data["many"],
                facetable=data["type"] not in ("text",),
                filterable=data["type"] not in ("text",),
                searchable=data["type"] == "text",
                position=10_000 + len(created),
            )
            created.append(data["name"])
        return created

    @staticmethod
    def _save_added(
        row: AddedField, data: dict[str, Any], analyzers: dict[str, Analyzer]
    ) -> None:
        if data["remove"]:
            row.delete()
            return
        for flag in FLAGS:
            setattr(row, flag, data.get(flag) == YES)
        if row.many:
            row.sortable = False
        row.label = data["label"]
        if data["boost"] is not None:
            row.boost = data["boost"]
        row.language = data["language"] or ""
        for key, value in _analyzer_values(
            data.get("analyzer") or "", analyzers
        ).items():
            setattr(row, key, value)
        row.in_form = data["in_form"]
        row.position = data["position"]
        row.facet_size = data["facet_size"]
        row.save()

    @staticmethod
    def _all_defaults(values: dict[str, Any], default_position: int) -> bool:
        return (
            all(values[flag] is None for flag in FLAGS)
            and not values["label"]
            and values["boost"] is None
            and not values["language"]
            and values["analyzer"] is None
            and not values["analyzer_preset"]
            and values["facet_size"] is None
            and values["in_form"]
            and values["position"] == default_position
        )


def configuration_name_ok(name: str) -> bool:
    import re

    return bool(re.match(r"^[a-z][a-z0-9_]{0,62}$", name))
