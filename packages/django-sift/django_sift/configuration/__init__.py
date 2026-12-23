"""Index configuration from the admin: ``FieldConfig`` rows and the rest.

The rows become ``python_sift.configuration`` settings, so every index's
effective fields follow the admin (see ``python_sift.configuration``). Like the
search rules, they're cached per process by a ``VersionedLoader``.

Code stays the default: a setting only overrides what it sets. When the
code changes under an override, or an added field no longer fits the code
(its source was removed, a code field took its name), ``drift.notices()``
says so for the admin, and the provider leaves the broken parts out rather than
failing searches.

Everything ``python_sift.configuration`` offers is here too, so
``sift.configuration`` means the same with ``import python_sift as sift``
and ``import django_sift as sift``.
"""

import dataclasses
import logging
from collections.abc import Collection, Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django_sift.configuration.loading import VersionedLoader
from django_sift.suggestions.definition import Line, Show, SuggestionsEntry
from python_sift import configuration, params
from python_sift.configuration import *  # noqa: F403
from python_sift.configuration import (
    FIELD_TYPES,
    AddedField,
    FieldSettings,
    IndexSettings,
    ProfileSettings,
)
from python_sift.exceptions import ConfigurationError
from python_sift.query.profiles import Matching, Searched
from python_sift.schema.fields import Field, Ordered, TextField, VectorField
from python_sift.schema.grouping import Grouping
from python_sift.schema.objects import ElementsField
from python_sift.text.analysis import PRESETS
from python_sift.text.normalizers import Normalizer

if TYPE_CHECKING:
    from typing_extensions import TypeIs

    from python_sift.schema.index import Index

VERSION_KEY = "sift:configuration:version"


@dataclass(frozen=True)
class FormEntry:
    """The admin's adjustment to one entry of a managed search form; see
    ``models.FormSetting``. Empty values keep what the form's code says."""

    name: str
    field: str = ""
    """For entries the admin adds: the index field they filter on."""
    kind: str = ""
    label: str = ""
    position: int | None = None
    hidden: bool = False
    facet_size: int | None = None
    buckets: tuple[tuple[str, Any, Any], ...] = ()
    """Named ranges as stored: ``(label, from, to)`` in JSON form."""
    values: str = ""
    """``raw`` or ``grouped``, for fields with value groups."""
    widget: str = ""
    """A facet's widget by name; see ``django_sift.widgets``."""
    profile: str = ""
    """For the search box: the search profile its text is read with."""
    last_word: str = ""
    """For the search box: ``prefix`` or ``whole``, how its last word matches."""
    # dataclasses.field: this class's own ``field`` hides the import here.
    widget_options: dict[str, Any] = dataclasses.field(default_factory=dict)
    """The widget's options; see ``widgets.clean_options``."""


@dataclass(frozen=True)
class FormRuleEntry:
    """An entry adjusted where ``when`` is ``equals``; see ``models.FormRule``.
    Empty values keep what the form says there."""

    when: str
    equals: str
    name: str
    show: str = ""
    """``show``, ``hide`` or empty."""
    position: int | None = None
    label: str = ""
    facet_size: int | None = None


@dataclass
class Loaded:
    settings: dict[str, IndexSettings] = field(default_factory=dict)
    forms: dict[str, dict[str, FormEntry]] = field(default_factory=dict)
    """Admin adjustments per managed form key, by entry name."""
    rules: dict[str, tuple[FormRuleEntry, ...]] = field(default_factory=dict)
    """Admin rules per managed form key."""
    picking: dict[str, dict[str, bool]] = field(default_factory=dict)
    """Per managed form key: nested field → whether its facets pick within
    one element, where the admin decided."""
    looks: dict[tuple[str, str], dict[str, dict[str, str]]] = field(
        default_factory=dict
    )
    """How values look, per (index, field): kind → value → data."""
    sources: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    """Look sources a field uses, per (index, field)."""
    suggestions: dict[str, SuggestionsEntry] = field(default_factory=dict)
    """The admin's changes to what each managed form's dropdown suggests."""


