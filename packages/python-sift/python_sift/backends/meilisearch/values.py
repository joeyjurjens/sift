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
ALL_FIELD = "sift_all"
"""True in every document. Meilisearch cuts the total of a search off at
``maxTotalHits``, but counts facet values in full, so this one's count is the
exact total."""
MAX_FACET_BYTES = 468
"""Meilisearch filters and facets by a string's first 468 bytes (milli's
``MAX_FACET_VALUE_LENGTH``)."""
ELEMENTS_PREFIX = "sift_e_"
"""Before a nested field's name: its elements for ``match()``, each value under
its sub-field and the element's position. Meilisearch flattens an array of
objects into one list per key, which loses the values that belong together;
keys per position keep them."""
COUNT_PREFIX = "sift_c_"
"""Before a nested field's name: how many elements it has."""
COVERED_PREFIX = "sift_v_"
"""Before a nested field's name: which sub-fields the document has positions
for (``covered``). Documents written before a sub-field was filterable lack
it, and ``match()`` would judge them without that sub-field's values."""
POSITIONS_VERSION = 1
"""Goes up when positions are stored differently, so older ones don't count."""
MAX_FILTER_BYTES = 500_000
"""How long ``match()`` may make one search's filter. A search repeats its
filter in every facet and bucket query, up to some hundred, and Meilisearch
takes 100 MB per request by default."""
MAX_ATTRIBUTES = 65_536
"""How many attributes Meilisearch keeps per index; one document past it
fails the whole batch it's written with."""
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


def _normalized(text: str) -> bytes:
    return unicodedata.normalize("NFKD", text.strip()).lower().encode()


def facet_key(value: Any) -> Any:
    """Meilisearch groups spellings under one key but returns just one of them."""
    if isinstance(value, str):
        return _normalized(value)[:MAX_FACET_BYTES].decode(errors="ignore")
    return value


def _facet_string(text: str) -> str:
    """A string as Meilisearch filters compare it: past its first 468 bytes
    (normalised) a stored value is cut off, so a longer one is cut the same
    way; shorter ones are left for Meilisearch to normalise."""
    normalized = _normalized(text)
    if len(normalized) <= MAX_FACET_BYTES:
        return text
    return normalized[:MAX_FACET_BYTES].decode(errors="ignore")


def attribute(index: type["Index"], name: str) -> str:
    """The attribute filters and sorting use for a field."""
    if index.get_field(name).element.type_name in NUMERIC_SHADOW:
        return NUMBER_PREFIX + name
    return name


def count_attribute(path: str) -> str:
    """The attribute holding how many elements a nested field has."""
    return COUNT_PREFIX + path


def covered_attribute(path: str) -> str:
    """The attribute listing the sub-fields a document has positions for."""
    return COVERED_PREFIX + path


def covered(name: str) -> str:
    """How that list names a sub-field: spelled as keys are, since filters
    would take ``Size`` for ``size``."""
    return f"{POSITIONS_VERSION}:{document_key(name)}"


def positions_attribute(path: str, name: str) -> str:
    """The attribute holding a sub-field's value per element, by position."""
    return f"{ELEMENTS_PREFIX}{path}.{name}"


def element_attribute(path: str, name: str, position: int) -> str:
    """The attribute of one sub-field of the element at ``position``."""
    return f"{positions_attribute(path, name)}.{position}"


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


def narrowed(query: Json, clause: str) -> Json:
    """Keep array filters supplied by native hooks, including nested ORs."""
    current = query.get("filter")
    combined = (
        [*current, clause] if isinstance(current, list) else all_of([current, clause])
    )
    return {**query, "filter": combined}


def all_of(clauses: Iterable[str | None]) -> str | None:
    """The clauses joined with AND; None when there are none."""
    present = [clause for clause in clauses if clause]
    if not present:
        return None
    return " AND ".join(f"({clause})" for clause in present)
