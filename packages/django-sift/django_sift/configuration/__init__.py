"""Index configuration from the admin: ``FieldConfig`` rows and the rest.

The rows become ``sift.configuration`` settings, so every index's
effective fields follow the admin (see ``sift.configuration``). Like the
search rules, they're cached per process; saving or deleting a row bumps a
version key in Django's cache, so other processes reload within
``CHECK_INTERVAL``.

Code stays the default: a setting only overrides what it sets. When the
code changes under an override, or an added field no longer fits the code
(its source was removed, a code field took its name), ``notices()`` says
so for the admin, and the provider leaves the broken parts out rather than
failing searches.
"""

import asyncio
import dataclasses
import threading
import time
from collections.abc import Collection, Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django.core.cache import cache
from django.core.exceptions import SynchronousOnlyOperation
from django.db import DatabaseError, close_old_connections, transaction

from sift import configuration, params
from sift.configuration import (
    FIELD_TYPES,
    AddedField,
    FieldSettings,
    IndexSettings,
    ProfileSettings,
)
from sift.exceptions import ConfigurationError
from sift.query.profiles import Matching, Searched
from sift.schema.fields import Field, ListField, TextField, VectorField
from sift.schema.grouping import Grouping
from sift.schema.objects import ElementsField
from sift.text.analysis import PRESETS

if TYPE_CHECKING:
    from sift.schema.index import Index

VERSION_KEY = "sift:configuration:version"
CHECK_INTERVAL = 1.0
"""Seconds between checks of the version key."""
OVERRIDABLE = (
    "searchable",
    "filterable",
    "facetable",
    "sortable",
    "boost",
    "language",
    "label",
)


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


class Loader:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._loaded: Loaded | None = None
        self._version: Any = None
        self._checked_at = 0.0

    def invalidate(self) -> None:
        cache.set(VERSION_KEY, time.time_ns(), None)
        self._loaded = None

    def get(self) -> Loaded:
        now = time.monotonic()
        if self._loaded is not None and now - self._checked_at < CHECK_INTERVAL:
            return self._loaded
        version = cache.get(VERSION_KEY)
        with self._lock:
            if self._loaded is None or version != self._version:
                loaded = load_safely()
                if loaded is None:
                    # No database yet (before migrations, at import time):
                    # the code's settings, and another try next time.
                    return Loaded()
                self._loaded = loaded
                self._version = version
            self._checked_at = now
            return self._loaded


loader = Loader()


def load_safely() -> Loaded | None:
    """``load()``, or ``None`` when the database can't be read now.

    Fields are looked up everywhere, also inside event loops, where Django
    refuses database access; there the rows are read in a worker thread.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        in_loop = False
    else:
        in_loop = True
    try:
        if in_loop:
            with ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(_load_closing).result()
        return load()
    except (DatabaseError, RuntimeError, SynchronousOnlyOperation):
        # RuntimeError: e.g. test runners that block database access.
        return None


def _load_closing() -> Loaded:
    try:
        return load()
    finally:
        close_old_connections()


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
        normalizer=tuple(row.normalizer or ()),
    )


def load() -> Loaded:
    from django_sift.models import (
        Analyzer,
        FieldConfig,
        FormPicking,
        FormRule,
        FormSetting,
        SearchProfile,
        ValueLook,
        ValueLookSource,
    )

    loaded = Loaded()
    fields: dict[str, dict[str, FieldSettings]] = {}
    # Built-in names are reserved, so these never clash with yours.
    analyzers: dict[str, Any] = dict(PRESETS)
    for analyzer in Analyzer.objects.prefetch_related("steps"):
        analyzers[analyzer.name] = analyzer.to_spec()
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
        loaded.sources.setdefault((row.index_name, row.field_name), []).append(
            row.source
        )
    for look in ValueLook.objects.all():
        loaded.looks.setdefault((look.index_name, look.field_name), {}).setdefault(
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
        )
    for name in {*fields, *added, *profiles}:
        loaded.settings[name] = IndexSettings(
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
    A partition (``sift.schema.partitions``) has its index's settings."""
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
    """The admin's looks for a field, as ``sift.display.looks`` looks; kinds no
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


def can_have_buckets(declared: Field[Any]) -> bool:
    """Number and date fields that hold one value: ranges need an order."""
    return declared.type_name in params.RANGED_TYPES and not isinstance(
        declared, ListField
    )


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


@dataclass(frozen=True)
class Notice:
    """Something about an index's configuration that needs a look."""

    kind: str
    """``removed`` (setting for a field the code no longer has), ``changed``
    (the code changed under an override), or ``broken`` (an added field that
    no longer fits)."""
    subject: str
    message: str


