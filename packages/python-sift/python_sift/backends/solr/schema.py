"""An index as Schema API definitions, and documents as Solr indexes them."""

import json
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import variants
from python_sift.backends.solr import analysis
from python_sift.backends.solr.values import Json, solr_name, solr_value
from python_sift.exceptions import ConfigurationError
from python_sift.query.nodes import Similarity
from python_sift.schema.fields import Field, GeoPointField, ListField, VectorField
from python_sift.schema.index import Document
from python_sift.schema.objects import ElementsField
from python_sift.text import languages

if TYPE_CHECKING:
    from python_sift.schema.index import Index

SOURCE_FIELD = "sift_source"
MAX_TERM_BYTES = 32766
"""The longest term Lucene indexes, in UTF-8 bytes
(``IndexWriter.MAX_TERM_LENGTH``)."""
POLYGON_PREFIX = "sift_poly_"
TEXT_TYPE = "sift_text"
MANAGED = "sift"
"""The managed stopword and synonym lists, one each per collection."""
NEST_PATH = "_nest_path_"
ROOTS = f"*:* -{NEST_PATH}:*"
"""Top-level documents: nested elements are indexed as child documents."""

_TYPES = {
    "text": TEXT_TYPE,
    "keyword": "string",
    "integer": "plong",
    "float": "pdouble",
    "decimal": "pdouble",
    "boolean": "boolean",
    "date": "pdate",
    "datetime": "pdate",
    "geo_point": "location",
}
_VECTOR_SIMILARITY = {
    Similarity.COSINE: "cosine",
    Similarity.DOT_PRODUCT: "dot_product",
    Similarity.L2: "euclidean",
}
FIELD_DEFAULTS: Json = {
    "stored": True,
    "indexed": True,
    "multiValued": False,
    "docValues": False,
    "sortMissingLast": False,
}
"""What Solr assumes for a field property it doesn't list."""


CHILD_ID_SEPARATOR = "\x00"
"""Joins a child document's id from its parent's id, the nested field and
the element's place. Ids with it are refused (``SolrBackend.check_document``),
so no parent id can be spelled like a child's."""


def child_id(parent: str, field: str, position: int) -> str:
    """The id of a nested element's child document."""
    return CHILD_ID_SEPARATOR.join((parent, field, str(position)))


def element_field(path: str, attr: str) -> str:
    """The child document field for sub-field ``attr`` of nested field ``path``."""
    return f"sift_el_{solr_name(path)}__{attr}"


def vector_type(declared: VectorField) -> str:
    return f"sift_knn_{declared.dims}_{_VECTOR_SIMILARITY[declared.similarity]}"


def schema_for(index: type["Index"]) -> tuple[list[Json], list[Json]]:
    """Field types and fields an index needs, as Schema API definitions."""
    types: dict[str, Json] = {
        TEXT_TYPE: {
            "name": TEXT_TYPE,
            "class": "solr.TextField",
            "positionIncrementGap": "100",
            "indexAnalyzer": {
                "tokenizer": {"class": "solr.StandardTokenizerFactory"},
                "filters": [{"class": "solr.LowerCaseFilterFactory"}],
            },
            # Stopwords and synonyms apply to queries, from managed lists
            # sift keeps up to date (set_stopwords, set_synonyms).
            "queryAnalyzer": {
                "tokenizer": {"class": "solr.StandardTokenizerFactory"},
                "filters": [
                    {"class": "solr.LowerCaseFilterFactory"},
                    {"class": "solr.ManagedStopFilterFactory", "managed": MANAGED},
                    {
                        "class": "solr.ManagedSynonymGraphFilterFactory",
                        "managed": MANAGED,
                    },
                ],
            },
        },
        "sift_geo3d": {
            "name": "sift_geo3d",
            "class": "solr.SpatialRecursivePrefixTreeFieldType",
            # Geo3D handles polygons without JTS.
            "spatialContextFactory": "Geo3D",
            "planetModel": "WGS84",
            "distanceUnits": "kilometers",
            "prefixTree": "s2",
        },
    }
    fields: list[Json] = [
        {
            "name": SOURCE_FIELD,
            "type": "string",
            "indexed": False,
            "stored": True,
            "docValues": False,
        }
    ]
    for name, nested in index.nested_fields().items():
        # The child documents' relation: declared, or Solr guesses a field
        # on the first add. That schema change reaches the core through
        # ZooKeeper without its managed stopwords, and every edismax query
        # after the next would parse to nothing.
        fields.append(
            {
                "name": name,
                "type": "string",
                "indexed": False,
                "stored": False,
                "docValues": False,
                "multiValued": True,
            }
        )
        for attr, sub in nested.fields.items():
            fields.append(
                {
                    "name": element_field(name, attr),
                    "type": _TYPES[sub.element.type_name],
                    "stored": False,
                    "multiValued": isinstance(sub, ListField),
                    "docValues": sub.element.type_name != "text",
                }
            )
    for name, declared in index.get_fields().items():
        if isinstance(declared, ElementsField):
            continue
        many = isinstance(declared, ListField)
        if isinstance(declared, VectorField):
            kind = vector_type(declared)
            types[kind] = {
                "name": kind,
                "class": "solr.DenseVectorField",
                "vectorDimension": declared.dims,
                "similarityFunction": _VECTOR_SIMILARITY[declared.similarity],
            }
            fields.append({"name": solr_name(name), "type": kind, "stored": False})
            continue
        inner = declared.element
        language = languages.get(inner.language) if inner.type_name == "text" else None
        field_type = _TYPES[inner.type_name]
        if inner.type_name == "text" and inner.analyzer is not None:
            # A configured analyzer: a field type of its own, with sift's
            # managed stopwords and synonyms applied to searches.
            definition = analysis.field_type(inner.analyzer, managed=MANAGED)
            types[definition["name"]] = definition
            field_type = definition["name"]
        elif language:
            # The configset's type for the language (text_nl, ...): it
            # stems, without sift's managed synonyms and stopwords.
            field_type = analysis.language_type(language)
        spec: Json = {
            "name": solr_name(name),
            "type": field_type,
            "stored": False,
            "multiValued": many,
        }
        if inner.type_name != "text":
            spec["docValues"] = True
            spec["sortMissingLast"] = True
        else:
            # Highlighting needs the text stored.
            spec["stored"] = True
        spec.update(declared.options.get("solr", {}))
        fields.append(spec)
        if isinstance(declared, GeoPointField):
            fields.append(
                {"name": POLYGON_PREFIX + name, "type": "sift_geo3d", "stored": False}
            )
    return list(types.values()), fields


