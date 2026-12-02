"""The Search forms tab: a managed form's entries, adjusted on one page.

Each entry of the form's code is a row, followed by the facets the admin
added. Settings left empty keep what the code says; saving writes
``FormSetting`` rows, removing those left with nothing but defaults.
"""

import json
from dataclasses import dataclass
from typing import Any

from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from django_sift import changes, configuration
from django_sift.forms import FacetField, QueryField, RangeField, SearchInput, SortField
from django_sift.managed_forms import ManagedForm, index_field_of
from django_sift.models import FormSetting
from sift import params
from sift.configuration import grouped_name
from sift.fields import Field

ADDED_POSITION = 10_000


KINDS = {
    "search": _("Search box"),
    "facet": _("Facet"),
    "buckets": _("Buckets"),
    "range": _("Range"),
    "sort": _("Sort"),
    "custom": _("Custom"),
    "other": _("Other"),
}


def kind_of(field: Any) -> str:
    if isinstance(field, QueryField):
        return "search"
    if isinstance(field, FacetField):
        return "buckets" if isinstance(field.param, params.Buckets) else "facet"
    if isinstance(field, RangeField):
        return "range"
    if isinstance(field, SortField):
        return "sort"
    if isinstance(field, SearchInput):
        return "custom"
    return "other"


class EntryRowForm(forms.Form):
    label = forms.CharField(required=False, max_length=100)
    shown = forms.BooleanField(required=False)
    position = forms.IntegerField(widget=forms.HiddenInput)
    facet_size = forms.IntegerField(required=False, min_value=1, max_value=1000)
    buckets = forms.CharField(required=False, widget=forms.HiddenInput)
    """JSON, kept in step by the bucket editor's script."""
    values = forms.ChoiceField(
        required=False,
        choices=[
            ("", _("Form's choice")),
            ("grouped", _("Value groups")),
            ("raw", _("Each value")),
        ],
    )
    remove = forms.BooleanField(required=False)

    def clean_buckets(self) -> list[dict[str, Any]]:
        try:
            value = json.loads(self.cleaned_data.get("buckets") or "[]")
        except ValueError:
            raise forms.ValidationError(_("The buckets aren't valid JSON.")) from None
        if not isinstance(value, list):
            raise forms.ValidationError(_("Buckets are a list."))
        return value


class AddEntryForm(forms.Form):
    field = forms.ChoiceField(required=False, label=_("Index field"))
    kind = forms.ChoiceField(
        choices=FormSetting.Kind.choices, initial=FormSetting.Kind.FACET, label=_("As")
    )
    label = forms.CharField(required=False, max_length=100, label=_("Label"))


@dataclass
class EntryRow:
    name: str
    form: EntryRowForm
    kind: str
    origin: str
    """``code`` (the form's own) or ``added`` (by the admin)."""
    source: Field[Any] | None
    code_label: str
    default_position: int
    locked: bool = False
    has_groups: bool = False
    """Whether its index field has value groups to offer."""

    @property
    def kind_label(self) -> str:
        return str(KINDS[self.kind])

    @property
    def bucketable(self) -> bool:
        return (
            self.kind in ("facet", "buckets", "range")
            and self.source is not None
            and configuration.can_have_buckets(self.source)
        )

    @property
    def groupable(self) -> bool:
        return (
            self.kind == "facet"
            and self.source is not None
            and (bool(self.source.grouped_from) or self.has_groups)
        )

    @property
    def facet(self) -> bool:
        return self.kind in ("facet", "buckets")


