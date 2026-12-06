"""Names and values as Meilisearch filters and sorts them."""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW, element
from sift.schema.fields import GeoPointField

if TYPE_CHECKING:
    from sift.schema.index import Index

type Json = dict[str, Any]

ID_FIELD = "sift_id"
GEO_FIELD = "_geo"
GEOJSON_FIELD = "_geojson"


def geo_field(index: type["Index"]) -> str | None:
    """The field stored as ``_geo``; Meilisearch has one geo point per document."""
    return next(
        (
            name
            for name, declared in index.get_fields().items()
            if isinstance(declared, GeoPointField)
        ),
        None,
    )


def attribute(index: type["Index"], name: str) -> str:
    """The attribute filters and sorting use for a field."""
    if element(index.get_field(name)).type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def literal(value: Any) -> str:
    """A value in a filter expression."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def all_of(clauses: Iterable[str | None]) -> str | None:
    """The clauses joined with AND; None when there are none."""
    present = [clause for clause in clauses if clause]
    if not present:
        return None
    return " AND ".join(f"({clause})" for clause in present)
