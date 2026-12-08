"""Changes to an index's fields: the code's, added ones and variants."""

from dataclasses import dataclass, field, fields
from decimal import Decimal
from enum import Enum
from typing import Any, Literal

from django.core.exceptions import ValidationError
from django.db import transaction

from django_sift import configuration
from django_sift.configuration import variants
from django_sift.configuration.changes.base import ChangeError, check_name
from django_sift.configuration.changes.looks import save_looks
from django_sift.forms.managed import forms_for
from django_sift.models import (
    Analyzer,
    FieldConfig,
    FormSetting,
    ValueLook,
    ValueLookSource,
)
from django_sift.models.validators import validate_buckets, validate_groups
from python_sift import configuration as sift_configuration
from python_sift.exceptions import ConfigurationError, FieldError
from python_sift.params import Buckets
from python_sift.schema.fields import Field, ListField, TextField
from python_sift.schema.grouping import Grouping
from python_sift.schema.index import Index
from python_sift.text.analysis import PRESETS
from python_sift.text.languages import LANGUAGES
from python_sift.text.normalizers import Normalizer

FLAGS = ("searchable", "filterable", "facetable", "sortable")


class Recipe(Enum):
    NORMALIZER = "recipe"
    """``add_variant``'s default: the recipe's own normalizer."""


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
    normalizer: list[Any] = field(default_factory=list)
    """For added keyword fields: ``Normalizer.as_data()``'s steps. The
    code's fields keep their code's normalizer."""

    @classmethod
    def of(cls, row: FieldConfig) -> "FieldValues":
        return cls(**{item.name: getattr(row, item.name) for item in fields(cls)})


def can_have_groups(declared: Field[Any]) -> bool:
    """Keyword fields, one value or a list: groups are text values."""
    inner = declared.element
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
    except (
        TypeError,
        ValueError,
        ArithmeticError,
        ConfigurationError,
        FieldError,
    ) as exc:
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
    values.normalizer = []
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
    inner = declared.element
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
    row.normalizer = (
        checked_normalizer(values.normalizer)
        if row.type == FieldConfig.Type.KEYWORD
        else []
    )
    row.save()


def checked_normalizer(data: list[Any]) -> list[Any]:
    """Normalizer steps as stored, checked; raises ``ChangeError``."""
    try:
        return _normalizer_data(Normalizer.from_data(data))
    except ConfigurationError as exc:
        raise ChangeError(str(exc)) from exc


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
    check_name(name)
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
    titles = {form.key: form.title for form in forms_for(index)}
    entries = FormSetting.objects.filter(form__in=titles, field=name)
    if entries.exists():
        used = ", ".join(f"{entry.name} on {titles[entry.form]}" for entry in entries)
        raise ChangeError(
            f"Search pages filter on {name} ({used}): remove those entries under "
            "Search pages first."
        )
    added.delete()
    ValueLook.objects.filter(index_name=index_name, field=name).delete()
    ValueLookSource.objects.filter(index_name=index_name, field=name).delete()


def reset_field(index: type[Index], name: str) -> None:
    """Forget the admin's settings for a code field: the code applies again."""
    FieldConfig.objects.filter(
        index_name=index._meta.name, name=name, origin=FieldConfig.Origin.CODE
    ).delete()


def add_variant(
    index: type[Index],
    of: str,
    recipe: str,
    *,
    name: str = "",
    language: str = "",
    label: str = "",
    normalizer: Normalizer | None | Literal[Recipe.NORMALIZER] = Recipe.NORMALIZER,
) -> FieldConfig:
    """Add a variant of the field ``of`` made by ``recipe`` (see
    ``django_sift.configuration.variants``): the same value stored another way. ``name``
    defaults to the field's name with the recipe's suffix; a language
    recipe needs ``language``. A keyword recipe's values are cleaned by
    its own normalizer unless ``normalizer`` gives another (``None``: as
    they are). Needs a rebuild to fill it."""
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
    check_name(name)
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
        label=label or _variant_label(source, found),
        analyzer_preset=found.analyzer,
        language=language if found.language else "",
        normalizer=_normalizer_data(
            None
            if found.type != "keyword"
            else found.normalizer
            if normalizer is Recipe.NORMALIZER
            else normalizer
        ),
        boost=1.0,
        **flags,
    )


def _normalizer_data(normalizer: Normalizer | None) -> list[Any]:
    return normalizer.as_data() if normalizer is not None else []


def _variant_label(source: Field[Any], recipe: variants.VariantRecipe) -> str:
    return f"{source.display_label}, {recipe.named}" if recipe.named else ""
