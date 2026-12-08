"""Search forms the admin can adjust, on top of their code.

A form opts in::

    class ProductSearchForm(SearchForm):
        brand = FacetField(ProductIndex.brand)
        price = RangeField(ProductIndex.price)

        class Meta:
            index = ProductIndex
            manageable = True
            key = "shop.products"      # stable: settings are stored under it
            locked = ["q"]             # entries the admin can't change

The admin then adjusts its entries (``models.FormSetting``): hides,
relabels, reorders, resizes facets, shows a number field as buckets or a
keyword field's value groups, and adds facets for other index fields. The
code stays the default: what the admin leaves alone follows the code, so
the form's author can keep improving it, and a project subclassing it (in
code, under the same key) keeps the admin's settings.

Every index also has a default form, generated from its fields, under the
index's name: views with an ``index`` and no ``form_class`` use it.
"""

import copy
import dataclasses
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ImproperlyConfigured
from django.utils.datastructures import MultiValueDict

from django_sift import configuration, widgets
from django_sift.forms.fields import BoundsField, FacetField, QueryField, RangeField
from python_sift import configuration as sift_configuration
from python_sift import params
from python_sift.configuration import grouped_name
from python_sift.exceptions import ConfigurationError, FieldError
from python_sift.params import SearchParams
from python_sift.schema.fields import Field, Filterable
from python_sift.schema.index import Index

if TYPE_CHECKING:
    from django_sift.forms.form import SearchForm

_registry: dict[str, type["SearchForm"]] = {}


@dataclass(frozen=True)
class ManagedForm:
    key: str
    title: str
    form_class: type["SearchForm"]
    default: bool = False
    """The index's generated form, rather than one written in code."""

    @property
    def meta(self) -> Any:
        return meta_of(self.form_class)

    @property
    def index(self) -> type[Index]:
        return self.meta.index


def meta_of(form_class: Any) -> Any:
    """A form's ``Meta``: ``index``, and for managed forms ``manageable``,
    ``key``, ``title`` and ``locked``."""
    return getattr(form_class, "Meta", None)


def register(form_class: type["SearchForm"]) -> None:
    """Called for each form class declaring ``Meta.manageable``. A subclass
    inheriting a key replaces its base: it's that form, extended."""
    meta = meta_of(form_class)
    key = getattr(meta, "key", "")
    if not key:
        raise ImproperlyConfigured(
            f"{form_class.__qualname__} is manageable, so it needs Meta.key: a "
            "stable name its admin settings are stored under."
        )
    existing = _registry.get(key)
    if existing is None or issubclass(form_class, existing):
        _registry[key] = form_class
    elif not issubclass(existing, form_class):
        raise ImproperlyConfigured(
            f"Two search forms use the key {key!r}: {existing.__qualname__} and "
            f"{form_class.__qualname__}."
        )


def forms_for(index: type[Index]) -> list[ManagedForm]:
    """The forms the admin can adjust for ``index``: its default form,
    then the manageable forms written for it."""
    found = [
        ManagedForm(index._meta.name, "Standard search page", default_form(index), True)
    ]
    for key, form_class in sorted(_registry.items()):
        if getattr(meta_of(form_class), "index", None) is index:
            title = getattr(meta_of(form_class), "title", "") or form_class.__name__
            found.append(ManagedForm(key, title, form_class))
    return found


def managed_form(index: type[Index], key: str) -> ManagedForm | None:
    """The form under ``key`` the admin can adjust for ``index``, if any."""
    return next((form for form in forms_for(index) if form.key == key), None)


_defaults: dict[type[Index], tuple[str, type["SearchForm"]]] = {}


