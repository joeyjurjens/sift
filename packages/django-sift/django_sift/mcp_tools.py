"""django-sift's MCP tools, served by django-mcp-tools: an assistant can
look at the indexes and their documents, try analyzers and searches, and
change the configuration the admin edits.

Each tool needs the permission its admin page does, so a user's MCP access
matches their admin access. Changes are written to the same rows as the
admin's, through the same code, so they show up there and can be undone
there.
"""

import functools
from collections.abc import Callable
from typing import Any, Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from django_mcp_tools import add_instructions, current_user, tool
from django_sift import changes, configuration, managed_forms, widgets
from django_sift.admin import value_groups
from django_sift.admin.sandbox import Sandbox
from django_sift.console import access
from django_sift.looks import KINDS
from django_sift.models import Analyzer, FieldConfig
from sift.analysis import FILTERS, PRESETS, TOKENIZERS
from sift.analysis import Analyzer as Spec
from sift.attributes import sample
from sift.backends.features import Feature
from sift.backends.handler import backends
from sift.fields import ListField, TextField
from sift.index import Index
from sift.registry import registry

INSTRUCTIONS = """\
The sift_ tools configure search in a Django project that uses django-sift.

Indexes are defined in code; the project's admin can override their fields
(labels, which are searchable, filterable, facetable or sortable, boosts,
languages, analyzers) and add fields read from attribute sources. These tools
read and write that same configuration.

A good way to work:
1. sift_list_indexes, then sift_describe_index to see fields and what is pending.
   sift_list_values shows a keyword field's raw values, to group them.
   sift_set_value_looks gives values labels, colours and images, e.g. a colour per colour group.
   sift_list_forms shows the search forms visitors use, and their entries.
2. sift_sample_attributes to see what the documents hold beyond the code's fields.
3. Before changing how text matches, use sift_try_analyzer with real text from the
   documents and the searches people would type, comparing analyzers. Built-in
   analyzers (sift_list_analyzers) can be used as they are; sift_save_analyzer only for
   different steps.
4. sift_search to check results before and after.
Changes to analyzers, languages and added fields need a rebuild before the
engine uses them; sift_describe_index lists them as pending. Labels, facets and
form order apply at once.
"""

VIEW = "django_sift.view_indexjob"
SANDBOX = "django_sift.use_sandbox"
EDIT_FIELDS = access.EDIT_FIELDS
EDIT_ANALYZERS = ("django_sift.add_analyzer", "django_sift.change_analyzer")
EDIT_PROFILES = (
    "django_sift.add_searchprofile",
    "django_sift.change_searchprofile",
    "django_sift.delete_searchprofile",
)
EDIT_FORMS = (
    "django_sift.add_formsetting",
    "django_sift.change_formsetting",
    "django_sift.delete_formsetting",
)
EDIT_RULES = (
    "django_sift.add_formrule",
    "django_sift.change_formrule",
    "django_sift.delete_formrule",
)
RUN = "django_sift.add_indexjob"

Tri = Literal["yes", "no", "default"]

# "from" is a keyword, hence the functional form.
BucketSpec = TypedDict(
    "BucketSpec",
    {"label": str, "from": int | float | str | None, "to": int | float | str | None},
    total=False,
)


class GroupSpec(TypedDict, total=False):
    label: str
    values: list[str]
    contains: list[str]


class RuleSpec(TypedDict, total=False):
    when: str
    equals: str
    entry: str
    show: Literal["show", "hide", ""]
    position: int | None
    label: str
    facet_size: int | None


class ProfileFieldSpec(TypedDict, total=False):
    field: str
    boost: float
    match: Literal["words", "prefix", "fuzzy", "phrase"]


class ValueLook(TypedDict, total=False):
    value: str
    label: str
    colour: str
    image: str


