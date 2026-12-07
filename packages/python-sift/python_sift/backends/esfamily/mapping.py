"""How sift indexes become Elasticsearch-family mappings, settings and documents."""

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import variants
from python_sift.backends.esfamily import analysis
from python_sift.exceptions import ConfigurationError
from python_sift.schema.fields import Field, TextField, VectorField
from python_sift.schema.index import Document
from python_sift.schema.objects import ElementsField, nested_parent
from python_sift.text import languages
from python_sift.text.analysis import Analyzer

if TYPE_CHECKING:
    from python_sift.schema.index import Index

type Json = dict[str, Any]
type VectorMapping = Callable[[VectorField, int], Json]
"""A vector field's mapping, given its dimensions; each engine has its own."""

MAX_KEYWORD_CHARACTERS = 8191
"""Keyword values longer than this aren't indexed (``ignore_above``): Lucene
refuses a term over 32766 bytes, which would reject the whole document, and
8191 characters of up to 4 UTF-8 bytes each stay below it. Such values are
kept in the document but can't be filtered, faceted or sorted by."""

_MAPPING_TYPES: dict[str, Json] = {
    "text": {"type": "text"},
    "keyword": {"type": "keyword", "ignore_above": MAX_KEYWORD_CHARACTERS},
    "integer": {"type": "long"},
    "float": {"type": "double"},
    "decimal": {"type": "double"},
    "boolean": {"type": "boolean"},
    "date": {"type": "date"},
    "datetime": {"type": "date"},
    "geo_point": {"type": "geo_point"},
}
ID_FIELD = "sift_id"
ENGINE_OPTIONS = frozenset({"model"})
"""Field option keys that configure the engine's embedding, not the mapping."""


def mapping_for(
    index: type["Index"],
    family: str,
    vector_mapping: VectorMapping,
    dims: Mapping[str, int] | None = None,
) -> Json:
    """The mapping for an index's fields.

    A field's ``options[family]`` (e.g. ``options={"elasticsearch":
    {"analyzer": "dutch"}}``) is merged into its mapping. Analyzers and
    normalizers may be DSL objects (``elasticsearch.dsl.analyzer(...)``);
    the mapping gets their names and ``analysis_for()`` their definitions.
    ``dims`` overrides vector fields' declared dimensions.
    """

    def field_mapping(
        field: Field[Any], name: str = "", *, autocomplete: bool = False
    ) -> Json:
        if isinstance(field, VectorField):
            options = {
                key: value
                for key, value in field.options.get(family, {}).items()
                if key not in ENGINE_OPTIONS
            }
            size = (dims or {}).get(name) or field.dims
            return {**vector_mapping(field, size), **options}
        return _field_mapping(field, family, autocomplete=autocomplete)

    properties: dict[str, Json] = {}
    autocomplete = autocomplete_names(index)
    natives = native_variants(index)
    fields = index.get_fields()
    for name, field in fields.items():
        if nested_parent(field) is not None:
            continue  # mapped inside its nested field, copied to the root
        if name in natives:
            continue  # a multi-field of its source, below
        if isinstance(field, ElementsField):
            properties[name] = {
                "type": "nested",
                # Sub-fields are also indexed on the document itself, so
                # filters and facets on variants.color work without match().
                "include_in_root": True,
                "properties": {
                    attr: field_mapping(leaf)
                    for attr, leaf in field.nested.leaves.items()
                },
            }
            continue
        properties[name] = field_mapping(field, name, autocomplete=name in autocomplete)
    # Variants the engine fills: a multi-field of their source, and an alias
    # under their own name, so searches, filters, sorting, facets and
    # highlights name them as everywhere else.
    for name, source in natives.items():
        properties[source].setdefault("fields", {})[name] = field_mapping(
            fields[name], name
        )
        properties[name] = {"type": "alias", "path": native_path(name, source)}
    # The document id as a sortable keyword: the tiebreak that makes cursor
    # pagination exact (Elasticsearch 9 can't sort on _id).
    properties[ID_FIELD] = {"type": "keyword"}
    return {"dynamic": False, "properties": properties}