def default_form(index: type[Index]) -> type["SearchForm"]:
    """The index's generated form: a facet per facetable keyword, boolean or
    text field (its value groups, when it has some), a range per filterable
    number or date field and a sort over the sortable fields, in the
    index's order. Rebuilt when the index's fields change."""
    from django_sift.forms.factories import form_for

    settings = sift_configuration.settings_for(index)
    version = settings.version if settings else ""
    cached = _defaults.get(index)
    if cached is not None and cached[0] == version:
        return cached[1]
    # A translated field is one entry, read in the request's language.
    fields = index.public_fields()
    shown = [name for name, declared in fields.items() if not declared.grouped_from]
    ranged = [name for name in shown if params.can_range(fields[name])]
    definition = SearchParams.for_index(
        index,
        facets=[name for name in shown if name not in ranged],
        ranges=ranged,
        sorts=shown,
    )
    meta = type(
        "Meta",
        (),
        {
            "index": index,
            "key": index._meta.name,
            "manageable": True,
            "generated": True,  # not registered: every index has one
            "grouped_values": True,  # groups are what an admin made them for
        },
    )
    generated = form_for(definition)
    setattr(generated, "Meta", meta)  # noqa: B010 - built at runtime, on purpose
    # Search box first, then the fields in the index's order, then sorting.
    order = ["q", *shown, "sort"]
    generated.base_fields = {
        name: generated.base_fields[name]
        for name in order
        if name in generated.base_fields
    }
    generated.__name__ = f"{index.__name__}DefaultForm"
    _defaults[index] = (version, generated)
    return generated


def index_field_of(field: Any) -> Field[Any] | None:
    """The index field a form field searches, if it has one."""
    return getattr(getattr(field, "param", None), "field", None)


_trying: ContextVar[
    tuple[
        str,
        Mapping[str, Any],
        "tuple[configuration.FormRuleEntry, ...] | None",
        Mapping[str, bool] | None,
    ]
    | None
] = ContextVar("sift_trying_form", default=None)


@contextmanager
def trying(
    key: str,
    entries: Mapping[str, Any],
    rules: "tuple[configuration.FormRuleEntry, ...] | None" = None,
    picking: Mapping[str, bool] | None = None,
) -> Generator[None]:
    """Forms under ``key`` made inside the block use ``entries`` (by entry
    name, ``configuration.FormEntry``), ``rules`` and ``picking`` (the saved
    ones when None) instead of the saved settings: the builder's preview of
    changes not saved yet. Nothing else sees them."""
    token = _trying.set((key, entries, rules, picking))
    try:
        yield
    finally:
        _trying.reset(token)


def picking(form: "SearchForm") -> dict[str, bool]:
    """The admin's say on which nested fields' facets pick within one
    element in ``form`` (``models.FormPicking``), or the builder's unsaved
    one while previewing."""
    key = getattr(meta_of(form), "key", "")
    if not key:
        return {}
    tried = _trying.get()
    if tried is not None and tried[0] == key and tried[3] is not None:
        return dict(tried[3])
    return configuration.form_picking(key)


def adjust(form: "SearchForm") -> None:
    """Apply the admin's settings for ``form``'s key to its fields."""
    meta = meta_of(form)
    key = getattr(meta, "key", "")
    tried = _trying.get()
    if tried is not None and tried[0] == key:
        entries = tried[1]
        rules = tried[2] if tried[2] is not None else configuration.form_rules(key)
    else:
        entries = configuration.form_settings(key)
        rules = configuration.form_rules(key)
    entries = with_rules(entries, rules, form)
    grouped_default = bool(getattr(meta, "grouped_values", False))
    locked = set(getattr(meta, "locked", ()))
    fields = form.index.get_fields()
    placed: dict[str, tuple[int, int, Any]] = {}
    for order, (name, field) in enumerate(form.fields.items()):
        entry = entries.get(name) if name not in locked else None
        if entry is not None and entry.hidden:
            continue
        adjusted = _adjusted(field, name, entry, fields, grouped_default)
        if entry is not None:
            _configure_search_box(adjusted, entry, form.index)
        position = (order + 1) * 10
        if entry is not None and entry.position is not None:
            position = entry.position
        placed[name] = (position, order, adjusted)
    for name, entry in entries.items():
        if name in form.fields or entry.hidden or not entry.field:
            continue
        added = _added(name, entry, fields)
        if added is not None:
            placed[name] = (
                entry.position if entry.position is not None else 10_000,
                10_000,
                added,
            )
    for name, (_, _, field) in placed.items():
        entry = entries.get(name) if name not in locked else None
        if entry is not None and entry.widget:
            _use_widget(field, entry.widget)
        if entry is not None and entry.widget_options:
            _configure_widget(field, entry.widget_options)
    form.fields = {
        name: _displayed(field, form.index._meta.name)
        for name, (_, _, field) in sorted(placed.items(), key=lambda item: item[1][:2])
    }


