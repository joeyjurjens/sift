"""A search page's entries, adjusted on one page: the search pages builder.

Each entry of the form's code is a row, followed by the facets the admin
added. Settings left empty keep what the code says; saving writes
``FormSetting`` rows, removing those left with nothing but defaults.
``tried()`` gives the rows as they stand, saved or not, for the builder's
preview (``django_sift.forms.managed.trying``).
"""

import json
from dataclasses import dataclass, field
from typing import Any

from django import forms
from django.db import transaction
from django.utils.translation import gettext_lazy as _

from django_sift import configuration
from django_sift import widgets as sift_widgets
from django_sift.configuration import changes
from django_sift.forms import FacetField, QueryField, RangeField, SearchInput, SortField
from django_sift.forms.managed import ManagedForm, index_field_of
from django_sift.models import FormSetting
from python_sift import params
from python_sift.configuration import grouped_name
from python_sift.schema.fields import Field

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
    shown = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"role": "switch", "class": "sift-switch"}),
    )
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
    profile = forms.ChoiceField(required=False, label=_("Searches with"))
    """For the search box: a search profile of the index, or empty for the form's."""
    last_word = forms.ChoiceField(
        required=False,
        label=_("Last word"),
        choices=[("", _("Form's choice")), *FormSetting.LastWord.choices],
    )
    """For the search box: how the last word typed matches, or empty for the form's."""
    widget = forms.CharField(required=False, max_length=40)
    """A widget's name, or empty for the form's; the page offers those that fit."""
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
    widgets: list[type[Any]] = field(default_factory=list)
    """The widgets that can show it, for facets."""
    default_widget: str = ""
    """The widget it gets when the admin picks none."""
    option_forms: dict[str, forms.Form] = field(default_factory=dict)
    """Each fitting widget's options, by widget name."""
    setting: FormSetting | None = None

    @property
    def chosen_widget(self) -> str:
        """The widget the page shows it with, as the form stands."""
        value = self.form["widget"].value() or ""
        return (
            value if any(w.name == value for w in self.widgets) else self.default_widget
        )

    @property
    def widget_cards(self) -> list[dict[str, Any]]:
        """The fitting widgets with what they look like, for picking one."""
        chosen = self.form["widget"].value() or ""
        return [
            {
                "name": w.name,
                "title": w.title,
                "description": w.description,
                "chosen": w.name == chosen,
                "default": w.name == self.default_widget,
                "options": self.option_forms.get(w.name),
            }
            for w in self.widgets
        ]

    def widget_options(self) -> dict[str, Any]:
        """The chosen widget's options that differ from its defaults, once
        the row's forms are valid."""
        sub = self.option_forms.get(self.chosen_widget)
        if sub is None or not sub.is_valid():
            return {}
        return {
            name: value
            for name, value in sub.cleaned_data.items()
            if value not in (None, "") and value != sub.fields[name].initial
        }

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


