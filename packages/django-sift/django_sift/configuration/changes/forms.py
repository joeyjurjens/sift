"""Changes to managed search forms: entries, rules and picking."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift import configuration, widgets
from django_sift.configuration.changes.base import ChangeError, check_name
from django_sift.configuration.changes.fields import can_have_groups, checked_buckets
from django_sift.forms import FacetField, QueryField
from django_sift.forms.managed import ManagedForm, index_field_of
from django_sift.models import FormPicking, FormRule, FormSetting
from python_sift.query.picking import facets_per_nested
from python_sift.schema.fields import Field


@dataclass
class EntryValues:
    """The admin's settings for one entry of a managed search form. Empty
    values keep what the form's code says."""

    label: str = ""
    position: int | None = None
    hidden: bool = False
    facet_size: int | None = None
    buckets: list[dict[str, Any]] = field(default_factory=list)
    values: str = ""
    """``raw`` or ``grouped``, for facets of fields with value groups."""
    widget: str = ""
    """How a facet shows its values, by name; see ``django_sift.widgets``."""
    widget_options: dict[str, Any] = field(default_factory=dict)
    """The widget's options, checked by its ``options_form``."""
    profile: str = ""
    """For the search box: the search profile its text is read with."""
    last_word: str = ""
    """For the search box: ``prefix`` or ``whole``, how its last word matches."""

    @classmethod
    def of(cls, row: FormSetting) -> "EntryValues":
        return cls(**{item.name: getattr(row, item.name) for item in fields(cls)})


def check_widget(
    name: str, source: Field[Any] | None, widget: str, *, bucketed: bool
) -> None:
    if widget not in widgets.WIDGETS:
        raise ChangeError(
            f"There's no widget {widget!r}; widgets: {', '.join(widgets.WIDGETS)}."
        )
    if source is None or not widgets.WIDGETS[widget].fits(source, bucketed=bucketed):
        fitting = (
            [w.name for w in widgets.choices_for(source, bucketed=bucketed)]
            if source
            else []
        )
        raise ChangeError(
            f"{name} can't show as {widget}"
            + (f"; it can as {', '.join(fitting)}." if fitting else ".")
        )


def checked_widget_options(
    form: ManagedForm, name: str, values: EntryValues
) -> dict[str, Any]:
    """``values.widget_options`` as the entry's widget takes them: the
    chosen widget's, else the one the form gives the entry."""
    chosen = widgets.WIDGETS.get(values.widget) if values.widget else None
    if chosen is None:
        base = form.form_class.base_fields.get(name)
        source = entry_source(form, name)
        if isinstance(base, FacetField) and not values.buckets:
            chosen = type(base.widget)
        elif source is not None:
            chosen = widgets.WIDGETS[
                widgets.default_for(source, bucketed=bool(values.buckets))
            ]
    if chosen is None or getattr(chosen, "options_form", None) is None:
        raise ChangeError(f"{name}'s widget has no options.")
    try:
        return widgets.clean_options(chosen, values.widget_options)
    except ValidationError as error:
        raise ChangeError(f"{name}: {' '.join(error.messages)}") from error


def entry_values(form: ManagedForm, name: str) -> EntryValues:
    row = FormSetting.objects.filter(form=form.key, name=name).first()
    return EntryValues.of(row) if row is not None else EntryValues()


def entry_source(form: ManagedForm, name: str) -> Field[Any] | None:
    """The index field an entry searches: its form field's, or for an
    entry the admin added, the one it names."""
    fields = form.index.get_fields()
    base = form.form_class.base_fields.get(name)
    if base is not None:
        source = index_field_of(base)
        return fields.get(source.name, source) if source is not None else None
    row = FormSetting.objects.filter(form=form.key, name=name).first()
    return fields.get(row.field) if row is not None and row.field else None