def _reported[F: Callable[..., Any]](fn: F) -> F:
    """Failures reach the assistant as their message, so it can fix the
    call, instead of the SDK's bare "Error executing tool"."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001 - the message is the point
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper  # ty: ignore[invalid-explicit-return]


def _index(name: str) -> type[Index]:
    if name not in registry:
        known = ", ".join(index._meta.name for index in registry)
        raise ToolError(f"No index {name!r}. Indexes: {known}.")
    return registry.get(name)


def _backend(
    index: type[Index] | None, alias: str | None, feature: Feature | None = None
) -> str:
    choices = list(index._meta.backends) if index is not None else list(backends)
    if feature is not None:
        supporting = backends.supporting(feature)
        choices = [choice for choice in choices if choice in supporting]
    if alias is None:
        if not choices:
            needs = (
                f" ({feature.name.lower().replace('_', ' ')})"
                if feature is not None
                else ""
            )
            raise ToolError(
                f"None of the backends ({', '.join(backends)}) can do this{needs}. "
                "Trying analyzers needs Elasticsearch, OpenSearch or Solr."
                if feature is Feature.ANALYZERS
                else f"None of the backends ({', '.join(backends)}) can do this{needs}."
            )
        return choices[0]
    if alias not in choices:
        raise ToolError(
            f"Backend {alias!r} can't do this. Backends: {', '.join(choices)}."
        )
    return alias


def _field_info(
    index: type[Index], name: str, declared: Any, origin: str
) -> dict[str, Any]:
    inner = declared.inner if isinstance(declared, ListField) else declared
    info: dict[str, Any] = {
        "name": name,
        "type": inner.type_name + ("[]" if isinstance(declared, ListField) else ""),
        "label": declared.label,
        "origin": origin,
        **{flag: getattr(declared, flag) for flag in changes.FLAGS},
    }
    if isinstance(inner, TextField):
        info["boost"] = inner.boost
        info["language"] = inner.language
        info["analyzer"] = inner.analyzer.name if inner.analyzer else None
    grouped = index.get_fields().get(f"{name}_grouped")
    if grouped is not None and grouped.grouped_from == name:
        info["groups"] = grouped.grouping.to_json()
    return info


def _analyzer_info(analyzer: Spec, **extra: Any) -> dict[str, Any]:
    return {
        "name": analyzer.name,
        "label": analyzer.label,
        "tokenizer": analyzer.tokenizer.kind,
        "steps": [{"kind": step.kind, **step.options} for step in analyzer.filters],
        **extra,
    }


def list_indexes() -> list[dict[str, Any]]:
    """Every search index: its fields, backends and their document counts,
    and configuration changes waiting for a rebuild."""
    found = []
    for index in registry:
        statuses = []
        for alias in index._meta.backends:
            try:
                documents: int | str = sum(
                    stored.search().using(alias).page(1, size=1).execute().total
                    for stored in index.partitions()
                )
            except Exception as exc:  # noqa: BLE001 - reported per backend
                documents = f"unavailable: {type(exc).__name__}: {exc}"
            statuses.append(
                {
                    "backend": alias,
                    "documents": documents,
                    "pending": configuration.pending_changes(index, alias),
                }
            )
        found.append(
            {
                "name": index._meta.name,
                "fields": list(index.get_fields()),
                "attribute_sources": list(index._attributes),
                "backends": statuses,
            }
        )
    return found


def describe_index(index: str) -> dict[str, Any]:
    """One index's effective fields (code, admin-configured or added), where
    each comes from, and any drift between the admin's settings and the code."""
    found = _index(index)
    name = found._meta.name
    rows = FieldConfig.objects.filter(index_name=name)
    added = {row.name for row in rows if row.added}
    configured = {row.name for row in rows if not row.added}
    fields = []
    for field_name, declared in found.get_fields().items():
        origin = (
            "grouped"
            if declared.grouped_from
            else f"variant of {declared.variant_of}"
            if declared.variant_of
            else "added"
            if field_name in added
            else "configured"
            if field_name in configured
            else "code"
        )
        fields.append(_field_info(found, field_name, declared, origin))
    return {
        "name": name,
        "fields": fields,
        "attribute_sources": list(found._attributes),
        "partitions": list(found._meta.partitions.all())
        if found._meta.partitions is not None
        else [],
        "pending": {
            alias: configuration.pending_changes(found, alias)
            for alias in found._meta.backends
        },
        "notices": [
            {"kind": notice.kind, "field": notice.subject, "message": notice.message}
            for notice in configuration.notices(found)
        ],
    }