def added_field(row: Any) -> AddedField:
    """The core's description of a field the admin added (a ``FieldConfig``)."""
    return AddedField(
        name=row.name,
        type=row.type,
        source=row.source,
        key=row.key,
        many=row.many,
        searchable=bool(row.searchable),
        filterable=bool(row.filterable),
        facetable=bool(row.facetable),
        sortable=bool(row.sortable) and not row.many,
        boost=row.boost if row.boost is not None else 1.0,
        language=row.language or None,
        label=row.label,
        analyzer=row.analyzer_name,
        options=row.options or {},
        variant_of=row.variant_of,
        normalizer=Normalizer.from_data(row.normalizer or ()),
    )


def load() -> Loaded:
    from django_sift.models import (
        Analyzer,
        FieldConfig,
        FormPicking,
        FormRule,
        FormSetting,
        SearchProfile,
        SearchSuggestions,
        TypoRules,
        ValueLook,
        ValueLookSource,
    )

    loaded = Loaded()
    fields: dict[str, dict[str, FieldSettings]] = {}
    # Built-in names are reserved, so these never clash with yours.
    analyzers: dict[str, Any] = dict(PRESETS)
    for analyzer in Analyzer.objects.prefetch_related("steps"):
        try:
            analyzers[analyzer.name] = analyzer.to_spec()
        except ConfigurationError as exc:
            logging.getLogger(__name__).warning(
                "Ignoring analyzer %s: %s", analyzer.name, exc
            )
    used: dict[str, set[str]] = {}
    groupings: dict[str, dict[str, Grouping]] = {}
    added: dict[str, list[AddedField]] = {}
    for row in FieldConfig.objects.select_related("analyzer"):
        if row.added and not row.enabled:
            continue
        _add_grouping(groupings, row.index_name, row.name, row.groups)
        if row.analyzer_name is not None:
            used.setdefault(row.index_name, set()).add(row.analyzer_name)
        if row.added:
            added.setdefault(row.index_name, []).append(added_field(row))
            continue
        fields.setdefault(row.index_name, {})[row.name] = FieldSettings(
            searchable=row.searchable,
            filterable=row.filterable,
            facetable=row.facetable,
            sortable=row.sortable,
            boost=row.boost,
            language=row.language or None,
            label=row.label,
            analyzer=row.analyzer_name,
            options=row.options or {},
        )
    for row in ValueLookSource.objects.all():
        loaded.sources.setdefault((row.index_name, row.field), []).append(row.source)
    for look in ValueLook.objects.all():
        loaded.looks.setdefault((look.index_name, look.field), {}).setdefault(
            look.kind, {}
        )[look.value] = look.data
    for row in FormSetting.objects.all():
        loaded.forms.setdefault(row.form, {})[row.name] = FormEntry(
            name=row.name,
            field=row.field,
            kind=row.kind,
            label=row.label,
            position=row.position,
            hidden=row.hidden,
            facet_size=row.facet_size,
            buckets=stored_buckets(row.buckets),
            values=row.values,
            widget=row.widget,
            widget_options=row.widget_options or {},
            profile=row.profile,
            last_word=row.last_word,
        )
    rules: dict[str, list[FormRuleEntry]] = {}
    for rule in FormRule.objects.all():
        rules.setdefault(rule.form, []).append(
            FormRuleEntry(
                when=rule.when,
                equals=rule.equals,
                name=rule.name,
                show=rule.show,
                position=rule.position,
                label=rule.label,
                facet_size=rule.facet_size,
            )
        )
    loaded.rules = {key: tuple(found) for key, found in rules.items()}
    for suggestions in SearchSuggestions.objects.prefetch_related("lines"):
        loaded.suggestions[suggestions.form] = SuggestionsEntry(
            searches_shown=suggestions.searches_shown,
            searches=suggestions.searches,
            items_shown=suggestions.items_shown,
            items=suggestions.items,
            lines=tuple(
                Line(
                    line.field,
                    Show(line.show),
                    labelled=line.labelled,
                    size=line.size,
                    currency=line.currency,
                )
                for line in suggestions.lines.all()
                if line.show in Show
            ),
        )
    for picking in FormPicking.objects.all():
        loaded.picking.setdefault(picking.form, {})[picking.field] = picking.together
    profiles: dict[str, dict[str, ProfileSettings]] = {}
    for profile in SearchProfile.objects.prefetch_related("fields"):
        profiles.setdefault(profile.index_name, {})[profile.key] = ProfileSettings(
            tuple(
                Searched(row.field, row.boost, Matching(row.match))
                for row in profile.fields.all()
            ),
            label=profile.label,
            description=profile.description,
            words=profile.words,
            relax=profile.relax,
        )
    typos = {rules.index_name: rules.to_typos() for rules in TypoRules.objects.all()}
    for name in {*fields, *added, *profiles, *typos}:
        loaded.settings[name] = IndexSettings(
            typos=typos.get(name),
            groupings=groupings.get(name, {}),
            fields=fields.get(name, {}),
            added=tuple(added.get(name, ())),
            profiles=profiles.get(name, {}),
            analyzers={
                analyzer: analyzers[analyzer]
                for analyzer in sorted(used.get(name, ()))
                if analyzer in analyzers
            },
        )
    return loaded


