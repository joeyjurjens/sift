"""Index configuration: how fields are used, changed without changing code.

Code defines an index: which documents, which fields, how values are
read. Configuration adjusts it on top, per index, at runtime:

- ``FieldSettings`` override a field's flags, boost, language, label and
  engine options; ``None`` keeps what the code says;
- ``AddedField`` adds a field read from an ``Attributes`` source;
- ``groupings`` group a field's values into fewer facet values (see
  ``python_sift.schema.grouping``), stored in a ``<field>_grouped`` field.

A provider returns the configuration of an index; django-sift's admin is
one, any other store works through ``use()``:

    sift.configuration.use(lambda index: settings_store.get(index._meta.name))

``Index.get_fields()`` then returns the effective fields, and everything
(searches, backends, forms) works with them. Typed references such as
``ArticleIndex.title`` keep naming the field; its effective flags come
from ``get_field()``.

Changes to search-time settings (boosts, labels, which fields are
searched) apply at once. Changes to how documents are stored (added
fields, languages, flags some engines index separately) take effect after
a rebuild; ``schema_signature()`` tells when one is due.
"""

import copy
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import ConfigurationError
from python_sift.schema.fields import (
    BooleanField,
    DateField,
    DateTimeField,
    DecimalField,
    Field,
    FloatField,
    IntegerField,
    KeywordField,
    ListField,
    TextField,
)
from python_sift.schema.grouping import Grouping
from python_sift.schema.names import FIELD_NAME
from python_sift.schema.variants import check_variant
from python_sift.text.analysis import Analyzer
from python_sift.text.normalizers import Normalizer

if TYPE_CHECKING:
    from python_sift.query.profiles import Searched
    from python_sift.query.typos import Typos
    from python_sift.schema.index import Index

__all__ = [
    "FIELD_TYPES",
    "AddedField",
    "FieldSettings",
    "IndexSettings",
    "ProfileSettings",
    "Provider",
    "build",
    "coerce",
    "configured",
    "effective_fields",
    "grouped",
    "grouped_name",
    "merge_options",
    "schema_signature",
    "settings_for",
    "use",
]

FIELD_TYPES: dict[str, type[Field[Any]]] = {
    "text": TextField,
    "keyword": KeywordField,
    "integer": IntegerField,
    "float": FloatField,
    "decimal": DecimalField,
    "boolean": BooleanField,
    "date": DateField,
    "datetime": DateTimeField,
}
"""The types an added field can have."""


@dataclass(frozen=True)
class FieldSettings:
    """Overrides for one field; ``None`` (or ``""`` for text) keeps the code's."""

    searchable: bool | None = None
    filterable: bool | None = None
    facetable: bool | None = None
    sortable: bool | None = None
    boost: float | None = None
    language: str | None = None
    label: str = ""
    analyzer: str | None = None
    """The name of one of ``IndexSettings.analyzers``; ``""`` removes the code's."""
    options: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    """Per-engine options, merged over the field's own (``{"elasticsearch": {...}}``)."""


@dataclass(frozen=True)
class AddedField:
    """A field configuration adds: read from attribute source ``source``
    (its ``key``), or, with ``variant_of``, another field's value stored
    another way (``Field(variant_of=...)``): the title as you type, a
    keyword's exact value for sorting. A variant holds several values when
    its field does; ``source``, ``key`` and ``many`` don't apply to it."""

    name: str
    type: str
    source: str = ""
    key: str = ""
    many: bool = False
    searchable: bool = False
    filterable: bool = False
    facetable: bool = False
    sortable: bool = False
    boost: float = 1.0
    language: str | None = None
    label: str = ""
    analyzer: str | None = None
    options: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    variant_of: str = ""
    normalizer: Normalizer | None = None
    """For keyword fields: how values are stored and compared
    (``python_sift.text.normalizers``)."""


@dataclass(frozen=True)
class ProfileSettings:
    """A search profile as configured outside the code (``python_sift.query.profiles``):
    it replaces the code's profile of the same name, or adds one. Entries
    naming fields the index no longer has (or that aren't searchable) are
    left out; a profile left with none keeps the code's."""

    entries: tuple["Searched", ...]
    label: str = ""
    description: str = ""
    words: str = "any"
    """How many typed words a result needs: a ``profiles.Words`` value."""
    relax: bool = False


