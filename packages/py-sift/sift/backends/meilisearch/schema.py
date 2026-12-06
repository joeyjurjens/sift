"""An index as Meilisearch settings, and documents as Meilisearch stores them."""

import re
from typing import TYPE_CHECKING

from sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW, element, numbers
from sift.backends.meilisearch.values import (
    GEO_FIELD,
    GEOJSON_FIELD,
    ID_FIELD,
    Json,
    attribute,
    geo_field,
)
from sift.schema.fields import VectorField
from sift.schema.index import Document
from sift.text import languages

if TYPE_CHECKING:
    from sift.schema.index import Index

_VALID_ID = re.compile(r"^[A-Za-z0-9_-]{1,511}$")

DEFAULT_EMBEDDER: Json = {"source": "huggingFace", "model": "BAAI/bge-small-en-v1.5"}
"""What ``options={"meilisearch": {"embedder": True}}`` uses: a small local
model Meilisearch downloads and runs itself, with no API key."""


def text_attribute(name: str) -> str:
    """The attribute holding the text Meilisearch embeds for vector field ``name``."""
    return f"sift_text_{name}"


def embedder(name: str) -> str:
    """The Meilisearch embedder of vector field ``name``."""
    return f"sift_{name}"


def engine_embedder(declared: VectorField) -> Json | None:
    """The field's Meilisearch embedder settings, if Meilisearch embeds it."""
    configured = declared.options.get("meilisearch", {}).get("embedder")
    if not configured:
        return None
    settings = dict(DEFAULT_EMBEDDER if configured is True else configured)
    settings.setdefault(
        "documentTemplate", f"{{{{doc.{text_attribute(declared.name)}}}}}"
    )
    return settings


def vectors_of(index: type["Index"]) -> dict[str, VectorField]:
    return {
        name: declared
        for name, declared in index.get_fields().items()
        if isinstance(declared, VectorField)
    }


def engine_embedded(index: type["Index"]) -> frozenset[str]:
    return frozenset(
        name
        for name, declared in vectors_of(index).items()
        if engine_embedder(declared) is not None
    )


def settings_for(index: type["Index"], ranking_rules: list[str]) -> Json:
    fields = index.get_fields()
    # Meilisearch ranks matches in earlier attributes higher; a stable sort
    # keeps declaration order among equal boosts.
    searchable = sorted(index.searchable_fields(), key=lambda boost: -boost.boost)
    filterable = {ID_FIELD}
    sortable = {ID_FIELD}
    for name, declared in fields.items():
        if declared.filterable or declared.facetable:
            filterable.add(name)
            filterable.add(attribute(index, name))
        if declared.sortable:
            sortable.add(attribute(index, name))
    geo = geo_field(index)
    if geo is not None and fields[geo].filterable:
        filterable.add(GEO_FIELD)
        filterable.add(GEOJSON_FIELD)
        sortable.add(GEO_FIELD)  # sorting by distance
    settings: Json = {
        "searchableAttributes": [boost.field for boost in searchable] or ["*"],
        "filterableAttributes": sorted(filterable),
        "sortableAttributes": sorted(sortable),
        "rankingRules": ["sort", *(rule for rule in ranking_rules if rule != "sort")],
    }
    localized = [
        {"attributePatterns": [name], "locales": [language.iso3]}
        for name, declared in fields.items()
        if (language := languages.get(element(declared).language))
    ]
    # Tokenization per language; Meilisearch doesn't stem.
    settings["localizedAttributes"] = localized or None
    vector_fields = vectors_of(index)
    if vector_fields:
        # Vectors come with the documents, unless Meilisearch embeds them.
        settings["embedders"] = {
            embedder(name): engine_embedder(declared)
            or {"source": "userProvided", "dimensions": declared.dims}
            for name, declared in vector_fields.items()
        }
    return settings


def to_meili(index: type["Index"], doc: Document) -> Json:
    if not _VALID_ID.match(doc.id):
        raise ValueError(
            f"Meilisearch ids may only contain a-z, A-Z, 0-9, - and _ (up to 511 "
            f"characters); {doc.id!r} doesn't. Override get_document_id()."
        )
    body = {**index.to_json(doc.data), ID_FIELD: doc.id}
    for name, declared in index.get_fields().items():
        if element(declared).type_name in NUMERIC_SHADOW:
            body[NUMBER_PREFIX + name] = numbers(declared, doc.data.get(name))
    geo = geo_field(index)
    if geo is not None:
        point = doc.data.get(geo)
        body[GEO_FIELD] = (
            None if point is None else {"lat": point.lat, "lng": point.lon}
        )
        if point is not None:
            # Polygon filters (_geoPolygon) read GeoJSON, not _geo; unlike
            # _geo it can't be null, so documents without a point omit it.
            body[GEOJSON_FIELD] = {
                "type": "Point",
                "coordinates": [point.lon, point.lat],
            }
    vector_fields = vectors_of(index)
    if vector_fields:
        embedded = engine_embedded(index)
        vectors: Json = {}
        for name in vector_fields:
            value = doc.data.get(name)
            if name not in embedded:
                vectors[embedder(name)] = None if value is None else list(value)
                continue
            # The engine's vectors stay in Meilisearch; the document keeps no copy.
            body.pop(name, None)
            if isinstance(value, str):
                # Meilisearch embeds this text, through the documentTemplate.
                body[text_attribute(name)] = value
            elif value is not None:
                # A vector from the application: kept, not re-embedded.
                vectors[embedder(name)] = {
                    "embeddings": list(value),
                    "regenerate": False,
                }
        if vectors:
            body["_vectors"] = vectors
    return body
