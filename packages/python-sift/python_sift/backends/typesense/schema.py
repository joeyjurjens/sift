"""An index as a Typesense collection schema, and documents as Typesense stores them."""

from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import analysis
from python_sift.backends.hosted.numbers import (
    NUMBER_PREFIX,
    NUMERIC_SHADOW,
    number,
    numbers,
)
from python_sift.backends.typesense import elements
from python_sift.backends.typesense.values import (
    GEO_PREFIX,
    KEYWORD_SYMBOLS,
    PRESENT_FIELD,
    Json,
)
from python_sift.query.nodes import Similarity
from python_sift.schema.fields import Field, GeoPointField, ListField, VectorField
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.schema.index import Index

_SCHEMA_TYPES = {
    "text": "string",
    "keyword": "string",
    "integer": "int64",
    "float": "float",
    "boolean": "bool",
    # Kept as text, for facets; the numeric twin filters and sorts.
    "date": "string",
    "datetime": "string",
}
VECTOR_DISTANCES = {Similarity.COSINE: "cosine", Similarity.DOT_PRODUCT: "ip"}
ELEMENTS_SUFFIX = "__elements"

DEFAULT_EMBED_MODEL: Json = {"model_name": "ts/all-MiniLM-L12-v2"}
"""What ``options={"typesense": {"embed": True}}`` uses: a built-in model
Typesense downloads and runs itself, with no API key."""


def elements_name(name: str) -> str:
    """Where a nested field's elements are indexed whole, for ``match()``.

    Next to the stored elements and their flat sub-fields, so those keep
    their usual types and shadow fields.
    """
    return f"{name}{ELEMENTS_SUFFIX}"


def text_attribute(name: str) -> str:
    """The field holding the text Typesense embeds for vector field ``name``."""
    return f"sift_text_{name}"


def engine_embed(declared: VectorField) -> Json | None:
    """The field's ``embed`` schema settings, if Typesense embeds it.

    ``True`` uses the built-in default model; a mapping is Typesense's own
    ``model_config`` (e.g. an OpenAI model and key), or a whole ``embed``.
    """
    configured = declared.options.get("typesense", {}).get("embed")
    if not configured:
        return None
    if configured is True:
        configured = {"model_config": DEFAULT_EMBED_MODEL}
    elif "model_config" not in configured:
        configured = {"model_config": dict(configured)}
    return {"from": [text_attribute(declared.name)], **configured}


def engine_embedded(index: type["Index"]) -> frozenset[str]:
    return frozenset(
        name
        for name, declared in index.get_fields().items()
        if isinstance(declared, VectorField) and engine_embed(declared) is not None
    )


def _numeric_type(declared: Field[Any]) -> str:
    return "float" if declared.type_name == "decimal" else "int64"


