"""Names and values as Typesense filters and sorts them."""

import math
import string
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW
from python_sift.exceptions import UnsupportedFeature
from python_sift.schema.fields import GeoPointField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

type Json = dict[str, Any]

MAX_OPERATIONS = 100
"""How many comparisons, and ``&&`` and ``||`` between them, Typesense takes in
one expression (``--filter-by-max-ops``)."""
_WHOLE = 2**63 - 1
_LARGEST_FLOAT = 3.4028234663852886e38
_SMALLEST_FLOAT = 1.1754943508222875e-38

GEO_PREFIX = "sift_geo_"
PRESENT_FIELD = "sift_present"
"""Lists the fields a document has a value for: how ``exists`` is filtered."""


def attribute(index: type["Index"], name: str) -> str:
    """The schema field filters and sorting use for a sift field."""
    declared = index.get_field(name)
    if isinstance(declared, GeoPointField):
        return GEO_PREFIX + name
    if declared.element.type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def literal(value: Any) -> str:
    """A value in a ``filter_by`` expression.

    Strings go in backticks, which keep ``&&``, ``||``, parentheses and
    commas inside the value. Typesense has no escape for a backtick itself,
    but its tokenizer skips backticks in indexed text too, so leaving them
    out matches the same documents.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(_storable(value))
    text = str(value).replace("`", "")
    if not text.strip():
        raise UnsupportedFeature(
            f"filtering by the blank value {value!r}",
            backend="typesense",
            hint="Typesense matches string filters by their words, and this has none.",
        )
    return f"`{text}`"


def _storable(value: float) -> float:
    """The nearest number a field can hold. Typesense never answers a filter
    with a whole number past 64 bits, and refuses one that isn't a 32-bit
    float."""
    if isinstance(value, int):
        return max(-_WHOLE - 1, min(value, _WHOLE))
    if abs(value) > _LARGEST_FLOAT:
        return math.copysign(math.inf, value)
    return 0.0 if abs(value) < _SMALLEST_FLOAT else value


def operations(compiled: str) -> int:
    """What a filter counts for in ``MAX_OPERATIONS``."""
    outside = "".join(compiled.split("`")[::2])
    return 2 * (outside.count("&&") + outside.count("||")) + 1


def listable(compiled: str) -> bool:
    """Whether a compiled value keeps its meaning inside a ``[...]`` list.
    There Typesense strips the backticks, reads one after a backslash as
    part of the value, then reads ``"..."`` as a phrase and a trailing ``*``
    as a prefix."""
    text = compiled.strip("`").strip()
    return not text.endswith(("*", "\\")) and not (
        len(text) > 1 and text.startswith('"') and text.endswith('"')
    )


def filterable_id(doc_id: str) -> bool:
    """Whether an ``id:`` filter can express a document id: Typesense looks
    ids up exactly, but after trimming spaces and stripping backticks (a
    trailing backslash would keep the closing one), and ``*`` means every
    document."""
    trimmed = doc_id.strip(" ")
    return (
        bool(trimmed)
        and trimmed == doc_id
        and "`" not in doc_id
        and not doc_id.endswith("\\")
        and doc_id != "*"
    )


def id_literal(doc_id: str) -> str:
    """A document id in an ``id:`` filter."""
    if not filterable_id(doc_id):
        raise UnsupportedFeature(
            f"filtering by the document id {doc_id!r}",
            backend="typesense",
            hint="Typesense's id filter can't express ids that are blank or '*', "
            "contain backticks, start or end with a space or end with a backslash.",
        )
    return f"`{doc_id}`"


KEYWORD_SYMBOLS = list(string.punctuation.replace("`", ""))
"""Punctuation indexed as part of keyword values, so ``C++`` and ``C#``
stay apart. Not the backtick: filters can't contain one (see ``literal``)."""


def joined(clauses: list[str | None]) -> str | None:
    """The clauses joined with ``&&``; None when there are none."""
    return " && ".join(f"({clause})" for clause in clauses if clause) or None
