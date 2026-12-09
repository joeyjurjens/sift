"""An index as Meilisearch settings, and documents as Meilisearch stores them."""

from typing import TYPE_CHECKING

from python_sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW, numbers
from python_sift.backends.meilisearch.values import (
    GEO_FIELD,
    GEOJSON_FIELD,
    ID_FIELD,
    KEY_FIELD,
    Json,
    attribute,
    document_key,
    geo_field,
)
from python_sift.query import typos
from python_sift.query.typos import Typos
from python_sift.schema.fields import VectorField
from python_sift.schema.index import Document
from python_sift.text import languages

if TYPE_CHECKING:
    from python_sift.schema.index import Index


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


def _ranked(rules: list[str]) -> list[str]:
    """The server's ranking rules with sort first, so sorted searches keep
    their order exactly. Exactness goes before word position where the
    server has both, so a whole word ranks above words it only starts
    ("train" above "training") wherever it stands in the field, as on the
    other engines."""
    ranked = [rule for rule in rules if rule != "sort"]
    if "wordPosition" in ranked and "exactness" in ranked:
        ranked.remove("exactness")
        ranked.insert(ranked.index("wordPosition"), "exactness")
    return ["sort", *ranked]


def settings_for(index: type["Index"], ranking_rules: list[str]) -> Json:
    fields = index.get_fields()
    # Meilisearch ranks matches in earlier attributes higher; a stable sort
    # keeps declaration order among equal boosts.
    searchable = sorted(index.searchable_fields(), key=lambda boost: -boost.boost)
    filterable = {KEY_FIELD}
    sortable = {KEY_FIELD}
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
        "rankingRules": _ranked(ranking_rules),
    }
    localized = [
        {"attributePatterns": [name], "locales": [language.iso3]}
        for name, declared in fields.items()
        if (language := languages.get(declared.element.language))
    ]
    # Tokenization per language; Meilisearch doesn't stem.
    settings["localizedAttributes"] = localized or None
    settings["typoTolerance"] = typo_tolerance(typos.for_index(index))
    vector_fields = vectors_of(index)
    if vector_fields:
        # Vectors come with the documents, unless Meilisearch embeds them.
        settings["embedders"] = {
            embedder(name): engine_embedder(declared)
            or {"source": "userProvided", "dimensions": declared.dims}
            for name, declared in vector_fields.items()
        }
    return settings


def typo_tolerance(rules: Typos | None) -> Json:
    """Meilisearch's typo settings for ``rules``; its own without them, so
    rules taken away are undone."""
    if rules is None:
        return {
            "enabled": True,
            "minWordSizeForTypos": {"oneTypo": 5, "twoTypos": 9},
            "disableOnWords": [],
            "disableOnNumbers": False,
        }
    return {
        "enabled": True,
        "minWordSizeForTypos": {
            "oneTypo": rules.one_from,
            # Two typos only from a length no word reaches: never.
            "twoTypos": rules.two_from or 255,
        },
        "disableOnWords": sorted(rules.exact),
        "disableOnNumbers": not rules.numbers,
    }


def to_meili(index: type["Index"], doc: Document) -> Json:
    body = {
        **index.to_json(doc.data),
        ID_FIELD: doc.id,
        KEY_FIELD: document_key(doc.id),
    }
    for name, declared in index.get_fields().items():
        if declared.element.type_name in NUMERIC_SHADOW:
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