loader = VersionedLoader(VERSION_KEY, load, Loaded)


_trying_profile: ContextVar[tuple[str, str, ProfileSettings] | None] = ContextVar(
    "sift_trying_profile", default=None
)


@contextmanager
def trying_profile(
    index_name: str, key: str, profile: ProfileSettings
) -> Generator[None]:
    """Searches of ``index_name`` inside the block read ``profile`` as the
    profile ``key``, saved or not: the profile editor's comparison."""
    token = _trying_profile.set((index_name, key, profile))
    try:
        yield
    finally:
        _trying_profile.reset(token)


def provider(index: type["Index"]) -> IndexSettings | None:
    """The admin's settings for ``index``, without parts that no longer fit.
    A partition (``python_sift.schema.partitions``) has its index's settings."""
    index = index._partition_of or index
    settings = loader.get().settings.get(index._meta.name)
    tried = _trying_profile.get()
    if tried is not None and tried[0] == index._meta.name:
        settings = replace(
            settings or IndexSettings(),
            profiles={**(settings.profiles if settings else {}), tried[1]: tried[2]},
        )
    if settings is None:
        return None
    attributes = {
        added.name
        for added in settings.added
        if not added.variant_of and not added_problem(index, added)
    }
    fitting = tuple(
        added for added in settings.added if not added_problem(index, added, attributes)
    )
    if len(fitting) == len(settings.added):
        return settings
    return replace(settings, added=fitting)


def value_looks(index_name: str, field: str) -> dict[str, dict[str, str]]:
    """How a field's values look, as set in the admin: kind → value → data."""
    return loader.get().looks.get((index_name, field), {})


def stored_looks(index_name: str, field: str) -> tuple[Any, ...]:
    """The admin's looks for a field, as ``python_sift.display.looks`` looks; kinds no
    longer registered are left out."""
    from django_sift.configuration.looks import KINDS, SOURCES

    set_by_hand = tuple(
        KINDS[kind].look(values)
        for kind, values in value_looks(index_name, field).items()
        if kind in KINDS and values
    )
    worked_out = tuple(
        SOURCES[name].look()
        for name in look_sources(index_name, field)
        if name in SOURCES
    )
    return (*set_by_hand, *worked_out)


def look_sources(index_name: str, field: str) -> list[str]:
    """The look sources a field uses, by name."""
    return loader.get().sources.get((index_name, field), [])


def form_settings(key: str) -> dict[str, FormEntry]:
    """The admin's adjustments to the managed form ``key``, by entry name."""
    return loader.get().forms.get(key, {})


def form_picking(key: str) -> dict[str, bool]:
    """The admin's say on picking within one element, for the managed form
    ``key``: nested field → together."""
    return loader.get().picking.get(key, {})


def form_rules(key: str) -> tuple[FormRuleEntry, ...]:
    """The admin's rules for the managed form ``key``."""
    return loader.get().rules.get(key, ())