def picked(form: "SearchForm", name: str) -> tuple[str, ...]:
    """What ``name`` is for ``form``: the page's say (``form.context``,
    e.g. a category page's category) and the values the visitor picked
    in the entry of that name."""
    found: list[str] = []
    given = form.context.get(name)
    if given is not None:
        found += (
            [str(v) for v in given] if isinstance(given, list | tuple) else [str(given)]
        )
    if form.is_bound:
        key = form.add_prefix(name)
        data = form.data
        if isinstance(data, MultiValueDict):
            found += [str(v) for v in data.getlist(key)]
        elif key in data:
            raw = data[key]
            found += (
                [str(v) for v in raw] if isinstance(raw, list | tuple) else [str(raw)]
            )
    return tuple(found)


def with_rules(
    entries: Mapping[str, configuration.FormEntry],
    rules: tuple[configuration.FormRuleEntry, ...],
    form: "SearchForm",
) -> Mapping[str, configuration.FormEntry]:
    """``entries`` as the rules that apply to ``form`` change them. Several
    rules on one entry: showing beats hiding, and the first rule (by value)
    setting a position, label or size wins."""
    if not rules:
        return entries
    values: dict[str, tuple[str, ...]] = {}
    applying = []
    for rule in rules:
        if rule.when not in values:
            values[rule.when] = picked(form, rule.when)
        if rule.equals in values[rule.when]:
            applying.append(rule)
    if not applying:
        return entries
    merged = dict(entries)
    shown = {rule.name for rule in applying if rule.show == "show"}
    set_here: set[tuple[str, str]] = set()
    for rule in applying:
        entry = merged.get(rule.name) or configuration.FormEntry(name=rule.name)
        changes: dict[str, Any] = {}
        if rule.show:
            changes["hidden"] = rule.name not in shown
        for attribute in ("position", "label", "facet_size"):
            value = getattr(rule, attribute)
            if value not in (None, "") and (rule.name, attribute) not in set_here:
                changes[attribute] = value
                set_here.add((rule.name, attribute))
        merged[rule.name] = dataclasses.replace(entry, **changes)
    return merged


def _use_widget(field: Any, name: str) -> None:
    """The admin's widget for a facet, when it still fits the facet (the
    field may have changed since); otherwise the form's own stays."""

    chosen = widgets.WIDGETS.get(name)
    if not isinstance(field, FacetField) or chosen is None:
        return
    if chosen.fits(field.param.field, bucketed=isinstance(field.param, params.Buckets)):
        field.use_widget(name)


def _configure_search_box(
    field: Any, entry: configuration.FormEntry, index: type[Index]
) -> None:
    """The admin's search profile (while the index still has it) and last
    word for a search box; the param is shared, so the field gets its own
    copy."""
    if not isinstance(field, QueryField) or not (entry.profile or entry.last_word):
        return
    field.param = copy.copy(field.param)
    if (
        entry.profile
        and field.param.fields is None
        and entry.profile in index.get_profiles()
    ):
        field.param.profile = entry.profile
    if entry.last_word:
        field.param.prefix_last = entry.last_word == "prefix"