@dataclass(frozen=True)
class IndexSettings:
    fields: Mapping[str, FieldSettings] = field(default_factory=dict)
    added: tuple[AddedField, ...] = ()
    analyzers: Mapping[str, Analyzer] = field(default_factory=dict)
    """Analyzers the settings name, by name."""
    groupings: Mapping[str, Grouping] = field(default_factory=dict)
    """Value groups per field name, each stored in ``<field>_grouped``."""
    profiles: Mapping[str, ProfileSettings] = field(default_factory=dict)
    """Search profiles by name; they don't change what's stored."""
    typos: "Typos | None" = None
    """Typo rules replacing the code's (``Meta.typos``); they don't change
    what's stored."""

    @cached_property
    def version(self) -> str:
        """A fingerprint, so effective fields are rebuilt only when it
        changes; worked out once per settings object, as it's read on every
        field lookup."""
        data = {
            "fields": {name: asdict(s) for name, s in sorted(self.fields.items())},
            "added": [asdict(a) for a in self.added],
            "analyzers": {n: a.fingerprint for n, a in sorted(self.analyzers.items())},
            "groupings": {n: g.fingerprint for n, g in sorted(self.groupings.items())},
        }
        raw = json.dumps(data, sort_keys=True, default=str).encode()
        return hashlib.sha256(raw).hexdigest()[:16]


type Provider = Callable[[type["Index"]], IndexSettings | None]

provider: Provider | None = None
_cache: dict[type["Index"], tuple[tuple[str, int, int], dict[str, Field[Any]]]] = {}


def use(source: Provider | None) -> None:
    """Configure every index through ``source(index)``; ``None`` turns it off."""
    global provider
    provider = source
    _cache.clear()


def settings_for(index: type["Index"]) -> IndexSettings | None:
    return provider(index) if provider is not None else None


def effective_fields(index: type["Index"]) -> dict[str, Field[Any]]:
    """The index's fields with its configuration applied (see the module docs)."""
    settings = settings_for(index)
    if settings is None or not (
        settings.fields or settings.added or settings.groupings
    ):
        return index._fields
    # Translated fields depend on the translation source too.
    from python_sift.schema import dimensions, translations

    version = (settings.version, translations.version(), dimensions.version())
    cached = _cache.get(index)
    if cached is not None and cached[0] == version:
        return cached[1]
    fields: dict[str, Field[Any]] = {}
    for name, declared in index._fields.items():
        overrides = settings.fields.get(name)
        fields[name] = (
            configured(declared, overrides, settings.analyzers)
            if overrides
            else declared
        )
    # Variants last: they may be of a field added from an attribute.
    for added in sorted(settings.added, key=lambda item: bool(item.variant_of)):
        if added.name in fields:
            raise ConfigurationError(
                f"{index._meta.name}: added field {added.name!r} clashes with a field."
            )
        fields[added.name] = build(index, added, settings.analyzers, fields)
    for source, grouping in settings.groupings.items():
        if source not in fields:
            continue  # its field was removed; the admin reports it
        name = grouped_name(source)
        if name in fields:
            raise ConfigurationError(
                f"{index._meta.name}: {name!r}, for {source}'s groups, is taken."
            )
        fields[name] = grouped(fields[source], grouping)
    _cache[index] = (version, fields)
    return fields


def grouped_name(source: str) -> str:
    return f"{source}_grouped"


def grouped(source: Field[Any], grouping: Grouping) -> Field[Any]:
    """The field holding ``source``'s values grouped: a facet, filterable,
    with ``source``'s label, filled when documents are prepared."""
    result: Field[Any] = ListField(KeywordField(), filterable=True, facetable=True)
    result.name = grouped_name(source.name)
    result.label = source.label
    result.variant_of = source.name
    result.grouping = grouping
    return result


def configured(
    declared: Field[Any],
    overrides: FieldSettings,
    analyzers: Mapping[str, Analyzer] | None = None,
) -> Field[Any]:
    """A copy of ``declared`` with ``overrides`` applied."""
    result = copy.copy(declared)
    for flag in ("searchable", "filterable", "facetable", "sortable"):
        value = getattr(overrides, flag)
        if value is not None:
            setattr(result, flag, value)
    target = result
    if isinstance(result, ListField):
        # Boost and language belong to the elements' field.
        result.inner = target = copy.copy(result.inner)
    if overrides.boost is not None and isinstance(target, TextField):
        target.boost = overrides.boost
    if overrides.language is not None:
        target.language = overrides.language or None
    if overrides.analyzer is not None:
        target.analyzer = (
            (analyzers or {}).get(overrides.analyzer) if overrides.analyzer else None
        )
    if overrides.label:
        result.label = overrides.label
    if overrides.options:
        result.options = merge_options(declared.options, overrides.options)
    return result


