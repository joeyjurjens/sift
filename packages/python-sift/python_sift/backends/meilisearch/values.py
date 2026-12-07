"""Names and values as Meilisearch filters and sorts them."""

import unicodedata
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from python_sift.backends.hosted.numbers import NUMBER_PREFIX, NUMERIC_SHADOW
from python_sift.exceptions import UnsupportedFeature
from python_sift.schema.fields import GeoPointField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

type Json = dict[str, Any]

ID_FIELD = "sift_id"
KEY_FIELD = "sift_key"
"""The primary key, also what id filters and sorting use: the id spelled
in characters Meilisearch neither refuses in a key nor folds in a filter
(``document_key``)."""
MAX_FACET_BYTES = 468
"""Meilisearch filters and facets by a string's first 468 bytes (milli's
``MAX_FACET_VALUE_LENGTH``)."""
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


KEY_HINT = (
    f"Meilisearch keys documents by 1 to {MAX_FACET_BYTES} characters; this id "
    "is empty or too long once its other characters are spelled out. Override "
    "get_document_id()."
)


def _spelled(doc_id: str) -> str:
    return "".join(
        char
        if char in _KEY_CHARACTERS
        else "".join(f"_{byte:02x}" for byte in char.encode())
        for char in doc_id
    )


def keyable(doc_id: str) -> bool:
    """Whether a document id makes a Meilisearch key (``document_key``)."""
    return 0 < len(_spelled(doc_id)) <= MAX_FACET_BYTES


def document_key(doc_id: str) -> str:
    """A document id as a Meilisearch key. Keys may only hold a-z, A-Z,
    0-9, ``-`` and ``_``, and filters compare strings without case, so
    everything but a-z, 0-9 and ``-`` becomes ``_`` and its UTF-8 bytes in
    hex: ``Ab_`` is ``_41b_5f``."""
    if not keyable(doc_id):
        raise UnsupportedFeature(
            f"the document id {doc_id[:40]!r}{'...' if len(doc_id) > 40 else ''}",
            backend="meilisearch",
            hint=KEY_HINT,
        )
    return _spelled(doc_id)


_KEY_CHARACTERS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def _facet_string(text: str) -> str:
    """A string as Meilisearch filters compare it: past its first 468 bytes
    (normalised) a stored value is cut off, so a longer one is cut the same
    way; shorter ones are left for Meilisearch to normalise."""
    normalized = unicodedata.normalize("NFKD", text.strip()).lower().encode()
    if len(normalized) <= MAX_FACET_BYTES:
        return text
    return normalized[:MAX_FACET_BYTES].decode(errors="ignore")


def attribute(index: type["Index"], name: str) -> str:
    """The attribute filters and sorting use for a field."""
    if index.get_field(name).element.type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def literal(value: Any) -> str:
    """A value in a filter expression. In double quotes, the parser undoes
    ``\\"``, then Rust-style escapes, so backslashes are doubled."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return repr(value)
    if isinstance(value, float):
        # Quoted: "1e+20" isn't one word to the filter parser, and Meilisearch
        # reads quoted numbers as numbers.
        return f'"{value!r}"'
    escaped = _facet_string(str(value)).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def all_of(clauses: Iterable[str | None]) -> str | None:
    """The clauses joined with AND; None when there are none."""
    present = [clause for clause in clauses if clause]
    if not present:
        return None
    return " AND ".join(f"({clause})" for clause in present)