def _field_mapping(field: Field[Any], family: str, *, autocomplete: bool) -> Json:
    inner = field.element
    mapping = dict(_MAPPING_TYPES[inner.type_name])
    if autocomplete:
        # A text field plus prefix-friendly shingle subfields.
        mapping = {"type": "search_as_you_type"}
    language = languages.get(getattr(inner, "language", None))
    if mapping.get("type") in ("text", "search_as_you_type"):
        if inner.analyzer is not None:
            # A configured analyzer; searches skip its index-only steps.
            mapping["analyzer"] = analysis.analyzer_name(inner.analyzer)
            mapping["search_analyzer"] = analysis.search_analyzer_name(inner.analyzer)
        elif language is not None:
            # The language's built-in analyzer, unless the options name another.
            mapping["analyzer"] = analysis.language_analyzer(language)
    mapping.update(field.options.get(family, {}))
    return _named(mapping)


def native_variants(index: type["Index"]) -> dict[str, str]:
    """The variants the engine fills (``python_sift.backends.base.variants``), except
    those completed as you type: their ``search_as_you_type`` subfields
    can't be reached through an alias."""
    autocomplete = autocomplete_names(index)
    return {
        name: source
        for name, source in variants.native_variants(index).items()
        if name not in autocomplete and source not in autocomplete
    }


def native_path(name: str, source: str) -> str:
    """Where a natively filled variant lives: a multi-field of its source."""
    return f"{source}.{name}"


def concrete_name(index: type["Index"], name: str) -> str:
    """The field the engine holds for ``name``: a natively filled variant's
    multi-field, for the APIs that don't follow aliases (analyze, the term
    suggester); ``name`` itself otherwise."""
    source = native_variants(index).get(name)
    return native_path(name, source) if source is not None else name


def sources(index: type["Index"], docs: Iterable[Document]) -> list[Json]:
    """Documents' ``_source``. Nested fields' sub-fields are left out:
    Elasticsearch derives them from the elements (``include_in_root``); so
    are variants it fills from their source (``native_variants``)."""
    natives = native_variants(index)
    nested = [
        name
        for name, field in index.get_fields().items()
        if nested_parent(field) is not None
    ]
    found = []
    for doc in docs:
        data = variants.without(index.to_json(doc.data), natives)
        for name in nested:
            del data[name]
        found.append({**data, ID_FIELD: doc.id})
    return found


def _is_analysis(value: Any) -> bool:
    return callable(getattr(value, "get_analysis_definition", None))


def _named(mapping: Json) -> Json:
    """``mapping`` with DSL analysis objects replaced by their names."""
    named: Json = {}
    for key, value in mapping.items():
        if _is_analysis(value):
            named[key] = value.to_dict()
        elif key == "fields" and isinstance(value, dict):
            named[key] = {sub: _named(spec) for sub, spec in value.items()}
        else:
            named[key] = value
    return named


def _analysis_objects(mapping: Json) -> Iterable[Any]:
    for key, value in mapping.items():
        if _is_analysis(value):
            yield value
        elif key == "fields" and isinstance(value, dict):
            for spec in value.values():
                yield from _analysis_objects(spec)


def merge(base: Json, extra: Json) -> Json:
    """``extra`` merged into ``base``, nested objects key by key."""
    merged = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def analysis_for(index: type["Index"], family: str) -> Json:
    """The ``analysis`` settings the fields' DSL analyzers and normalizers need."""
    definitions: Json = {}
    seen: dict[str, Analyzer] = {}
    for field in index.get_fields().values():
        for item in _analysis_objects(dict(field.options.get(family, {}))):
            definitions = merge(definitions, item.get_analysis_definition())
        configured = field.element.analyzer
        if configured is not None:
            other = seen.setdefault(configured.name, configured)
            if other.fingerprint != configured.fingerprint:
                raise ConfigurationError(
                    f"{index._meta.name} uses two different analyzers named "
                    f"{configured.name!r}; engines would know both as "
                    f"{analysis.analyzer_name(configured)!r}. Rename one."
                )
            definitions = merge(definitions, analysis.definition(configured))
    return definitions


def has_vectors(index: type["Index"]) -> bool:
    return any(isinstance(f, VectorField) for f in index.get_fields().values())


def autocomplete_names(index: type["Index"]) -> frozenset[str]:
    return frozenset(
        name
        for name, field in index.get_fields().items()
        if isinstance(field, TextField) and field.autocomplete
    )
