"""Changes to how indexes are configured: fields, added fields, analyzers.

The admin's pages write through these, so a
change looks the same wherever it was made, and the admin shows (and can
undo) whatever an assistant did. Saving never touches an engine: a change
that needs a rebuild shows up as pending until one runs.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift import configuration, managed_forms
from django_sift.managed_forms import ManagedForm
from django_sift.models import (
    Analyzer,
    AnalyzerStep,
    FieldConfig,
    FormPicking,
    FormRule,
    FormSetting,
    ProfileField,
    SearchProfile,
    ValueLook,
    ValueLookSource,
    validate_buckets,
    validate_groups,
)
from sift import configuration as sift_configuration
from sift.display.grouping import Grouping
from sift.params import Buckets
from sift.query.picking import facets_per_nested
from sift.schema.fields import Field, ListField, TextField
from sift.schema.index import Index
from sift.text.analysis import FILTERS, PRESETS, TOKENIZERS, Step
from sift.text.analysis import Analyzer as Spec

FLAGS = ("searchable", "filterable", "facetable", "sortable")
NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


class ChangeError(ValueError):
    """A change that can't be made, said so it can be fixed."""


@dataclass
class FieldValues:
    """Everything the admin sets on one field.

    For a code field, ``None`` flags and empty values keep the code's; for
    an added field, flags are its own (``None`` counts as off).
    """

    searchable: bool | None = None
    filterable: bool | None = None
    facetable: bool | None = None
    sortable: bool | None = None
    label: str = ""
    boost: float | None = None
    language: str = ""
    analyzer: Analyzer | None = None
    analyzer_preset: str = ""
    groups: list[dict[str, Any]] = field(default_factory=list)
    """Value groups, ``{"label", "values", "contains"}``, for keyword fields.
    A group may carry a ``colour`` (suggestions do); saving moves it into
    value display, where colours live."""
    options: dict[str, Any] = field(default_factory=dict)
    """Per-engine options, for experts: ``{"elasticsearch": {...}}``."""

    @classmethod
    def of(cls, row: FieldConfig) -> "FieldValues":
        return cls(**{item.name: getattr(row, item.name) for item in fields(cls)})


def can_have_groups(declared: Field[Any]) -> bool:
    """Keyword fields, one value or a list: groups are text values."""
    inner = declared.inner if isinstance(declared, ListField) else declared
    return inner.type_name == "keyword"