def copy_fields_for(index: type["Index"]) -> list[Json]:
    """The ``copyField`` rules that fill variants from their source
    (``python_sift.backends.base.variants``), as Schema API definitions."""
    return [
        {"source": solr_name(source), "dest": solr_name(name)}
        for name, source in variants.native_variants(index).items()
    ]


def to_solr(index: type["Index"], doc: Document, natives: dict[str, str]) -> Json:
    """``doc`` as Solr indexes it. ``natives`` are the index's variants Solr
    fills itself (copyField), left out here and in ``sift_source``; looked
    up once per batch (``variants.native_variants``)."""
    body: Json = {
        "id": doc.id,
        SOURCE_FIELD: json.dumps(variants.without(index.to_json(doc.data), natives)),
    }
    for name, nested in index.nested_fields().items():
        elements = doc.data.get(name) or []
        if elements:
            # One child document per element, for match() (block join).
            body[name] = [
                {
                    "id": child_id(doc.id, name, position),
                    **{
                        element_field(name, attr): _element_value(sub, item[attr])
                        for attr, sub in nested.fields.items()
                        if item.get(attr) is not None and _indexable(sub, item[attr])
                    },
                }
                for position, item in enumerate(elements)
            ]
    for name, declared in index.get_fields().items():
        if isinstance(declared, ElementsField):
            continue  # kept in sift_source; its sub-fields are indexed
        if name in natives:
            continue  # copied from its source by Solr (copy_fields_for)
        value = doc.data.get(name)
        if value is None or value == []:
            continue
        if isinstance(declared, VectorField):
            if isinstance(value, str):
                raise ConfigurationError(
                    f"{index._meta.name}.{name} has text but no Python embedder; "
                    "Solr doesn't embed text itself."
                )
            body[solr_name(name)] = list(value)
            continue
        if isinstance(declared, ListField):
            items = [
                solr_value(declared, item)
                for item in value
                if _indexable(declared, item)
            ]
            if items:
                body[solr_name(name)] = items
        elif _indexable(declared, value):
            body[solr_name(name)] = solr_value(declared, value)
        if isinstance(declared, GeoPointField):
            body[POLYGON_PREFIX + name] = f"{value.lat},{value.lon}"
    return body


def _element_value(declared: Field[Any], value: Any) -> Any:
    if isinstance(value, list):
        return [
            solr_value(declared, item) for item in value if _indexable(declared, item)
        ]
    return solr_value(declared, value)


def _indexable(declared: Field[Any], value: Any) -> bool:
    """Whether a value fits in its field. A keyword value of more than
    ``MAX_TERM_BYTES`` is left out of the field (as Elasticsearch's
    ``ignore_above`` does), kept only in ``sift_source``: Lucene would refuse
    the whole document. It can't be filtered, faceted or sorted by."""
    return not (
        declared.element.type_name == "keyword"
        and isinstance(value, str)
        and len(value.encode()) > MAX_TERM_BYTES
    )