def build(
    index: type["Index"],
    added: AddedField,
    analyzers: Mapping[str, Analyzer] | None = None,
    fields: Mapping[str, Field[Any]] | None = None,
) -> Field[Any]:
    """The field an ``AddedField`` describes. A variant's field must be in
    ``fields`` (default: the index's own)."""
    FIELD_NAME.check(added.name, "field name", owner=index._meta.name)
    many = added.many
    if added.variant_of:
        target = check_variant(
            index._meta.name,
            added.name,
            added.variant_of,
            fields if fields is not None else index._fields,
        )
        # A variant holds one value or several, as its field does.
        many = isinstance(target, ListField)
    elif added.source not in index._attributes:
        raise ConfigurationError(
            f"{index._meta.name} has no attribute source {added.source!r}; "
            f"sources: {', '.join(index._attributes) or 'none'}."
        )
    kind = FIELD_TYPES.get(added.type)
    if kind is None:
        raise ConfigurationError(f"Unknown field type {added.type!r}.")
    inner: Field[Any] = kind(null=True)
    if added.normalizer is not None and isinstance(inner, KeywordField):
        inner.normalizer = added.normalizer
    if isinstance(inner, TextField):
        inner.boost = added.boost
    inner.language = added.language
    if added.analyzer:
        inner.analyzer = (analyzers or {}).get(added.analyzer)
    result: Field[Any] = (
        ListField(
            inner,
            searchable=added.searchable,
            filterable=added.filterable,
            facetable=added.facetable,
            options=dict(added.options),
        )
        if many
        else inner
    )
    if not many:
        result.searchable = added.searchable
        result.filterable = added.filterable
        result.facetable = added.facetable
        result.sortable = added.sortable
        result.options = dict(added.options)
    result.name = added.name
    result.label = added.label
    if added.variant_of:
        result.variant_of = added.variant_of
    else:
        result.attribute = (added.source, added.key)
    return result


def merge_options(
    base: Mapping[str, Mapping[str, Any]], extra: Mapping[str, Mapping[str, Any]]
) -> dict[str, Mapping[str, Any]]:
    merged: dict[str, Mapping[str, Any]] = {}
    for family in {*base, *extra}:
        merged[family] = {**base.get(family, {}), **extra.get(family, {})}
    return merged


def schema_signature(index: type["Index"]) -> dict[str, Any]:
    """What documents' storage depends on: each field's type and flags,
    language and options. When it differs from the one a backend was last
    set up with, documents need a rebuild to match the configuration."""
    signature: dict[str, Any] = {}
    for name, declared in index.get_fields().items():
        inner = declared.element
        signature[name] = {
            "type": declared.type_name,
            "many": isinstance(declared, ListField),
            "searchable": declared.searchable,
            "filterable": declared.filterable,
            "facetable": declared.facetable,
            "sortable": declared.sortable,
            "language": getattr(inner, "language", None),
            "analyzer": inner.analyzer.fingerprint if inner.analyzer else None,
            "normalizer": normalizer.as_data()
            if (normalizer := getattr(inner, "normalizer", None)) is not None
            else None,
            "options": json.loads(json.dumps(declared.options, default=str)),
            "attribute": list(declared.attribute) if declared.attribute else None,
            "grouping": declared.grouping.fingerprint if declared.grouping else None,
        }
    return signature


def coerce(declared: Field[Any], value: Any) -> Any:
    """An attribute value as ``declared`` stores it: attribute sources often
    give text ("40", "true") for numbers and booleans. Values that don't
    fit are left out (``None``) rather than failing the whole document."""
    inner = declared.element
    if isinstance(declared, ListField):
        items = value if isinstance(value, list | tuple) else [value]
        return [v for v in (coerce(inner, item) for item in items) if v is not None]
    if isinstance(value, list | tuple):
        value = value[0] if value else None
    if value is None or value == "":
        return None
    if isinstance(inner, TextField | KeywordField):
        return str(value)
    try:
        if isinstance(value, str):
            return inner.parse(value.strip())
        if isinstance(inner, IntegerField):
            return int(value)
        if isinstance(inner, FloatField):
            return float(value)
        if isinstance(inner, DecimalField):
            return inner.parse(str(value))
        if isinstance(inner, BooleanField):
            return bool(value)
    except (TypeError, ValueError, ArithmeticError):
        return None
    return value
