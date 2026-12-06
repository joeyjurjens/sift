"""Names and values as Typesense filters and sorts them."""

from typing import TYPE_CHECKING, Any

from sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW, element
from sift.exceptions import UnsupportedFeature
from sift.schema.fields import GeoPointField

if TYPE_CHECKING:
    from sift.schema.index import Index

type Json = dict[str, Any]

GEO_PREFIX = "sift_geo_"
PRESENT_FIELD = "sift_present"
"""Lists the fields a document has a value for: how ``exists`` is filtered."""


def attribute(index: type["Index"], name: str) -> str:
    """The schema field filters and sorting use for a sift field."""
    declared = index.get_field(name)
    if isinstance(declared, GeoPointField):
        return GEO_PREFIX + name
    if element(declared).type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def literal(value: Any) -> str:
    """A value in a ``filter_by`` expression."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    text = str(value)
    if "`" in text:
        raise UnsupportedFeature(
            f"filter values containing backticks ({text!r})", backend="typesense"
        )
    return f"`{text}`"


def joined(clauses: list[str | None]) -> str | None:
    """The clauses joined with ``&&``; None when there are none."""
    return " && ".join(f"({clause})" for clause in clauses if clause) or None