def save_entry(form: ManagedForm, name: str, values: EntryValues) -> None:
    """Store the admin's settings for an entry; an entry of the form's own
    left with nothing but defaults loses its row, so the code applies."""
    meta = form.meta
    own = name in form.form_class.base_fields
    row = FormSetting.objects.filter(form=form.key, name=name).first()
    if not own and (row is None or not row.field):
        raise ChangeError(f"The form {form.key!r} has no entry {name!r}.")
    if name in getattr(meta, "locked", ()):
        raise ChangeError(f"{name} is locked by the form's code.")
    source = entry_source(form, name)
    if values.buckets:
        if source is None:
            raise ChangeError(
                f"{name} doesn't search an index field, so it can't have buckets."
            )
        values.buckets = checked_buckets(source, values.buckets)
    if values.values and (source is None or not can_have_groups(source)):
        raise ChangeError(
            f"{name} isn't a keyword facet, so it has no value groups to show."
        )
    if values.values not in ("", "raw", "grouped"):
        raise ChangeError("values is “raw”, “grouped” or empty.")
    if values.widget:
        check_widget(name, source, values.widget, bucketed=bool(values.buckets))
    if values.widget_options:
        values.widget_options = checked_widget_options(form, name, values)
    if values.last_word:
        if not isinstance(form.form_class.base_fields.get(name), QueryField):
            raise ChangeError(f"{name} isn't a search box, so it has no last word.")
        if values.last_word not in FormSetting.LastWord.values:
            raise ChangeError("last_word is “prefix”, “whole” or empty.")
    if values.profile:
        base = form.form_class.base_fields.get(name)
        if not isinstance(base, QueryField):
            raise ChangeError(f"{name} isn't a search box, so it reads no profile.")
        known = form.index.get_profiles()
        if values.profile not in known:
            raise ChangeError(
                f"{form.index._meta.name} has no search profile {values.profile!r}; "
                f"profiles: {', '.join(known)}."
            )
    data = {item.name: getattr(values, item.name) for item in fields(EntryValues)}
    if own and values == EntryValues():
        FormSetting.objects.filter(form=form.key, name=name).delete()
        return
    FormSetting.objects.update_or_create(form=form.key, name=name, defaults=data)


def add_entry(
    form: ManagedForm,
    *,
    field: str,
    kind: str = "facet",
    name: str = "",
    label: str = "",
) -> FormSetting:
    """Add a facet or range on another index field to a managed form."""
    index = form.index
    source = index.get_fields().get(field)
    name = name or field
    if source is None or source.grouped_from:
        raise ChangeError(f"{index._meta.name} has no field {field!r}.")
    check_name(name)
    if (
        name in form.form_class.base_fields
        or FormSetting.objects.filter(form=form.key, name=name).exists()
    ):
        raise ChangeError(f"The form already has an entry {name!r}.")
    if kind == "range":
        if not (configuration.can_have_buckets(source) and source.filterable):
            raise ChangeError(
                f"{field} isn't a filterable number or date field, so it can't be a range."
            )
    elif kind == "facet":
        if not source.facetable:
            raise ChangeError(
                f"{field} isn't a facet: set Facet to Yes on the Fields tab first."
            )
    else:
        raise ChangeError("kind is “facet” or “range”.")
    return FormSetting.objects.create(
        form=form.key, name=name, field=field, kind=kind, label=label
    )


def remove_entry(form: ManagedForm, name: str) -> None:
    """Remove an entry the admin added, or reset one of the form's own."""
    deleted, _ = FormSetting.objects.filter(form=form.key, name=name).delete()
    if not deleted:
        raise ChangeError(f"The form {form.key!r} has no settings for {name!r}.")


def entry_names(form: ManagedForm) -> list[str]:
    """The form's entries: its code's, then those the admin added."""
    added = FormSetting.objects.filter(form=form.key).exclude(field="")
    return [
        *form.form_class.base_fields,
        *(
            name
            for name in added.values_list("name", flat=True)
            if name not in form.form_class.base_fields
        ),
    ]