def sample_attributes(index: str, limit: int = 100) -> dict[str, Any]:
    """The keys the index's attribute sources find on its first ``limit``
    documents, most common first, with examples, a guessed type, and the
    field already reading each, if any. Use sift_add_field to index one."""
    found = _index(index)
    used = {
        (row.source, row.key): row.name
        for row in FieldConfig.objects.filter(index_name=found._meta.name).exclude(
            origin=FieldConfig.Origin.CODE
        )
    }
    result: dict[str, Any] = {}
    for source_name, source in found._attributes.items():
        result[source_name] = [
            {
                "key": entry.key,
                "count": entry.count,
                "examples": list(entry.examples),
                "type": entry.type,
                "many": entry.many,
                "field": used.get((source_name, entry.key)),
            }
            for entry in sample(source, found.get_documents(), limit=min(limit, 1000))
        ]
    return result


def list_analyzers() -> dict[str, Any]:
    """Analyzers decide how text becomes the tokens searches compare. Lists
    the tokenizers and steps they're built from, with what each does, the
    built-in analyzers (usable as they are) and the project's own."""
    return {
        "tokenizers": {
            name: {
                "label": kind.label,
                "explanation": kind.explanation,
                "example": kind.example,
            }
            for name, kind in TOKENIZERS.items()
        },
        "steps": {
            name: {
                "label": kind.label,
                "explanation": kind.explanation,
                "example": kind.example,
                "options": [option.name for option in kind.options],
                "stored_text_only": kind.index_only,
            }
            for name, kind in FILTERS.items()
        },
        "built_in": [
            _analyzer_info(
                preset,
                good_for=preset.good_for,
                example={"stored": preset.example[0], "search": preset.example[1]},
            )
            for preset in PRESETS.values()
        ],
        "yours": [
            _analyzer_info(analyzer.to_spec(), description=analyzer.description)
            for analyzer in Analyzer.objects.prefetch_related("steps")
        ],
        "backends_that_can_try": backends.supporting(Feature.ANALYZERS),
    }


def try_analyzer(
    text: str,
    query: str = "",
    analyzer: str | None = None,
    tokenizer: str = "standard",
    steps: list[dict[str, Any]] | None = None,
    backend: str | None = None,
) -> dict[str, Any]:
    """Run text as stored, and optionally a search, through an analyzer on a
    real engine, showing the tokens after every step and whether the search
    finds the text. Name an analyzer (built-in or yours), or give
    ``tokenizer`` and ``steps`` (e.g. [{"kind": "lowercase"}, {"kind":
    "stemmer", "language": "en"}]) to try one without saving it."""
    if analyzer:
        spec = PRESETS.get(analyzer)
        if spec is None:
            mine = Analyzer.objects.filter(name=analyzer).first()
            if mine is None:
                raise ToolError(f"No analyzer {analyzer!r}; see sift_list_analyzers.")
            spec = mine.to_spec()
    else:
        spec = changes.analyzer_spec(tokenizer, steps or [])
    alias = _backend(None, backend, Feature.ANALYZERS)
    stored = backends[alias].explain(spec, text[:2000])
    searched = (
        backends[alias].explain(spec, query[:2000], searching=True) if query else []
    )
    result: dict[str, Any] = {
        "backend": alias,
        "analyzer": _analyzer_info(spec),
        "stored": [
            {"step": stage.label, "tokens": list(stage.tokens)} for stage in stored
        ],
    }
    if query:
        kept = set(stored[-1].tokens) if stored else set()
        wanted = searched[-1].tokens if searched else ()
        result["searched"] = [
            {"step": stage.label, "tokens": list(stage.tokens)} for stage in searched
        ]
        result["finds_text"] = bool(wanted) and set(wanted) <= kept
        result["missing_tokens"] = [token for token in wanted if token not in kept]
    return result


