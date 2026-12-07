"""Names and values as Solr indexes and queries them."""

import re
from typing import Any

from python_sift.schema.fields import Field

type Json = dict[str, Any]

# Characters with a meaning in Solr's standard query syntax.
_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
# Words the parser reads as operators; escaped, they're terms again.
_OPERATOR = re.compile(r"(?<!\S)(AND|OR|NOT)(?!\S)")


SOLRS_OWN = frozenset({"id", "score", "_version_", "_root_", "_nest_path_", "_text_"})
"""Names Solr gives meaning: the unique key, relevance, and the fields of
the ``_default`` configset. A sift field so named (a Wagtail page's ``id``)
is the Solr field ``sift_f_<name>``."""


def solr_name(name: str) -> str:
    """The Solr field for a sift field: sub-fields' dots become ``__``."""
    if name in SOLRS_OWN:
        return f"sift_f_{name}"
    return name.replace(".", "__")


def escape(text: str) -> str:
    """``text`` as literal words in Solr's query syntax."""
    return _OPERATOR.sub(r"\\\1", _SPECIAL.sub(r"\\\1", text))


def quoted(text: str) -> str:
    """``text`` in double quotes: one term, or a phrase."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def solr_value(declared: Field[Any], value: Any) -> Any:
    """A value as Solr indexes it (and as filters compare it)."""
    inner = declared.element
    encoded = inner.to_json(value)
    if encoded is None:
        return None
    kind = inner.type_name
    if kind == "date":
        return f"{encoded}T00:00:00Z"
    if kind == "datetime":
        return (
            encoded.replace("+00:00", "Z")
            if encoded.endswith("+00:00")
            else (encoded if encoded.endswith("Z") else f"{encoded}Z")
        )
    if kind == "decimal":
        return float(encoded)
    if kind == "geo_point":
        return f"{value.lat},{value.lon}"
    return encoded


def literal(declared: Field[Any], value: Any) -> str:
    """A value as a bound in a range query: quoted unless it's a number."""
    encoded = solr_value(declared, value)
    return quoted(encoded) if isinstance(encoded, str) else repr(encoded)


def from_solr(declared: Field[Any], value: Any) -> Any:
    """A value Solr returns (facet keys, stats, sort values) as sift's."""
    inner = declared.element
    kind = inner.type_name
    if value is None:
        return None
    if kind == "date":
        return inner.from_json(str(value)[:10])
    if kind == "datetime":
        return inner.from_json(str(value).replace("Z", "+00:00"))
    if kind == "decimal":
        return inner.from_json(str(value))
    if kind == "integer":
        return int(value)
    if kind == "boolean":
        return value if isinstance(value, bool) else str(value) == "true"
    return value