def schema_fields(index: type["Index"]) -> list[Json]:
    searchable = {boost.field for boost in index.searchable_fields()}
    fields: list[Json] = []
    for name, declared in index.get_fields().items():
        inner = declared.element
        many = isinstance(declared, ListField)
        indexed = name in searchable or declared.filterable or declared.facetable
        if isinstance(declared, VectorField):
            embed = engine_embed(declared)
            if embed is not None:
                # Typesense embeds the text field itself, with its model.
                fields.append(
                    {"name": text_attribute(name), "type": "string", "optional": True}
                )
                fields.append(
                    {"name": name, "type": "float[]", "embed": embed, "optional": True}
                )
                continue
            fields.append(
                {
                    "name": name,
                    "type": "float[]",
                    "num_dim": declared.dims,
                    "vec_dist": VECTOR_DISTANCES.get(declared.similarity, "cosine"),
                    "optional": True,
                }
            )
            continue
        if isinstance(declared, GeoPointField):
            if declared.filterable:
                fields.append(
                    {"name": GEO_PREFIX + name, "type": "geopoint", "optional": True}
                )
            continue
        if inner.type_name in NUMERIC_SHADOW and (
            declared.filterable or declared.sortable or declared.facetable
        ):
            fields.append(
                {
                    "name": NUMBER_PREFIX + name,
                    "type": _numeric_type(inner) + ("[]" if many else ""),
                    "optional": True,
                    # Histograms count ranges of the numbers.
                    "facet": declared.facetable,
                }
            )
        if inner.type_name == "decimal":
            if declared.facetable:
                fields.append(
                    {
                        "name": name,
                        "type": "string[]" if many else "string",
                        "facet": True,
                        "optional": True,
                    }
                )
            continue
        if not (indexed or declared.sortable):
            continue
        spec: Json = {
            "name": name,
            "type": _SCHEMA_TYPES[inner.type_name] + ("[]" if many else ""),
            "optional": True,
            "facet": declared.facetable,
        }
        if declared.sortable and inner.type_name in ("text", "keyword") and not many:
            spec["sort"] = True
        if inner.type_name == "keyword":
            spec["symbols_to_index"] = KEYWORD_SYMBOLS
        if inner.type_name == "text" and inner.language:
            # Tokenized and stemmed (Snowball) in the field's language.
            spec.update(locale=inner.language, stem=True)
        # Per-field Typesense settings, e.g. {"locale": "nl", "stem": True}.
        spec.update(declared.options.get("typesense", {}))
        fields.append(spec)
    fields.append({"name": PRESENT_FIELD, "type": "string[]", "optional": True})
    for name in analysis.fields(index):
        fields.append(
            {"name": analysis.attribute(name), "type": "string[]", "optional": True}
        )
    for path, combined in elements.combined(index).items():
        name = elements.attribute(path, combined)
        fields.append({"name": name, "type": "string[]", "optional": True})
    for name, nested in index.nested_fields().items():
        fields.append(
            {"name": elements_name(name), "type": "object[]", "optional": True}
        )
        for attr, leaf in nested.leaves.items():
            if not leaf.filterable:
                continue
            inner = leaf.element
            kind = (
                _numeric_type(inner)
                if inner.type_name in NUMERIC_SHADOW
                else _SCHEMA_TYPES[inner.type_name]
            )
            element: Json = {
                "name": f"{elements_name(name)}.{attr}",
                "type": kind + "[]",
                "optional": True,
            }
            if inner.type_name == "keyword":
                element["symbols_to_index"] = KEYWORD_SYMBOLS
            fields.append(element)
    return fields


def _element_value(declared: Field[Any], value: Any) -> Any:
    inner = declared.element
    if value is None:
        return None
    if inner.type_name in NUMERIC_SHADOW:
        return number(inner, value)
    return inner.to_json(value)


def to_typesense(index: type["Index"], doc: Document) -> Json:
    body = {**index.to_json(doc.data), "id": doc.id}
    body.update(analysis.attributes(index, doc))
    for name in engine_embedded(index):
        value = body.get(name)
        if isinstance(value, str):
            # Typesense embeds this text into the vector field.
            body[text_attribute(name)] = body.pop(name)
    present = []
    for name, declared in index.get_fields().items():
        value = doc.data.get(name)
        if value is not None and value != [] and value != "":
            present.append(name)
        if isinstance(declared, GeoPointField):
            if value is not None:
                body[GEO_PREFIX + name] = [value.lat, value.lon]
        elif declared.element.type_name in NUMERIC_SHADOW:
            body[NUMBER_PREFIX + name] = numbers(declared, value)
    body[PRESENT_FIELD] = present
    for path, combined in elements.combined(index).items():
        body[elements.attribute(path, combined)] = list(
            dict.fromkeys(
                key
                for element in doc.data.get(path) or ()
                for key in elements.keys(combined, element)
            )
        )
    for name, nested in index.nested_fields().items():
        body[elements_name(name)] = [
            {
                attr: _element_value(leaf, item.get(attr))
                for attr, leaf in nested.leaves.items()
                if leaf.filterable and item.get(attr) is not None
            }
            for item in doc.data.get(name) or ()
        ]
    # Typesense rejects explicit nulls for optional fields; leave them out.
    return {key: value for key, value in body.items() if value is not None}