def search(
    index: str,
    q: str = "",
    params: dict[str, str | list[str]] | None = None,
    filters: list[str] | None = None,
    backend: str | None = None,
    size: int = 10,
) -> dict[str, Any]:
    """Search like the admin's "Try a search": ``q`` is the text, ``params``
    the search form's fields (facet values, ``<field>_min``/``_max`` ranges,
    ``sort``), ``filters`` lines like ``price__range=10,50`` or
    ``category__in=a,b``. Returns hits with their documents and the facets."""
    from django.http import QueryDict

    found = _index(index)
    alias = _backend(found, backend)
    data = QueryDict(mutable=True)
    data["f-q"] = q
    for key, value in (params or {}).items():
        data.setlist(f"f-{key}", value if isinstance(value, list) else [value])
    data["filters"] = "\n".join(filters or [])
    data["size"] = str(size)
    sandbox = Sandbox.for_request(found, data, alias)
    if not sandbox.form.is_valid():
        raise ToolError(f"Invalid search: {sandbox.form.errors.as_text()}")
    sandbox.run()
    if sandbox.error:
        raise ToolError(sandbox.error)
    assert sandbox.results is not None
    return {
        "backend": alias,
        "milliseconds": round(sandbox.milliseconds or 0, 1),
        **sandbox.results.to_json(),
    }


def list_values(
    index: str, field: str, groups: list[GroupSpec] | None = None
) -> dict[str, Any]:
    """A keyword field's raw values with their document counts, and the
    group each lands in: the current groups, or ``groups`` to try some
    without saving. Also the facet the groups make. Use it before
    grouping values with sift_configure_field."""
    found = _index(index)
    declared = found.get_fields().get(field)
    if declared is None or not changes.can_have_groups(declared):
        raise ToolError(f"{field} isn't a keyword field of {index}.")
    if groups is None:
        grouped = found.get_fields().get(f"{field}_grouped")
        current = grouped.grouping.to_json() if grouped is not None else []
    else:
        current = changes.checked_groups(found, declared, [dict(g) for g in groups])
    return value_groups.preview(found, field, current, found._meta.backends[0])


def configure_field(
    index: str,
    field: str,
    searchable: Tri | None = None,
    filterable: Tri | None = None,
    facetable: Tri | None = None,
    sortable: Tri | None = None,
    label: str | None = None,
    boost: float | None = None,
    language: str | None = None,
    analyzer: str | None = None,
    groups: list[GroupSpec] | None = None,
) -> dict[str, Any]:
    """Change some of a field's settings, what the index stores and how;
    what isn't given stays. How search forms show the field (order, facet
    size, buckets) is set per form with sift_configure_form. Flags take
    "yes", "no" or "default" (the code's). ``label``, ``language`` and
    ``analyzer`` take "" to go back to the code's; ``analyzer`` is a
    built-in or your own analyzer's name. ``groups`` shows a keyword field's raw values
    as fewer facet values, e.g. [{"label": "Blue", "values": ["navy"],
    "contains": ["blue"]}]: exact values first, then
    whole words a value contains; values in no group stay as they are; []
    removes them. Groups need a rebuild. See sift_list_values for the raw
    values. Returns the field and what now needs a rebuild."""
    found = _index(index)
    values = changes.field_values(found, field)
    for flag, given in (
        ("searchable", searchable),
        ("filterable", filterable),
        ("facetable", facetable),
        ("sortable", sortable),
    ):
        if given is not None:
            setattr(values, flag, None if given == "default" else given == "yes")
    for name, given in (
        ("label", label),
        ("boost", boost),
        ("language", language),
    ):
        if given is not None:
            setattr(values, name, given)
    if analyzer is not None:
        values.analyzer, values.analyzer_preset = changes.resolve_analyzer(analyzer)
    if groups is not None:
        values.groups = [dict(group) for group in groups]
    changes.save_field(found, field, values)
    configuration.loader.invalidate()
    return _changed(found, field)