def checked_groups(
    index: type[Index], declared: Field[Any], groups: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Value groups that fit ``declared``, tidied (trimmed, empty rules
    dropped); raises ``ChangeError`` saying what's wrong."""
    if not groups:
        return []
    if not can_have_groups(declared):
        raise ChangeError(
            f"{declared.name} is a {declared.type_name} field; value groups need a "
            "keyword field."
        )
    taken = sift_configuration.grouped_name(declared.name)
    if taken in index._fields:
        raise ChangeError(
            f"Grouping {declared.name} needs the name {taken!r}, which a field has."
        )
    try:
        validate_groups(groups)
        return Grouping.from_json(groups).to_json()
    except ValidationError as exc:
        raise ChangeError("; ".join(exc.messages)) from exc


def save_looks(
    index: type[Index],
    name: str,
    kind: str,
    values: dict[str, str],
    *,
    only_new: bool = False,
) -> None:
    """One kind of look for a field's values (``value → data``: a raw
    value or a group's label each, see ``django_sift.configuration.looks``). Replaces
    that kind's settings; values with empty data are forgotten. Other kinds
    stay as they are. ``only_new`` only fills values that have none, for
    looks that come with suggestions and mustn't undo a choice made by hand."""
    from django_sift.configuration.looks import KINDS, can_have_looks

    declared = index.get_fields().get(name)
    if declared is None or not can_have_looks(declared):
        raise ChangeError(
            f"{name} isn't a field of {index._meta.name} whose values can have "
            "looks (words, yes/no or whole numbers)."
        )
    look = KINDS.get(kind)
    if look is None:
        raise ChangeError(f"There's no look {kind!r}; looks: {', '.join(KINDS)}.")
    tidy: dict[str, str] = {}
    for value, data in values.items():
        value = str(value).strip()
        if not value:
            continue
        if len(value) > 200:
            raise ChangeError(f"{value[:40]}…: a value takes 200 characters at most.")
        try:
            tidy[value] = look.clean(str(data))
        except ValidationError as exc:
            raise ChangeError(f"{value}: {'; '.join(exc.messages)}") from exc
    key = {"index_name": index._meta.name, "field_name": name, "kind": kind}
    existing = {row.value: row for row in ValueLook.objects.filter(**key)}
    with transaction.atomic():
        for value, data in tidy.items():
            row = existing.get(value)
            if row is None:
                if data:
                    ValueLook.objects.create(**key, value=value, data=data)
            elif only_new:
                continue
            elif not data:
                row.delete()
            elif row.data != data:
                row.data = data
                row.save(update_fields=["data", "updated_at"])
        if not only_new:
            for value, row in existing.items():
                if value not in tidy:
                    row.delete()


def save_look_sources(index: type[Index], name: str, sources: list[str]) -> None:
    """The look sources a field uses (``django_sift.configuration.looks.SOURCES``), all of
    them: the ones not given are turned off."""
    from django_sift.configuration.looks import SOURCES, can_have_looks

    declared = index.get_fields().get(name)
    if declared is None or not can_have_looks(declared):
        raise ChangeError(
            f"{name} isn't a field of {index._meta.name} whose values can have looks."
        )
    unknown = [source for source in sources if source not in SOURCES]
    if unknown:
        raise ChangeError(
            f"There's no look source {unknown[0]!r}; sources: {', '.join(SOURCES)}."
        )
    key = {"index_name": index._meta.name, "field_name": name}
    with transaction.atomic():
        ValueLookSource.objects.filter(**key).exclude(source__in=sources).delete()
        for source in dict.fromkeys(sources):
            ValueLookSource.objects.get_or_create(
                index_name=index._meta.name, field_name=name, source=source
            )


def _group_colours(index: type[Index], name: str, groups: list[dict[str, Any]]) -> None:
    """Colours that come with suggested groups go to the groups' colour look."""
    colours = {
        str(group.get("label", "")): str(group["colour"])
        for group in groups
        if group.get("colour")
    }
    if colours:
        save_looks(index, name, "colour", colours, only_new=True)


def checked_buckets(
    declared: Field[Any],
    buckets: list[dict[str, Any]],
    *,
    facetable: bool | None = None,
) -> list[dict[str, Any]]:
    """Buckets that fit ``declared``, with bounds in the field's JSON form;
    raises ``ChangeError`` saying what's wrong. ``facetable`` is whether the
    field will be a facet, when that's being changed alongside."""
    if not buckets:
        return []
    if not configuration.can_have_buckets(declared):
        raise ChangeError(
            f"{declared.name} is a {declared.type_name} field; buckets need a "
            "number or date field holding one value."
        )
    if not (declared.facetable if facetable is None else facetable):
        raise ChangeError(
            f"Buckets count values, so {declared.name} has to be a facet: set "
            "Facet to Yes."
        )
    try:
        validate_buckets(buckets)
        stored = configuration.stored_buckets(buckets)
        bands = configuration.bands(declared, stored)
        Buckets(declared, bands)  # its own checks: empty or repeated ranges
    except ValidationError as exc:
        raise ChangeError("; ".join(exc.messages)) from exc
    except (TypeError, ValueError, ArithmeticError) as exc:
        raise ChangeError(f"Buckets for {declared.name}: {exc}") from exc
    return [
        {
            "label": band.label.strip(),
            "from": _bound_json(declared, band.lower),
            "to": _bound_json(declared, band.upper),
        }
        for band in bands
    ]


def _bound_json(declared: Field[Any], bound: Any) -> Any:
    """A bound as stored: whole numbers as integers (``50``, not ``"50.0"``)."""
    if bound is None:
        return None
    if isinstance(bound, float | Decimal) and bound == int(bound):
        return int(bound)
    return declared.to_json(bound)


def resolve_analyzer(name: str | None) -> tuple[Analyzer | None, str]:
    """``(your analyzer, built-in name)`` for a name; built-in names are
    reserved, so a name means one or the other."""
    if not name:
        return None, ""
    if name in PRESETS:
        return None, name
    try:
        return Analyzer.objects.get(name=name), ""
    except Analyzer.DoesNotExist:
        known = [*PRESETS, *Analyzer.objects.values_list("name", flat=True)]
        raise ChangeError(f"No analyzer {name!r}. Known: {', '.join(known)}.") from None


def field_values(index: type[Index], name: str) -> FieldValues:
    """A field's current settings, code field or added."""
    index_name = index._meta.name
    row = FieldConfig.objects.filter(index_name=index_name, name=name).first()
    if row is not None and row.added:
        return FieldValues.of(row)
    if name not in index._fields or not configuration.editable(index._fields[name]):
        raise ChangeError(f"{index_name} has no configurable field {name!r}.")
    return FieldValues.of(row) if row is not None else FieldValues()


def save_field(index: type[Index], name: str, values: FieldValues) -> None:
    """Store a field's settings. A code field left with nothing but its
    defaults loses its row, so the code applies again."""
    index_name = index._meta.name
    row = FieldConfig.objects.filter(index_name=index_name, name=name).first()
    if row is not None and row.added:
        _save_added(row, values, index)
        return
    declared = index._fields.get(name)
    if declared is None or not configuration.editable(declared):
        raise ChangeError(f"{index_name} has no configurable field {name!r}.")
    if not _is_text(declared):
        values.boost, values.language = None, ""
        values.analyzer, values.analyzer_preset = None, ""
    raw_groups = values.groups
    values.groups = checked_groups(index, declared, values.groups)
    _group_colours(index, name, raw_groups)
    existing = FieldConfig.objects.filter(index_name=index_name, name=name)
    if _all_defaults(values):
        existing.delete()
        return
    FieldConfig.objects.update_or_create(
        index_name=index_name,
        name=name,
        defaults={
            "origin": FieldConfig.Origin.CODE,
            **{item.name: getattr(values, item.name) for item in fields(FieldValues)},
            "code_defaults": configuration.code_defaults(declared),
        },
    )


def _is_text(declared: Field[Any]) -> bool:
    inner = declared.inner if isinstance(declared, ListField) else declared
    return isinstance(inner, TextField)


def _save_added(row: FieldConfig, values: FieldValues, index: type[Index]) -> None:
    declared = index.get_fields().get(row.name)
    if values.groups and declared is None:
        raise ChangeError(
            f"{row.name} isn't in the index: rebuild it before grouping values."
        )
    row.groups = (
        checked_groups(index, declared, values.groups) if declared is not None else []
    )
    if declared is not None:
        _group_colours(index, row.name, values.groups)
    for flag in FLAGS:
        setattr(row, flag, bool(getattr(values, flag)))
    if row.many:
        row.sortable = False
    text = row.type == FieldConfig.Type.TEXT
    row.label = values.label
    if values.boost is not None:
        row.boost = values.boost
    row.language = values.language if text else ""
    row.analyzer = values.analyzer if text else None
    row.analyzer_preset = values.analyzer_preset if text else ""
    row.options = values.options
    row.save()


def _all_defaults(values: FieldValues) -> bool:
    return (
        all(getattr(values, flag) is None for flag in FLAGS)
        and not values.label
        and values.boost is None
        and not values.language
        and values.analyzer is None
        and not values.analyzer_preset
        and not values.groups
        and not values.options
    )


def add_field(
    index: type[Index],
    *,
    source: str,
    key: str,
    name: str,
    type: str,
    many: bool = False,
    label: str = "",
) -> FieldConfig:
    """Add a field read from an attribute source: facetable and filterable,
    or searchable for text, like ticking it on the Fields tab."""
    index_name = index._meta.name
    if source not in index._attributes:
        known = ", ".join(index._attributes) or "none"
        raise ChangeError(f"{index_name} has no attribute source {source!r} ({known}).")
    if type not in FieldConfig.Type.values:
        raise ChangeError(f"Type must be one of {', '.join(FieldConfig.Type.values)}.")
    if not NAME.match(name):
        raise ChangeError(
            "Names are lowercase letters, digits and underscores, starting with a letter."
        )
    if (
        name in index._fields
        or FieldConfig.objects.filter(index_name=index_name, name=name).exists()
    ):
        raise ChangeError(f"{index_name} already has a field {name!r}.")
    text = type == FieldConfig.Type.TEXT
    return FieldConfig.objects.create(
        index_name=index_name,
        name=name,
        origin=FieldConfig.Origin.ATTRIBUTE,
        label=label,
        source=source,
        key=key,
        type=type,
        many=many,
        facetable=not text,
        filterable=not text,
        searchable=text,
        sortable=False,
        boost=1.0,
    )


@transaction.atomic
def remove_added_field(index: type[Index], name: str) -> None:
    """Remove a field the admin added, with its looks. Refused while
    variants or search page entries read it: they'd quietly stop working."""
    index_name = index._meta.name
    added = FieldConfig.objects.filter(index_name=index_name, name=name).exclude(
        origin=FieldConfig.Origin.CODE
    )
    if not added.exists():
        raise ChangeError(f"{index_name} has no added field {name!r}.")
    variants = list(
        FieldConfig.objects.filter(index_name=index_name, variant_of=name)
        .order_by("name")
        .values_list("name", flat=True)
    )
    if variants:
        raise ChangeError(
            f"{name} has variants ({', '.join(variants)}): remove them first, "
            "on their own field pages."
        )
    titles = {form.key: form.title for form in managed_forms.forms_for(index)}
    entries = FormSetting.objects.filter(form__in=titles, field=name)
    if entries.exists():
        used = ", ".join(f"{entry.name} on {titles[entry.form]}" for entry in entries)
        raise ChangeError(
            f"Search pages filter on {name} ({used}): remove those entries under "
            "Search pages first."
        )
    added.delete()
    ValueLook.objects.filter(index_name=index_name, field_name=name).delete()
    ValueLookSource.objects.filter(index_name=index_name, field_name=name).delete()


def analyzer_steps(steps: list[dict[str, Any]]) -> list[AnalyzerStep]:
    """Checked, unsaved steps from ``{"kind": ..., "language": ..., "min":
    ..., "max": ...}`` dicts, each with only the options its kind takes."""
    built = []
    for position, step in enumerate(steps, start=1):
        kind = step.get("kind", "")
        if kind not in FILTERS:
            raise ChangeError(
                f"Step {position}: kind must be one of {', '.join(FILTERS)}."
            )
        row = AnalyzerStep(
            position=position * 10,
            kind=kind,
            language=step.get("language") or "",
            minimum=step.get("min"),
            maximum=step.get("max"),
        )
        try:
            row.full_clean(exclude=["analyzer"])
        except ValidationError as exc:
            raise ChangeError(f"Step {position}: {'; '.join(exc.messages)}") from exc
        built.append(row)
    return built


def analyzer_spec(
    tokenizer: str, steps: list[dict[str, Any]], name: str = "trial"
) -> Spec:
    """An analyzer to try without saving it."""
    if tokenizer not in TOKENIZERS:
        raise ChangeError(f"Tokenizer must be one of {', '.join(TOKENIZERS)}.")
    return Spec(
        name,
        tokenizer=Step(tokenizer),
        filters=tuple(row.to_step() for row in analyzer_steps(steps)),
    )


@transaction.atomic
def save_analyzer(
    name: str,
    *,
    tokenizer: str = "standard",
    steps: list[dict[str, Any]],
    label: str = "",
    description: str = "",
) -> Analyzer:
    """Create or replace an analyzer of your own, steps and all."""
    if tokenizer not in TOKENIZERS:
        raise ChangeError(f"Tokenizer must be one of {', '.join(TOKENIZERS)}.")
    built = analyzer_steps(steps)
    analyzer = Analyzer.objects.filter(name=name).first() or Analyzer(name=name)
    analyzer.label = label
    analyzer.description = description
    analyzer.tokenizer = tokenizer
    try:
        analyzer.full_clean()
    except ValidationError as exc:
        raise ChangeError("; ".join(exc.messages)) from exc
    analyzer.save()
    analyzer.steps.all().delete()
    for step in built:
        step.analyzer = analyzer
        step.save()
    return analyzer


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

    @classmethod
    def of(cls, row: FormSetting) -> "EntryValues":
        return cls(**{item.name: getattr(row, item.name) for item in fields(cls)})


def check_widget(
    name: str, source: Field[Any] | None, widget: str, *, bucketed: bool
) -> None:
    from django_sift import widgets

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
    from django_sift import widgets
    from django_sift.forms import FacetField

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
        source = managed_forms.index_field_of(base)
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
    if values.profile:
        from django_sift.forms import QueryField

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
    if not NAME.match(name):
        raise ChangeError(
            "Names are lowercase letters, digits and underscores, starting with a letter."
        )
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
    from django_sift.forms import FacetField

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
        transaction.on_commit(configuration.loader.invalidate)


@dataclass
class ProfileEntry:
    """One field a profile reads: its weight and how it matches."""

    field: str
    boost: float = 1.0
    match: str = "words"


def save_profile(
    index: type[Index],
    key: str,
    entries: list[ProfileEntry],
    *,
    label: str = "",
    description: str = "",
) -> SearchProfile:
    """Store what the profile ``key`` reads, replacing the code's profile of
    that key (or adding one). Every entry must be a searchable field of the
    index, with a weight above 0."""
    from sift.exceptions import ConfigurationError
    from sift.query.profiles import Matching, Profile, Searched

    if not NAME.match(key):
        raise ChangeError(
            "A profile's key is lowercase letters, digits and underscores, starting "
            "with a letter."
        )
    if not entries:
        raise ChangeError("A profile reads at least one field.")
    try:
        draft = Profile.of(
            key,
            tuple(Searched(e.field, e.boost, Matching(e.match)) for e in entries),
        )
    except ValueError as exc:
        raise ChangeError(
            f"Matching is one of {', '.join(m.value for m in Matching)}."
        ) from exc
    seen = {(e.field, e.match) for e in entries}
    if len(seen) != len(entries):
        raise ChangeError("A field is listed twice with the same matching.")
    try:
        draft.check(index._meta.name, {**index.get_fields(), **index._translated})
    except ConfigurationError as exc:
        raise ChangeError(str(exc)) from exc
    with transaction.atomic():
        profile, _created = SearchProfile.objects.update_or_create(
            index_name=index._meta.name,
            key=key,
            defaults={"label": label, "description": description},
        )
        profile.fields.all().delete()
        ProfileField.objects.bulk_create(
            ProfileField(profile=profile, field=e.field, boost=e.boost, match=e.match)
            for e in entries
        )
    return profile


def add_to_profile(
    index: type[Index],
    key: str,
    field: str,
    *,
    match: str = "prefix",
    boost: float = 1.0,
) -> SearchProfile:
    """Add ``field`` to what the profile ``key`` reads, keeping the rest of
    it as it is now (the admin's, the code's, or made from the fields), e.g.
    an "as you type" variant to the ``autocomplete`` search."""
    current = index.get_profiles().get(key)
    entries = [
        ProfileEntry(entry.name, entry.boost, entry.match.value)
        for entry in (current.entries if current is not None else ())
    ]
    if any(entry.field == field and entry.match == match for entry in entries):
        raise ChangeError(f"The profile {key!r} already reads {field} that way.")
    entries.append(ProfileEntry(field, boost, match))
    stored = SearchProfile.objects.filter(index_name=index._meta.name, key=key).first()
    return save_profile(
        index,
        key,
        entries,
        label=stored.label
        if stored is not None
        else (current.label if current else ""),
        description=stored.description
        if stored is not None
        else (current.description if current else ""),
    )


def reset_profile(index: type[Index], key: str) -> None:
    """Forget the admin's profile ``key``: the code's applies again (or, for
    one the admin added, it's gone)."""
    deleted, _ = SearchProfile.objects.filter(
        index_name=index._meta.name, key=key
    ).delete()
    if not deleted:
        raise ChangeError(f"{index._meta.name} has no profile {key!r} set here.")


def add_variant(
    index: type[Index],
    of: str,
    recipe: str,
    *,
    name: str = "",
    language: str = "",
    label: str = "",
) -> FieldConfig:
    """Add a variant of the field ``of`` made by ``recipe`` (see
    ``django_sift.configuration.variants``): the same value stored another way. ``name``
    defaults to the field's name with the recipe's suffix; a language
    recipe needs ``language``. Needs a rebuild to fill it."""
    from django_sift.configuration import variants
    from sift.text.languages import LANGUAGES

    index_name = index._meta.name
    found = variants.RECIPES.get(recipe)
    if found is None:
        raise ChangeError(
            f"No variant recipe {recipe!r}; recipes: {', '.join(variants.RECIPES)}."
        )
    source = index.get_fields().get(of)
    if source is None or source.grouped_from:
        raise ChangeError(f"{index_name} has no field {of!r}.")
    if source.variant_of:
        raise ChangeError(
            f"{of} is itself a variant of {source.variant_of}; add the variant to "
            f"{source.variant_of}."
        )
    if not found.fits(source):
        raise ChangeError(f"{of} can't have a {found.name} variant.")
    if found.language and language not in LANGUAGES:
        raise ChangeError(
            f"Pick a language for this variant: {', '.join(sorted(LANGUAGES))}."
        )
    name = name or f"{of}{found.suffix}{language if found.language else ''}"
    if not NAME.match(name):
        raise ChangeError(
            "Names are lowercase letters, digits and underscores, starting with a letter."
        )
    if (
        name in index._fields
        or FieldConfig.objects.filter(index_name=index_name, name=name).exists()
    ):
        raise ChangeError(f"{index_name} already has a field {name!r}.")
    flags = {flag: bool(found.flags.get(flag)) for flag in FLAGS}
    if isinstance(source, ListField):
        flags["sortable"] = False  # several values can't be sorted on
    return FieldConfig.objects.create(
        index_name=index_name,
        name=name,
        origin=FieldConfig.Origin.VARIANT,
        variant_of=of,
        type=found.type,
        label=label,
        analyzer_preset=found.analyzer,
        language=language if found.language else "",
        normalizer=list(found.normalizer),
        boost=1.0,
        **flags,
    )