def _show_code_options(sub: forms.Form, widget: Any) -> None:
    """Empty option inputs show what the code sets, as placeholders."""
    for name, option in sub.fields.items():
        value = getattr(widget, name, None)
        if value is not None and isinstance(option, forms.IntegerField):
            option.widget.attrs["placeholder"] = str(value)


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
        for order, (name, form_field) in enumerate(self.form_class.base_fields.items()):
            source = index_field_of(form_field)
            effective = fields.get(source.name, source) if source is not None else None
            row = settings.get(name)
            default_position = (order + 1) * 10
            self.rows.append(
                self._row(
                    name,
                    data,
                    row,
                    default_position,
                    kind=kind_of(form_field),
                    origin="code",
                    source=effective,
                    code_label=str(
                        form_field.label or name.replace("_", " ").capitalize()
                    ),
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
                    code_label=source.display_label if source is not None else name,
                )
            )
        self.rows.sort(key=lambda entry: int(entry.form["position"].value() or 0))
        used = {row.source.name for row in self.rows if row.source is not None}
        eligible = [
            (name, f"{declared.display_label} ({name})")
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
        initial["widget"] = row.widget if row else ""
        initial["profile"] = row.profile if row else ""
        initial["last_word"] = row.last_word if row else ""
        form = EntryRowForm(data, prefix=f"e-{name}", initial=initial)
        profile = form.fields["profile"]
        assert isinstance(profile, forms.ChoiceField)
        profile.choices = [
            ("", _("The form's (usually text search)")),
            *(
                (key, f"{found.label or key} ({key})" if found.label else key)
                for key, found in self.index.get_profiles().items()
            ),
        ]
        form.fields["label"].widget.attrs["placeholder"] = details["code_label"]
        entry = EntryRow(
            name,
            form,
            default_position=default_position,
            has_groups=has_groups,
            setting=row,
            **details,
        )
        if entry.facet and source is not None:
            bucketed = entry.kind == "buckets"
            entry.widgets = sift_widgets.choices_for(source, bucketed=bucketed)
            entry.default_widget = self._default_widget(name, source, bucketed)
            stored = row.widget_options if row else {}
            stored_for = (row.widget if row else "") or entry.default_widget
            base = self.form_class.base_fields.get(name)
            for widget in entry.widgets:
                options_form = getattr(widget, "options_form", None)
                if options_form is None:
                    continue
                sub = options_form(
                    data,
                    prefix=f"e-{name}-{widget.name}",
                    initial=stored if widget.name == stored_for else {},
                )
                if isinstance(base, FacetField) and type(base.widget) is widget:
                    _show_code_options(sub, base.widget)
                entry.option_forms[widget.name] = sub
        return entry

    def _default_widget(self, name: str, source: Field[Any], bucketed: bool) -> str:
        base = self.form_class.base_fields.get(name)
        if isinstance(base, FacetField) and not bucketed:
            return getattr(base.widget, "name", "")
        return sift_widgets.default_for(source, bucketed=bucketed)

    def is_valid(self) -> bool:
        valid = all(row.form.is_valid() for row in self.rows)
        for row in self.rows:
            sub = row.option_forms.get(row.chosen_widget)
            if not row.locked and sub is not None and not sub.is_valid():
                valid = False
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
                    widget=data["widget"] if row.facet else "",
                    widget_options=row.widget_options() if row.facet else {},
                    profile=data["profile"] if row.kind == "search" else "",
                    last_word=data["last_word"] if row.kind == "search" else "",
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

    def tried(self) -> dict[str, configuration.FormEntry]:
        """The entries as the page stands, saved or not, once valid: what
        ``django_sift.forms.managed.trying`` previews."""
        entries: dict[str, configuration.FormEntry] = {}
        for row in self.rows:
            if row.locked:
                continue
            data = row.form.cleaned_data
            if row.origin == "added" and data.get("remove"):
                continue
            setting = row.setting
            entries[row.name] = configuration.FormEntry(
                name=row.name,
                field=setting.field if setting is not None else "",
                kind=setting.kind if setting is not None else "",
                label=data["label"],
                position=data["position"],
                hidden=not data["shown"],
                facet_size=data["facet_size"] if row.facet else None,
                buckets=configuration.stored_buckets(data.get("buckets") or []),
                values=data["values"] if row.groupable else "",
                widget=data["widget"] if row.facet else "",
                widget_options=row.widget_options() if row.facet else {},
                profile=data["profile"] if row.kind == "search" else "",
                last_word=data["last_word"] if row.kind == "search" else "",
            )
        added = (
            self.add_form.cleaned_data.get("field") if self.add_form.is_valid() else ""
        )
        if added and added not in entries and added not in self.form_class.base_fields:
            entries[added] = configuration.FormEntry(
                name=added,
                field=added,
                kind=self.add_form.cleaned_data["kind"],
                label=self.add_form.cleaned_data["label"],
            )
        return entries