def set_value_looks(
    index: str,
    field: str,
    values: list[ValueLook] | None = None,
    replace: bool = False,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    """How a field's values look on every search page, per value: a
    ``label`` instead of the stored value, a ``colour`` (#1e40af) for the
    dot beside the value's checkbox, an ``image`` address shown beside it. E.g.
    [{"value": "Blue", "colour": "#2563eb"}, {"value": "True", "label": "In
    stock"}, {"value": "nl", "label": "Dutch", "image": "/static/flags/nl.svg"}].
    A value is a raw value (yes/no fields: "True", "False") or a value
    group's label. Works on word, yes/no and whole-number fields. Applies
    at once, no rebuild. Kinds not given for a value keep what they have
    unless ``replace``; "" clears one. ``sources`` works looks out for
    every value instead, e.g. ["colour_names"] gives "Sky blue" and "Navy"
    their colours; values set by hand keep theirs; [] turns sources off.
    Returns every value's looks and the field's sources."""
    found = _index(index)
    current = configuration.value_looks(found._meta.name, field)
    by_kind: dict[str, dict[str, str]] = {
        kind: {} if replace else dict(current.get(kind, {})) for kind in KINDS
    }
    if sources is not None:
        changes.save_look_sources(found, field, sources)
    for item in values or ():
        given: dict[str, Any] = dict(item)
        value = str(given.get("value", ""))
        for kind in KINDS:
            if kind in given:
                by_kind[kind][value] = str(given[kind])
    for kind, looked in by_kind.items():
        if looked or current.get(kind):
            changes.save_looks(found, field, kind, looked)
    configuration.loader.invalidate()
    now = configuration.value_looks(found._meta.name, field)
    return {
        "field": field,
        "sources": configuration.look_sources(found._meta.name, field),
        "values": [
            {
                "value": value,
                **{kind: now[kind][value] for kind in now if value in now[kind]},
            }
            for value in sorted({v for looked in now.values() for v in looked})
        ],
    }


def _form(index: type[Index], form: str | None) -> managed_forms.ManagedForm:
    managed = managed_forms.forms_for(index)
    found = managed[0] if form is None else managed_forms.get(index, form)
    if found is None:
        keys = ", ".join(item.key for item in managed)
        raise ToolError(
            f"No managed form {form!r} for {index._meta.name}. Forms: {keys}."
        )
    return found


def _entries(managed: managed_forms.ManagedForm) -> list[dict[str, Any]]:
    from django_sift.admin.form_editor import FormEditor

    editor = FormEditor(managed)
    found = []
    for row in editor.rows:
        values = changes.entry_values(managed, row.name)
        found.append(
            {
                "name": row.name,
                "kind": row.kind,
                "origin": row.origin,
                "field": row.source.name if row.source is not None else None,
                "label": values.label or row.code_label,
                "shown": not values.hidden,
                "locked": row.locked,
                "facet_size": values.facet_size,
                "buckets": values.buckets,
                "values": values.values or None,
                "widget": values.widget or None,
                "widget_options": values.widget_options,
                "profile": values.profile or None,
                "profiles": list(managed.index.get_profiles())
                if row.kind == "search"
                else [],
                "widgets": [
                    {
                        "name": w.name,
                        "options": {
                            option: str(form_field.help_text)
                            for option, form_field in (
                                w.options_form.base_fields.items()
                                if getattr(w, "options_form", None)
                                else ()
                            )
                        },
                    }
                    for w in widgets.choices_for(
                        row.source, bucketed=bool(values.buckets)
                    )
                ]
                if row.source is not None
                and (row.kind == "facet" or bool(values.buckets))
                else [],
                "can_have_buckets": row.bucketable,
                "has_value_groups": row.groupable,
            }
        )
    return found


def list_forms(index: str) -> list[dict[str, Any]]:
    """The search forms the admin can adjust for an index, each with its
    entries in order: its default form (generated from the fields; key is
    the index's name), then forms defined in code that are manageable."""
    found = _index(index)
    return [
        {
            "key": managed.key,
            "title": managed.title,
            "default": managed.default,
            "code": f"{managed.form_class.__module__}.{managed.form_class.__qualname__}",
            "entries": _entries(managed),
            "rules": _rules(managed),
            "picking": _picking(managed),
        }
        for managed in managed_forms.forms_for(found)
    ]


def _picking(managed: managed_forms.ManagedForm) -> list[dict[str, Any]]:
    return [
        {
            "field": picking.field,
            "facets": picking.facets,
            "together": picking.together,
            "default": picking.default,
            "chosen": picking.chosen,
        }
        for picking in changes.pickings(managed)
    ]


def set_form_picking(
    index: str, field: str, together: bool | None, form: str | None = None
) -> dict[str, Any]:
    """Whether a search form's facets on the nested ``field`` (e.g.
    "variants") pick within one element. true: ticking "red" and "M" finds
    a red M variant, and each facet counts what the others leave (forms do
    this by default where they have two or more facets on one nested
    field). false: each facet filters on its own, for elements that aren't
    one thing to pick (rooms of a house). null: back to the form's default.
    list_forms shows where it applies. Applies at once, without a rebuild."""
    found = _index(index)
    managed = _form(found, form)
    changes.save_picking(managed, {field: together})
    configuration.loader.invalidate()
    return {"form": managed.key, "picking": _picking(managed)}


def _rules(managed: managed_forms.ManagedForm) -> list[dict[str, Any]]:
    from django_sift.models import FormRule

    return [
        {
            "when": rule.when,
            "equals": rule.equals,
            "entry": rule.name,
            "show": rule.show,
            "position": rule.position,
            "label": rule.label,
            "facet_size": rule.facet_size,
        }
        for rule in FormRule.objects.filter(form=managed.key)
    ]


def set_form_rules(
    index: str, rules: list[RuleSpec], form: str | None = None
) -> dict[str, Any]:
    """Replace a search form's rules: entries adjusted on some pages only.
    Each rule applies when ``when`` (an entry of the form, or a name the
    page's URL gives, e.g. "category" in /c/<category>/) is ``equals`` (the
    stored value, e.g. "shoes"), and changes ``entry``: ``show`` "show" or
    "hide", a ``position`` (entries are 10, 20, …), a ``label``, a
    ``facet_size``. E.g. [{"when": "category", "equals": "shoes", "entry":
    "size", "show": "show", "position": 5}]. Where rules disagree, showing
    wins. [] removes them all. Applies at once, without a rebuild."""
    found = _index(index)
    managed = _form(found, form)
    changes.save_rules(
        managed,
        [
            configuration.FormRuleEntry(
                when=rule.get("when", ""),
                equals=rule.get("equals", ""),
                name=rule.get("entry", ""),
                show=rule.get("show", ""),
                position=rule.get("position"),
                label=rule.get("label", ""),
                facet_size=rule.get("facet_size"),
            )
            for rule in rules
        ],
    )
    configuration.loader.invalidate()
    return {"form": managed.key, "rules": _rules(managed)}


def configure_form(
    index: str,
    entry: str,
    form: str | None = None,
    label: str | None = None,
    shown: bool | None = None,
    position: int | None = None,
    facet_size: int | None = None,
    buckets: list[BucketSpec] | None = None,
    values: Literal["raw", "grouped", "default"] | None = None,
    widget: str | None = None,
    widget_options: dict[str, Any] | None = None,
    profile: str | None = None,
) -> dict[str, Any]:
    """Adjust one entry of a search form (default: the index's default
    form); what isn't given stays. ``label`` "" goes back to the form's.
    ``position`` orders entries, lowest first (the form's own are 10, 20,
    …). ``buckets`` shows a number or date field as named ranges with
    counts instead of min/max inputs, e.g. [{"label": "4★ & up", "from":
    4}, {"label": "Under 50", "to": 50}] ("from" included, "to" not; dates
    as "2026-01-01"); [] removes them. ``values`` picks a keyword facet's
    value groups or each raw value. ``widget`` is how a facet shows:
    "checkboxes", "toggle" (one box for a yes/no field), "dropdown", or "" for the form's.
    ``widget_options`` replaces the widget's options (each widget in the
    entry's ``widgets`` lists its own), e.g. {"visible": 5, "search":
    "always"} for checkboxes; {} goes back to the form's. ``profile`` is the
    search profile a search box reads text with (its entry lists
    ``profiles``); "" goes back to the form's. Applies at once, without a
    rebuild."""
    found = _index(index)
    managed = _form(found, form)
    current = changes.entry_values(managed, entry)
    if label is not None:
        current.label = label
    if shown is not None:
        current.hidden = not shown
    if position is not None:
        current.position = position
    if facet_size is not None:
        current.facet_size = facet_size or None
    if buckets is not None:
        current.buckets = [dict(bucket) for bucket in buckets]
    if values is not None:
        current.values = "" if values == "default" else values
    if widget is not None:
        current.widget = widget
    if widget_options is not None:
        current.widget_options = dict(widget_options)
    if profile is not None:
        current.profile = profile
    changes.save_entry(managed, entry, current)
    configuration.loader.invalidate()
    return {"form": managed.key, "entries": _entries(managed)}


def add_to_form(
    index: str,
    field: str,
    form: str | None = None,
    kind: Literal["facet", "range"] = "facet",
    label: str = "",
) -> dict[str, Any]:
    """Add a facet (or a min/max range) on another index field to a search
    form; the field has to be a facet (or a filterable number or date)."""
    found = _index(index)
    managed = _form(found, form)
    changes.add_entry(managed, field=field, kind=kind, label=label)
    configuration.loader.invalidate()
    return {"form": managed.key, "entries": _entries(managed)}


def remove_from_form(index: str, entry: str, form: str | None = None) -> dict[str, Any]:
    """Remove an entry added to a search form, or reset one of the form's
    own to what its code says."""
    found = _index(index)
    managed = _form(found, form)
    changes.remove_entry(managed, entry)
    configuration.loader.invalidate()
    return {"form": managed.key, "entries": _entries(managed)}


def add_field(
    index: str,
    source: str,
    key: str,
    name: str,
    type: Literal["keyword", "text", "integer", "float", "boolean", "date"],
    many: bool = False,
    label: str = "",
) -> dict[str, Any]:
    """Index an attribute (see sift_sample_attributes) as a field of its own:
    facetable and filterable, or searchable for text. Needs a rebuild."""
    found = _index(index)
    changes.add_field(
        found, source=source, key=key, name=name, type=type, many=many, label=label
    )
    configuration.loader.invalidate()
    return _changed(found, name)


def add_variant(
    index: str,
    field: str,
    recipe: Literal["exact", "typing", "names", "codes", "words", "language"],
    name: str = "",
    language: str = "",
) -> dict[str, Any]:
    """Store a field's value another way, as a variant: "exact" (whole value,
    for exact filters and A–Z sorting), "typing" (as you type), "names"
    (accents and case don't matter), "codes" (SKUs however typed), "words"
    (a keyword's words searched as text), or "language" (another language's
    stemming; give ``language``). ``name`` defaults to the field's name plus
    the recipe's. Then let a search read it with sift_configure_profile.
    Needs a rebuild."""
    found = _index(index)
    made = changes.add_variant(found, field, recipe, name=name, language=language)
    configuration.loader.invalidate()
    return _changed(found, made.name)


def remove_added_field(index: str, name: str) -> dict[str, Any]:
    """Remove a field added from attributes or a variant added here (code
    fields can't be removed)."""
    found = _index(index)
    changes.remove_added_field(found, name)
    configuration.loader.invalidate()
    return {"removed": name, "pending": _pending(found)}


def save_analyzer(
    name: str,
    steps: list[dict[str, Any]],
    tokenizer: str = "standard",
    label: str = "",
    description: str = "",
) -> dict[str, Any]:
    """Create or replace an analyzer of your own. Try it first with
    sift_try_analyzer. Steps are dicts like {"kind": "stemmer", "language":
    "en"}; built-in names are reserved. Fields using it need a rebuild when
    its steps change."""
    saved = changes.save_analyzer(
        name, tokenizer=tokenizer, steps=steps, label=label, description=description
    )
    configuration.loader.invalidate()
    return _analyzer_info(saved.to_spec(), description=saved.description)


def run_index_job(
    index: str,
    backend: str,
    action: Literal["setup", "update", "rebuild"],
    partition: str = "",
) -> dict[str, Any]:
    """Set up an index's storage, update every document in place, or rebuild
    it (all documents replaced, swapped in at once where the engine can),
    which applies pending configuration changes. For an index stored once
    per language or customer (its description lists ``partitions``),
    ``partition`` runs it on that one only, e.g. "nl". Runs as a Django task
    when a task backend is configured, otherwise now."""
    from django_sift.jobs import start_job

    found = _index(index)
    alias = _backend(found, backend)
    try:
        job = start_job(found, alias, action, user=current_user(), partition=partition)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return {
        "job": job.pk,
        "status": job.status,
        "documents": job.documents,
        "error": job.error,
        "pending": configuration.pending_changes(found, alias),
    }


def _pending(index: type[Index]) -> dict[str, list[str]]:
    return {
        alias: configuration.pending_changes(index, alias)
        for alias in index._meta.backends
    }


def _changed(index: type[Index], field: str) -> dict[str, Any]:
    declared = index.get_fields().get(field)
    origin = (
        "added"
        if FieldConfig.objects.filter(index_name=index._meta.name, name=field)
        .exclude(origin=FieldConfig.Origin.CODE)
        .exists()
        else "configured"
    )
    return {
        "field": _field_info(index, field, declared, origin)
        if declared is not None
        else None,
        "pending": _pending(index),
    }


def list_profiles(index: str) -> list[dict[str, Any]]:
    """The index's search profiles: what each kind of search reads (fields,
    weights, matching), and whether it's set here or the code's. ``main`` is
    text search, ``autocomplete`` as you type."""
    from django_sift.models import SearchProfile

    found = _index(index)
    saved = set(
        SearchProfile.objects.filter(index_name=found._meta.name).values_list(
            "key", flat=True
        )
    )
    return [
        {
            "key": key,
            "label": profile.label,
            "set_here": key in saved,
            "fields": [
                {"field": e.name, "boost": e.boost, "match": e.match.value}
                for e in profile.entries
            ],
        }
        for key, profile in found.get_profiles().items()
    ]


def configure_profile(
    index: str,
    key: str,
    fields: list[ProfileFieldSpec] | None = None,
    label: str = "",
    description: str = "",
    reset: bool = False,
) -> list[dict[str, Any]]:
    """Set what a kind of search reads: ``fields`` replaces its fields, each
    a searchable field (or variant) with a ``boost`` (weight, above 0) and
    ``match`` ("words", "prefix" as you type, "fuzzy" despite typos,
    "phrase"). A new ``key`` adds a kind of search, which a search box can
    then use (sift_configure_form profile=). ``reset`` forgets the settings
    made here, so the code's applies. Try searches before and after with
    sift_search. Applies at once, without a rebuild."""
    found = _index(index)
    if reset:
        changes.reset_profile(found, key)
    else:
        changes.save_profile(
            found,
            key,
            [
                changes.ProfileEntry(
                    item["field"], item.get("boost", 1.0), item.get("match", "words")
                )
                for item in fields or []
            ],
            label=label,
            description=description,
        )
    configuration.loader.invalidate()
    return list_profiles(index)


add_instructions(INSTRUCTIONS)

for fn, permissions, read_only, destructive in [
    (list_indexes, (VIEW,), True, None),
    (describe_index, (VIEW,), True, None),
    (sample_attributes, (VIEW, SANDBOX), True, None),
    (list_analyzers, (VIEW,), True, None),
    (list_values, (VIEW, SANDBOX), True, None),
    (list_forms, (VIEW,), True, None),
    (list_profiles, (VIEW,), True, None),
    (try_analyzer, (VIEW,), True, None),
    (search, (VIEW, SANDBOX), True, None),
    (configure_field, (VIEW, *EDIT_FIELDS), False, False),
    (add_field, (VIEW, *EDIT_FIELDS), False, False),
    (add_variant, (VIEW, *EDIT_FIELDS), False, False),
    (set_value_looks, (VIEW, *EDIT_FIELDS), False, False),
    (remove_added_field, (VIEW, *EDIT_FIELDS), False, True),
    (save_analyzer, (VIEW, *EDIT_ANALYZERS), False, False),
    (configure_form, (VIEW, *EDIT_FORMS), False, False),
    (add_to_form, (VIEW, *EDIT_FORMS), False, False),
    (remove_from_form, (VIEW, *EDIT_FORMS), False, True),
    (set_form_rules, (VIEW, *EDIT_RULES), False, True),
    (set_form_picking, (VIEW, *EDIT_FORMS), False, False),
    (configure_profile, (VIEW, *EDIT_PROFILES), False, False),
    (run_index_job, (VIEW, RUN), False, True),
]:
    tool(
        name=f"sift_{fn.__name__}",
        permissions=permissions,
        read_only=read_only,
        destructive=destructive,
    )(_reported(fn))