def notices(index: type["Index"]) -> list[Notice]:
    """Where the admin's configuration and the code have drifted apart."""
    from django_sift.models import FieldConfig

    found = []
    rows = list(
        FieldConfig.objects.filter(index_name=index._meta.name).select_related(
            "analyzer"
        )
    )
    for row in rows:
        if row.origin != FieldConfig.Origin.CODE:
            continue
        declared = index._fields.get(row.name)
        if declared is None:
            found.append(
                Notice(
                    "removed",
                    row.name,
                    "The code no longer has this field; its settings do nothing.",
                )
            )
            continue
        now = code_defaults(declared)
        for setting in OVERRIDABLE:
            mine = getattr(row, setting)
            if mine in (None, ""):
                continue  # not overridden: the code's new value applies
            before = (row.code_defaults or {}).get(setting)
            if setting in (row.code_defaults or {}) and before != now[setting]:
                found.append(
                    Notice(
                        "changed",
                        row.name,
                        f"The code changed {setting} from {before!r} to "
                        f"{now[setting]!r}; this setting still says {mine!r}.",
                    )
                )
    added = [
        row for row in rows if row.origin != FieldConfig.Origin.CODE and row.enabled
    ]
    attributes = {row.name for row in added if not row.variant_of}
    for row in added:
        problem = added_problem(index, added_field(row), attributes)
        if problem:
            found.append(
                Notice("broken", row.name, f"Left out of the index: {problem}.")
            )
    return found


def record_applied(
    index: type["Index"], alias: str, *, first_only: bool = False
) -> None:
    """Remember the configuration documents on ``alias`` were just built with.

    ``first_only`` (after a setup, which doesn't rebuild documents) records
    a starting point only where nothing was recorded yet.
    """
    from django_sift.models import AppliedSchema

    if first_only:
        AppliedSchema.objects.get_or_create(
            index_name=index._meta.name,
            backend=alias,
            defaults={"signature": configuration.schema_signature(index)},
        )
        return
    AppliedSchema.objects.update_or_create(
        index_name=index._meta.name,
        backend=alias,
        defaults={"signature": configuration.schema_signature(index)},
    )


def applied_signatures(
    index_names: Collection[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """What the documents of each (index, backend) were built with, for
    many indexes in one query."""
    from django_sift.models import AppliedSchema

    return {
        (row.index_name, row.backend): row.signature
        for row in AppliedSchema.objects.filter(index_name__in=index_names)
    }


def pending_by_backend(
    index: type["Index"],
    applied: Mapping[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """``pending_changes()`` for each of the index's backends, from
    ``applied_signatures()`` when given (a page about many indexes reads
    them all at once), else in one query."""
    name = index._meta.name
    if applied is None:
        applied = applied_signatures([name])
    now: dict[str, Any] | None = None
    found = {}
    for alias in index._meta.backends:
        before = applied.get((name, alias))
        if before is None:
            found[alias] = []
            continue
        if now is None:
            now = configuration.schema_signature(index)
        found[alias] = _differences(before, now)
    return found


def pending_changes(index: type["Index"], alias: str) -> list[str]:
    """How the configuration differs from what ``alias``'s documents were
    built with: what a rebuild would apply. Empty when they match, or when
    nothing was recorded yet."""
    name = index._meta.name
    before = applied_signatures([name]).get((name, alias))
    if before is None:
        return []
    return _differences(before, configuration.schema_signature(index))


def _differences(before: dict[str, Any], now: dict[str, Any]) -> list[str]:
    changes = [f"{name}: added" for name in now if name not in before]
    changes += [f"{name}: removed" for name in before if name not in now]
    for name in now:
        if name not in before:
            continue
        # Key by key: a key newer than the stored signature (missing there,
        # None now) is no change, so new signature keys need no rebuild.
        keys = {*before[name], *now[name]}
        changed = sorted(
            key for key in keys if before[name].get(key) != now[name].get(key)
        )
        if changed:
            changes.append(f"{name}: {', '.join(changed)} changed")
    return changes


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
    # After commit, so no process reloads the old rows under the new version.
    transaction.on_commit(loader.invalidate)