def form_suggestions(key: str) -> SuggestionsEntry | None:
    """The admin's changes to what the managed form ``key``'s dropdown
    suggests, if any."""
    return loader.get().suggestions.get(key)


def _add_grouping(
    found: dict[str, dict[str, Grouping]], index_name: str, field: str, raw: Any
) -> None:
    if not raw:
        return
    try:
        found.setdefault(index_name, {})[field] = Grouping.from_json(raw)
    except (ConfigurationError, TypeError, AttributeError):
        pass  # saved through validation; a hand-edited row mustn't break searches


def stored_buckets(raw: Any) -> tuple[tuple[str, Any, Any], ...]:
    return tuple(
        (str(item.get("label", "")), item.get("from"), item.get("to"))
        for item in raw or ()
        if isinstance(item, dict)
    )


def can_have_buckets(declared: object) -> "TypeIs[Ordered[Any]]":
    """Number and date fields that hold one value: ranges need an order."""
    return params.can_range(declared)


def bands(
    declared: Field[Any], stored: Sequence[tuple[str, Any, Any]]
) -> list[params.Band]:
    """Stored buckets as typed bands; raises ``ValueError`` for bounds that
    don't fit the field, so a broken setting is reported, not half-applied."""
    found = []
    for label, lower, upper in stored:
        found.append(
            params.Band(
                label,
                None if lower in (None, "") else declared.from_json(lower),
                None if upper in (None, "") else declared.from_json(upper),
            )
        )
    return found


def editable(declared: Field[Any]) -> bool:
    """Whether a field has settings: not vectors, nor nested fields' stored
    elements or the smallest and largest values kept beside them (those
    follow their sub-field)."""
    return (
        not isinstance(declared, ElementsField | VectorField)
        and declared.summary_of is None
    )


def added_problem(
    index: type["Index"], added: AddedField, others: Collection[str] = ()
) -> str:
    """Why an added field can't be used now, or ``""``; ``others`` are the
    names of fields added from attributes, which variants may be of."""
    if added.name in index._fields:
        return f"the code now has a field named {added.name!r}"
    if added.variant_of:
        target = index._fields.get(added.variant_of)
        if target is None and added.variant_of not in others:
            return f"its field {added.variant_of!r} is gone"
        if target is not None and (target.variant_of or target.parent is not None):
            return f"{added.variant_of} can't have variants"
    elif added.source not in index._attributes:
        return f"the code no longer has the attribute source {added.source!r}"
    if added.type not in FIELD_TYPES:
        return f"unknown type {added.type!r}"
    return ""


def code_defaults(declared: Field[Any]) -> dict[str, Any]:
    """What the code says about a field, for the settings that override it."""
    inner = declared.element
    return {
        "searchable": declared.searchable,
        "filterable": declared.filterable,
        "facetable": declared.facetable,
        "sortable": declared.sortable,
        "boost": inner.boost if isinstance(inner, TextField) else None,
        "language": getattr(inner, "language", None) or "",
        "label": declared.label,
    }


def connect() -> None:
    from django.db.models.signals import post_delete, post_save

    from django_sift.models import (
        Analyzer,
        AnalyzerStep,
        FieldConfig,
        FormPicking,
        FormRule,
        FormSetting,
        ProfileField,
        SearchProfile,
        SearchSuggestions,
        SuggestionLine,
        TypoRules,
        ValueLook,
        ValueLookSource,
    )

    for model in (
        FieldConfig,
        SearchProfile,
        ProfileField,
        Analyzer,
        AnalyzerStep,
        FormSetting,
        FormRule,
        FormPicking,
        SearchSuggestions,
        SuggestionLine,
        TypoRules,
        ValueLook,
        ValueLookSource,
    ):
        post_save.connect(
            _changed, sender=model, dispatch_uid=f"sift-config-save-{model.__name__}"
        )
        post_delete.connect(
            _changed, sender=model, dispatch_uid=f"sift-config-delete-{model.__name__}"
        )
    configuration.use(provider)


def _changed(sender: Any, **kwargs: Any) -> None:
    loader.changed()
