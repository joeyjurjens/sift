"""Changes to how indexes are configured: fields, added fields, analyzers.

The admin's Fields tab and the MCP server both write through these, so a
change looks the same wherever it was made, and the admin shows (and can
undo) whatever an assistant did. Saving never touches an engine: a change
that needs a rebuild shows up as pending until one runs.
"""

import re
from dataclasses import dataclass, field, fields
from decimal import Decimal
from typing import Any

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift import configuration
from django_sift.models import (
    AddedField,
    Analyzer,
    AnalyzerStep,
    FieldSetting,
    validate_buckets,
    validate_groups,
)
from sift import configuration as sift_configuration
from sift.analysis import FILTERS, PRESETS, TOKENIZERS, Step
from sift.analysis import Analyzer as Spec
from sift.fields import Field, ListField, TextField
from sift.grouping import Grouping
from sift.index import Index
from sift.params import Buckets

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
    facet_size: int | None = None
    in_form: bool = True
    position: int | None = None
    buckets: list[dict[str, Any]] = field(default_factory=list)
    """Named ranges, ``{"label", "from", "to"}``, for number and date fields."""
    groups: list[dict[str, Any]] = field(default_factory=list)
    """Value groups, ``{"label", "values", "contains", "swatch"}``, for keyword fields."""

    @classmethod
    def of(cls, row: FieldSetting | AddedField) -> "FieldValues":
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
    added = AddedField.objects.filter(index_name=index_name, name=name).first()
    if added is not None:
        return FieldValues.of(added)
    if name not in index._fields or not configuration.editable(index._fields[name]):
        raise ChangeError(f"{index_name} has no configurable field {name!r}.")
    setting = FieldSetting.objects.filter(
        index_name=index_name, field_name=name
    ).first()
    if setting is not None:
        return FieldValues.of(setting)
    return FieldValues(position=configuration.default_positions(index)[name])


def save_field(index: type[Index], name: str, values: FieldValues) -> None:
    """Store a field's settings. A code field left with nothing but its
    defaults loses its row, so the code applies again."""
    index_name = index._meta.name
    added = AddedField.objects.filter(index_name=index_name, name=name).first()
    if added is not None:
        _save_added(added, values, index)
        return
    declared = index._fields.get(name)
    if declared is None or not configuration.editable(declared):
        raise ChangeError(f"{index_name} has no configurable field {name!r}.")
    if not _is_text(declared):
        values.boost, values.language = None, ""
        values.analyzer, values.analyzer_preset = None, ""
    values.groups = checked_groups(index, declared, values.groups)
    values.buckets = checked_buckets(
        declared,
        values.buckets,
        facetable=declared.facetable if values.facetable is None else values.facetable,
    )
    default_position = configuration.default_positions(index)[name]
    if values.position is None:
        values.position = default_position
    existing = FieldSetting.objects.filter(index_name=index_name, field_name=name)
    options = existing.values_list("options", flat=True).first()
    if not options and _all_defaults(values, default_position):
        existing.delete()
        return
    FieldSetting.objects.update_or_create(
        index_name=index_name,
        field_name=name,
        defaults={
            **{item.name: getattr(values, item.name) for item in fields(FieldValues)},
            "code_defaults": configuration.code_defaults(declared),
        },
    )


def _is_text(declared: Field[Any]) -> bool:
    inner = declared.inner if isinstance(declared, ListField) else declared
    return isinstance(inner, TextField)


def _save_added(row: AddedField, values: FieldValues, index: type[Index]) -> None:
    declared = index.get_fields().get(row.name)
    if values.groups and declared is None:
        raise ChangeError(
            f"{row.name} isn't in the index: rebuild it before grouping values."
        )
    row.groups = (
        checked_groups(index, declared, values.groups) if declared is not None else []
    )
    if values.buckets and declared is None:
        raise ChangeError(
            f"{row.name} isn't in the index: rebuild it before adding buckets."
        )
    row.buckets = (
        checked_buckets(declared, values.buckets, facetable=bool(values.facetable))
        if declared is not None
        else []
    )
    for flag in FLAGS:
        setattr(row, flag, bool(getattr(values, flag)))
    if row.many:
        row.sortable = False
    text = row.type == AddedField.Type.TEXT
    row.label = values.label
    if values.boost is not None:
        row.boost = values.boost
    row.language = values.language if text else ""
    row.analyzer = values.analyzer if text else None
    row.analyzer_preset = values.analyzer_preset if text else ""
    row.in_form = values.in_form
    if values.position is not None:
        row.position = values.position
    row.facet_size = values.facet_size
    row.save()


def _all_defaults(values: FieldValues, default_position: int) -> bool:
    return (
        all(getattr(values, flag) is None for flag in FLAGS)
        and not values.label
        and values.boost is None
        and not values.language
        and values.analyzer is None
        and not values.analyzer_preset
        and values.facet_size is None
        and not values.buckets
        and not values.groups
        and values.in_form
        and values.position == default_position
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
    position: int | None = None,
) -> AddedField:
    """Add a field read from an attribute source: facetable and filterable,
    or searchable for text, like ticking it on the Fields tab."""
    index_name = index._meta.name
    if source not in index._attributes:
        known = ", ".join(index._attributes) or "none"
        raise ChangeError(f"{index_name} has no attribute source {source!r} ({known}).")
    if type not in AddedField.Type.values:
        raise ChangeError(f"Type must be one of {', '.join(AddedField.Type.values)}.")
    if not NAME.match(name):
        raise ChangeError(
            "Names are lowercase letters, digits and underscores, starting with a letter."
        )
    if (
        name in index._fields
        or AddedField.objects.filter(index_name=index_name, name=name).exists()
    ):
        raise ChangeError(f"{index_name} already has a field {name!r}.")
    if position is None:
        position = 10_000 + AddedField.objects.filter(index_name=index_name).count()
    text = type == AddedField.Type.TEXT
    return AddedField.objects.create(
        index_name=index_name,
        name=name,
        label=label,
        source=source,
        key=key,
        type=type,
        many=many,
        facetable=not text,
        filterable=not text,
        searchable=text,
        position=position,
    )


def remove_added_field(index: type[Index], name: str) -> None:
    deleted, _ = AddedField.objects.filter(
        index_name=index._meta.name, name=name
    ).delete()
    if not deleted:
        raise ChangeError(f"{index._meta.name} has no added field {name!r}.")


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
