"""Conditions on one element of a nested field, prepared when indexing.

Typesense can filter within an element (``variants.{color:=red && size:=M}``),
but reads every product that has those values somewhere to check it, which
takes longer the more products match. Each element's values are therefore
stored together as well, in every combination: a red M has a key for red, one
for M and one for a red M. Finding those is an ordinary filter.
"""

import hashlib
from collections.abc import Iterator, Mapping
from itertools import combinations
from typing import TYPE_CHECKING, Any

from python_sift.query.nodes import And, AnyOf, Compare, Comparison, Node, Or
from python_sift.schema.fields import Field, ListField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

KINDS = frozenset({"keyword", "boolean", "integer"})
MOST_FIELDS = 5
"""Sub-fields combined at most: five make 31 keys per element. An element with
more is only filtered by Typesense itself."""
MOST_WAYS = 200
"""Combinations one condition may ask for."""


PREFIX = "sift_match_"


def attribute(path: str, fields: Mapping[str, Field[Any]]) -> str:
    """Named after the sub-fields as well: with another one, documents need
    other combinations, and the old ones mustn't be taken for them."""
    names = hashlib.sha256("\x1f".join(sorted(fields)).encode()).hexdigest()[:8]
    return f"{PREFIX}{path}_{names}"


def combined(index: type["Index"]) -> dict[str, dict[str, Field[Any]]]:
    """The sub-fields stored together, per nested field that has any."""
    effective = index.get_fields()
    found = {}
    for path, nested in index.nested_fields().items():
        fields = {
            name: declared
            for name, declared in sorted(nested.fields.items())
            if declared.type_name in KINDS
            and not isinstance(declared, ListField)
            and (leaf := effective.get(f"{path}.{name}")) is not None
            and (leaf.filterable or leaf.facetable)
        }
        if 0 < len(fields) <= MOST_FIELDS:
            found[path] = fields
    return found


def _key(values: Mapping[str, Any]) -> str:
    # Typesense ignores case and spaces around words in string filters.
    parts = (
        f"{name}\x1e{' '.join(str(value).casefold().split())}"
        for name, value in sorted(values.items())
    )
    return "m" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24]


def keys(fields: Mapping[str, Field[Any]], element: Mapping[str, Any]) -> Iterator[str]:
    values = {
        name: declared.to_json(element[name])
        for name, declared in fields.items()
        if element.get(name) is not None
    }
    for size in range(1, len(values) + 1):
        for names in combinations(values, size):
            yield _key({name: values[name] for name in names})


def wanted(fields: Mapping[str, Field[Any]], path: str, node: Node) -> list[str] | None:
    """The keys of the elements ``node`` holds for, any of which will do;
    None for a condition they can't answer."""
    ways = _ways(fields, path, node)
    if ways is None:
        return None
    return list(dict.fromkeys(_key(way) for way in ways))


def _ways(
    fields: Mapping[str, Field[Any]], path: str, node: Node
) -> list[dict[str, Any]] | None:
    if isinstance(node, Compare) and node.op is Comparison.EQ:
        name = node.field.removeprefix(f"{path}.")
        if name not in fields or node.value is None:
            return None
        return [{name: fields[name].to_json(node.value)}]
    if isinstance(node, AnyOf):
        node = Or(tuple(Compare(node.field, Comparison.EQ, v) for v in node.values))
    if isinstance(node, Or):
        found: list[dict[str, Any]] = []
        for child in node.children:
            ways = _ways(fields, path, child)
            if ways is None:
                return None
            found += ways
        return found if len(found) <= MOST_WAYS else None
    if isinstance(node, And):
        whole: list[dict[str, Any]] = [{}]
        for child in node.children:
            ways = _ways(fields, path, child)
            if ways is None or len(whole) * len(ways) > MOST_WAYS:
                return None
            whole = [
                {**one, **other}
                for one in whole
                for other in ways
                # An element has one value per sub-field.
                if all(one.get(name, value) == value for name, value in other.items())
            ]
        return whole
    return None