def check_rule(
    form: ManagedForm, rule: configuration.FormRuleEntry, names: list[str]
) -> None:
    """Refuse a rule that can't apply: an unknown or locked entry, nothing
    to change, no condition."""
    if not rule.when or not rule.equals:
        raise ChangeError("A rule needs what it depends on and the value it's for.")
    if rule.name not in names:
        raise ChangeError(f"The form {form.key!r} has no entry {rule.name!r}.")
    if rule.name in getattr(form.meta, "locked", ()):
        raise ChangeError(f"{rule.name} is locked by the form's code.")
    if rule.show not in ("", "show", "hide"):
        raise ChangeError("show is “show”, “hide” or empty.")
    if (
        not rule.show
        and rule.position is None
        and not rule.label
        and rule.facet_size is None
    ):
        raise ChangeError(
            f"The rule for {rule.name} when {rule.when} is {rule.equals} changes "
            "nothing: show or hide it, or set a position, label or size."
        )


@dataclass(frozen=True)
class Picking:
    """A nested field with facets on two or more of its sub-fields in a
    form: where picking within one element is a choice."""

    field: str
    facets: int
    default: bool
    """What the form does when the admin leaves it: its code's
    ``Meta.pick_within`` when declared, else picking within one."""
    chosen: bool | None
    """The admin's say, or None to follow the default."""

    @property
    def together(self) -> bool:
        return self.default if self.chosen is None else self.chosen


def pickings(form: ManagedForm) -> list[Picking]:
    """The form's nested fields where picking within one element matters,
    with the code's default and the admin's say."""
    built = form.form_class()
    faceted = [
        field.param.field.name
        for field in built.fields.values()
        if isinstance(field, FacetField)
    ]
    declared = getattr(form.meta, "pick_within", None)
    chosen = configuration.form_picking(form.key)
    return [
        Picking(
            name,
            count,
            name in declared if declared is not None else True,
            chosen.get(name),
        )
        for name, count in facets_per_nested(form.index, faceted).items()
        if count >= 2
    ]


def save_picking(form: ManagedForm, chosen: Mapping[str, bool | None]) -> None:
    """Set the admin's say per nested field: True or False, or None to
    follow the form's default."""
    nested = {
        name for name, composite in form.index._objects.items() if composite.nested
    }
    unknown = [name for name in chosen if name not in nested]
    if unknown:
        raise ChangeError(
            f"{form.index._meta.name} has no nested field {unknown[0]!r}; its "
            f"nested fields: {', '.join(sorted(nested)) or 'none'}."
        )
    with transaction.atomic():
        for name, together in chosen.items():
            if together is None:
                FormPicking.objects.filter(form=form.key, field=name).delete()
            else:
                FormPicking.objects.update_or_create(
                    form=form.key, field=name, defaults={"together": together}
                )


def save_rules(form: ManagedForm, rules: list[configuration.FormRuleEntry]) -> None:
    """Replace the form's rules with ``rules``."""
    names = entry_names(form)
    seen: set[tuple[str, str, str]] = set()
    for rule in rules:
        check_rule(form, rule, names)
        key = (rule.when, rule.equals, rule.name)
        if key in seen:
            raise ChangeError(
                f"Two rules for {rule.name} when {rule.when} is {rule.equals}; "
                "keep one."
            )
        seen.add(key)
    with transaction.atomic():
        FormRule.objects.filter(form=form.key).delete()
        FormRule.objects.bulk_create(
            FormRule(
                form=form.key,
                when=rule.when,
                equals=rule.equals,
                name=rule.name,
                show=rule.show,
                position=rule.position,
                label=rule.label,
                facet_size=rule.facet_size,
            )
            for rule in rules
        )
        # bulk_create sends no signals: tell every process the rules changed.
        configuration.loader.changed()
