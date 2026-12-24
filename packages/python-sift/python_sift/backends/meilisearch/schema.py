"""An index as Meilisearch settings, and documents as Meilisearch stores them."""

from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted import analysis
from python_sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW, numbers
from python_sift.backends.meilisearch.values import (
    ALL_FIELD,
    COUNT_PREFIX,
    COVERED_PREFIX,
    ELEMENTS_PREFIX,
    GEO_FIELD,
    GEOJSON_FIELD,
    ID_FIELD,
    KEY_FIELD,
    Json,
    attribute,
    count_attribute,
    covered,
    covered_attribute,
    document_key,
    geo_field,
    positions_attribute,
)
from python_sift.exceptions import ConfigurationError
from python_sift.query import typos
from python_sift.query.typos import Typos
from python_sift.schema.fields import Field, VectorField
from python_sift.schema.index import Document
from python_sift.schema.popularity import ranking_fields
from python_sift.text import languages

if TYPE_CHECKING:
    from python_sift.schema.index import Index


DEFAULT_EMBEDDER: Json = {"source": "huggingFace", "model": "BAAI/bge-small-en-v1.5"}
"""What ``options={"meilisearch": {"embedder": True}}`` uses: a small local
model Meilisearch downloads and runs itself, with no API key."""


def text_attribute(name: str) -> str:
    """The attribute holding the text Meilisearch embeds for vector field ``name``."""
    return f"sift_text_{name}"


def vector_presence(name: str) -> str:
    # Semantic search fills spare places with documents lacking a vector.
    # A boolean avoids indexing every dimension as a filterable number.
    return f"sift_has_vector_{name}"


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


def matchable(index: type["Index"]) -> dict[str, dict[str, Field[Any]]]:
    """The sub-fields ``match()`` can filter elements by, per nested field
    that has any. Which ones is up to the index's fields, where configuration
    may have changed the flags; the fields returned are as an element holds
    them: one value, where the index's own sub-field lists them all."""
    effective = index.get_fields()
    found = {}
    for path, nested in index.nested_fields().items():
        fields = {
            name: declared
            for name, declared in nested.fields.items()
            if (leaf := effective.get(f"{path}.{name}")) is not None
            and (leaf.filterable or leaf.facetable)
        }
        if fields:
            found[path] = fields
    if found:
        _check_names(index, found)
    return found


def _check_names(index: type["Index"], paths: Iterable[str]) -> None:
    """Raise for a field stored where the elements go: one would overwrite
    the other in every document."""
    taken = {name.partition(".")[0] for name in index.get_fields()}
    for path in paths:
        for prefix in (COUNT_PREFIX, COVERED_PREFIX, ELEMENTS_PREFIX):
            if prefix + path in taken:
                raise ConfigurationError(
                    f"{index._meta.name}: the field {prefix + path!r} has the name "
                    f"Meilisearch needs for the elements of {path!r}; rename it."
                )


def match_attributes(index: type["Index"]) -> set[str]:
    """What ``match()`` filters by. One attribute per sub-field covers every
    position under it, so documents can have any number of elements."""
    found = set()
    for path, fields in matchable(index).items():
        found |= {count_attribute(path), covered_attribute(path)}
        found.update(positions_attribute(path, name) for name in fields)
    return found


def _by_position(
    fields: Mapping[str, Field[Any]], elements: Sequence[Mapping[str, Any]]
) -> Json:
    """Each sub-field's values by their element: ``{"color": {"0": "red"}}``."""
    return {
        name: {
            str(position): numbers(declared, value)
            if declared.element.type_name in NUMERIC_SHADOW
            else declared.to_json(value)
            for position, element in enumerate(elements)
            if (value := element.get(name)) is not None
        }
        for name, declared in fields.items()
    }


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


def _popularity_rules(index: type["Index"]) -> list[str]:
    """Popular documents first among equal matches. As the last rules, in
    every search by relevance: boosts change the score before them."""
    return [f"{attribute(index, field.name)}:desc" for field in ranking_fields(index)]


def ranks_by_field(index: type["Index"], settings: Json) -> bool:
    """Whether the index's ranking rules read fields; ``settings`` are the
    project's own, whose rules replace sift's."""
    rules = settings.get("rankingRules", _popularity_rules(index))
    return any(rule.endswith((":asc", ":desc")) for rule in rules)


def settings_for(index: type["Index"], ranking_rules: list[str]) -> Json:
    fields = index.get_fields()
    # Meilisearch ranks matches in earlier attributes higher; a stable sort
    # keeps declaration order among equal boosts.
    searchable = sorted(index.searchable_fields(), key=lambda boost: -boost.boost)
    filterable = {KEY_FIELD, ALL_FIELD}
    sortable = {KEY_FIELD}
    for name, declared in fields.items():
        if isinstance(declared, VectorField) and declared.null:
            filterable.add(vector_presence(name))
        if (
            declared.filterable
            or declared.facetable
            or (declared.searchable and declared.element.type_name == "keyword")
        ):
            filterable.add(name)
            filterable.add(attribute(index, name))
        if declared.sortable:
            sortable.add(attribute(index, name))
    filterable |= match_attributes(index)
    filterable.update(map(analysis.attribute, analysis.fields(index)))
    geo = geo_field(index)
    if geo is not None and fields[geo].filterable:
        filterable.add(GEO_FIELD)
        filterable.add(GEOJSON_FIELD)
        sortable.add(GEO_FIELD)  # sorting by distance
    settings: Json = {
        "searchableAttributes": [boost.field for boost in searchable] or ["*"],
        "filterableAttributes": sorted(filterable),
        "sortableAttributes": sorted(sortable),
        "rankingRules": [*_ranked(ranking_rules), *_popularity_rules(index)],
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
        **analysis.attributes(index, doc),
        ID_FIELD: doc.id,
        KEY_FIELD: document_key(doc.id),
        ALL_FIELD: True,
    }
    for name, declared in index.get_fields().items():
        if declared.element.type_name in NUMERIC_SHADOW:
            body[NUMBER_PREFIX + name] = numbers(declared, doc.data.get(name))
    for path, element in matchable(index).items():
        elements = doc.data.get(path) or ()
        body[count_attribute(path)] = len(elements)
        body[covered_attribute(path)] = [covered(name) for name in element]
        body[ELEMENTS_PREFIX + path] = _by_position(element, elements)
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
        for name, field in vector_fields.items():
            value = doc.data.get(name)
            if field.null:
                body[vector_presence(name)] = value is not None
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