class FormEditor:
    def __init__(self, managed: ManagedForm, data: Any = None) -> None:
        self.managed = managed
        self.form_class = managed.form_class
        meta = managed.meta
        self.index = meta.index
        self.locked = set(getattr(meta, "locked", ()))
        fields = self.index.get_fields()
        settings = {
            row.name: row for row in FormSetting.objects.filter(form=managed.key)
        }
        self.rows: list[EntryRow] = []
        for order, (name, field) in enumerate(self.form_class.base_fields.items()):
            source = index_field_of(field)
            effective = fields.get(source.name, source) if source is not None else None
            row = settings.get(name)
            default_position = (order + 1) * 10
            self.rows.append(
                self._row(
                    name,
                    data,
                    row,
                    default_position,
                    kind=kind_of(field),
                    origin="code",
                    source=effective,
                    code_label=str(field.label or name.replace("_", " ").capitalize()),
                    locked=name in self.locked,
                )
            )
        for name, row in settings.items():
            if name in self.form_class.base_fields or not row.field:
                continue
            source = fields.get(row.field)
            kind = "range" if row.kind == FormSetting.Kind.RANGE else "facet"
            self.rows.append(
                self._row(
                    name,
                    data,
                    row,
                    ADDED_POSITION,
                    kind="buckets" if row.buckets else kind,
                    origin="added",
                    source=source,
                    code_label=params.label_of(source) if source is not None else name,
                )
            )
        self.rows.sort(key=lambda entry: int(entry.form["position"].value() or 0))
        used = {row.source.name for row in self.rows if row.source is not None}
        eligible = [
            (name, f"{params.label_of(declared)} ({name})")
            for name, declared in fields.items()
            if not declared.grouped_from
            and name not in used
            and (declared.facetable or configuration.can_have_buckets(declared))
        ]
        self.add_form = AddEntryForm(data, prefix="add")
        choice = self.add_form.fields["field"]
        assert isinstance(choice, forms.ChoiceField)
        choice.choices = [("", "—"), *eligible]

    def _row(
        self,
        name: str,
        data: Any,
        row: FormSetting | None,
        default_position: int,
        **details: Any,
    ) -> EntryRow:
        initial = {
            "shown": not row.hidden if row else True,
            "position": row.position
            if row and row.position is not None
            else default_position,
            "label": row.label if row else "",
            "facet_size": row.facet_size if row else None,
            "buckets": json.dumps(row.buckets if row else []),
            "values": row.values if row else "",
        }
        source = details.get("source")
        has_groups = (
            source is not None
            and grouped_name(source.grouped_from or source.name)
            in self.index.get_fields()
        )
        form = EntryRowForm(data, prefix=f"e-{name}", initial=initial)
        form.fields["label"].widget.attrs["placeholder"] = details["code_label"]
        return EntryRow(
            name,
            form,
            default_position=default_position,
            has_groups=has_groups,
            **details,
        )

    def is_valid(self) -> bool:
        valid = all(row.form.is_valid() for row in self.rows)
        for row in self.rows:
            if (
                not row.form.is_valid()
                or not row.form.cleaned_data.get("buckets")
                or row.locked
            ):
                continue
            try:
                if row.source is None:
                    raise changes.ChangeError(
                        _("Only entries on an index field can have buckets.")
                    )
                row.form.cleaned_data["buckets"] = changes.checked_buckets(
                    row.source, row.form.cleaned_data["buckets"]
                )
            except changes.ChangeError as exc:
                row.form.add_error(None, str(exc))
                valid = False
        if not self.add_form.is_valid():
            valid = False
        return valid

    @transaction.atomic
    def save(self) -> list[str]:
        """Write the rows; the names of entries added, for the message."""
        for row in self.rows:
            if row.locked:
                continue
            data = row.form.cleaned_data
            if row.origin == "added" and data["remove"]:
                changes.remove_entry(self.managed, row.name)
                continue
            position = data["position"]
            changes.save_entry(
                self.managed,
                row.name,
                changes.EntryValues(
                    label=data["label"],
                    position=None if position == row.default_position else position,
                    hidden=not data["shown"],
                    facet_size=data["facet_size"] if row.facet else None,
                    buckets=data.get("buckets") or [],
                    values=data["values"] if row.groupable else "",
                ),
            )
        added = []
        if self.add_form.cleaned_data.get("field"):
            entry = changes.add_entry(
                self.managed,
                field=self.add_form.cleaned_data["field"],
                kind=self.add_form.cleaned_data["kind"],
                label=self.add_form.cleaned_data["label"],
            )
            added.append(entry.name)
        return added