def _configure_widget(field: Any, options: dict[str, Any]) -> None:
    """The admin's options for a facet's widget; those the widget doesn't
    take (it may have changed since) are left out."""

    if isinstance(field, FacetField):
        field.configure_widget(options, strict=False)


def _displayed(field: Any, index_name: str) -> Any:
    """A facet with the admin's looks for its values (labels, colours,
    images) ahead of the code's, so a value set in the admin wins."""

    if not isinstance(field, FacetField) or isinstance(field.param, params.Buckets):
        return field
    source = field.param.field
    stored = configuration.stored_looks(index_name, source.grouped_from or source.name)
    if not stored:
        return field
    # The field is the form's own copy; the param is shared, hence a new one.
    field.param = field.param.with_looks(*stored)
    return field


def _adjusted(
    field: Any,
    name: str,
    entry: configuration.FormEntry | None,
    fields: Mapping[str, Field[Any]],
    grouped_default: bool,
) -> Any:

    if entry is not None and entry.label:
        field.label = entry.label
    source = index_field_of(field)
    if source is None or not isinstance(field, FacetField | BoundsField):
        return field
    effective = fields.get(source.name, source)
    if (
        entry is not None
        and entry.buckets
        and configuration.can_have_buckets(effective)
        # Buckets count values: a field no longer a facet keeps its own entry.
        and effective.facetable
    ):
        try:
            bands = configuration.bands(effective, entry.buckets)
            param = params.Buckets(
                effective, bands, name=name, help=effective.display_label
            )
        except (TypeError, ValueError, ConfigurationError, FieldError):
            return field  # a setting that no longer fits; the admin reports it
        return FacetField(param=param, label=field.label, help_text=field.help_text)
    if not isinstance(field, FacetField) or isinstance(field.param, params.Buckets):
        return field
    param = field.param
    wanted = entry.values if entry is not None and entry.values else ""
    raw_name = effective.grouped_from or effective.name
    grouped = fields.get(grouped_name(raw_name))
    if (wanted == "grouped" or (not wanted and grouped_default)) and isinstance(
        grouped, Filterable
    ):
        param = _facet(param, grouped, name)
    elif (
        wanted == "raw"
        and effective.grouped_from
        and isinstance(raw := fields.get(raw_name), Filterable)
    ):
        param = _facet(param, raw, name)
    if entry is not None and entry.facet_size:
        param = copy.copy(param)
        param.size = entry.facet_size
    if param is field.param:
        return field
    field.param = param  # the field is the form's own copy; the param is shared
    return field


def _facet(original: params.Facet, source: Filterable[Any], name: str) -> params.Facet:
    return params.Facet(
        source,
        multi=original.multi,
        size=original.size,
        max_selected=original.max_selected,
        looks=original.looks,
        name=name,
        help=original.help,
    )


def _added(
    name: str, entry: configuration.FormEntry, fields: Mapping[str, Field[Any]]
) -> Any:
    """A form field for an entry the admin added, or ``None`` when its index
    field no longer fits (the admin page says so)."""

    source = fields.get(entry.field)
    if source is None:
        return None
    label = entry.label or source.display_label
    if entry.kind == "range" and params.can_range(source) and not entry.buckets:
        return RangeField(
            param=params.Range(source, name=name, help=label), label=label
        )
    if entry.buckets and configuration.can_have_buckets(source) and source.facetable:
        try:
            bands = configuration.bands(source, entry.buckets)
        except (TypeError, ValueError):
            return None
        return FacetField(
            param=params.Buckets(source, bands, name=name, help=label), label=label
        )
    if not source.facetable or not isinstance(source, Filterable):
        return None
    grouped = fields.get(grouped_name(source.name))
    if entry.values != "raw" and isinstance(grouped, Filterable):
        param = params.Facet(grouped, name=name, help=label)
    else:
        param = params.Facet(source, name=name, help=label)
    if entry.facet_size:
        param.size = entry.facet_size
    return FacetField(param=param, label=label)
