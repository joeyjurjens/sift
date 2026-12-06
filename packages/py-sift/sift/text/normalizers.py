"""Normalizers: keyword values stored and compared without case, accents
or stray spaces.

A keyword field matches whole values exactly: "Copper Kettle" isn't
"copper kettle". For an exact match people type, or a list sorted A to Z
that doesn't put "Émile" after "Zoe" and lowercase after uppercase, give
the field a normalizer::

    title_exact = sift.KeywordField(
        variant_of="title", filterable=True, sortable=True,
        normalizer=sift.Normalizer("lowercase", "asciifolding"),
    )

The value is normalized when indexed, and so is every value a search
compares it with (``==``, ``any_of()``, ``startswith()``, keyword
lookups, selected facet values), in Python, so it works alike on every
engine. Facets then show normalized values, so normalize variants used
for matching and sorting, not the field people see.
"""

import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import TYPE_CHECKING, Any

from sift.exceptions import ConfigurationError

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index


def _asciifold(text: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c)
    )


STEPS: dict[str, Callable[[str], str]] = {
    "lowercase": str.casefold,
    "asciifolding": _asciifold,
    "trim": str.strip,
    "collapse_spaces": lambda text: " ".join(text.split()),
}
"""The steps a normalizer applies, in order, by name."""


@dataclass(frozen=True)
class Normalizer:
    steps: tuple[str, ...]

    def __init__(self, *steps: str) -> None:
        unknown = [step for step in steps if step not in STEPS]
        if unknown or not steps:
            raise ConfigurationError(
                f"Normalizer steps are {', '.join(STEPS)}; "
                f"not {', '.join(map(repr, unknown)) or 'none'}."
            )
        object.__setattr__(self, "steps", tuple(steps))

    def __call__(self, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        for step in self.steps:
            value = STEPS[step](value)
        return value


INSENSITIVE = Normalizer("lowercase", "asciifolding", "trim", "collapse_spaces")
"""Case, accents and spacing don't matter: what people mean by "exactly"."""


def _normalizer(index: type["Index"], name: str) -> Normalizer | None:
    declared = index.get_fields().get(name)
    if declared is None:
        return None
    inner = getattr(declared, "inner", declared)
    return getattr(inner, "normalizer", None)


def normalize_spec(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """``spec`` comparing normalized fields with normalized values."""
    if not any(_normalizer(index, name) for name in index.get_fields()):
        return spec
    return replace(
        spec,
        query=_node(index, spec.query) if spec.query is not None else None,
        filters=tuple(_node(index, f) for f in spec.filters),
        facets=tuple(_node(index, f) for f in spec.facets),
    )


def _node(index: type["Index"], node: Any) -> Any:
    if not is_dataclass(node) or isinstance(node, type):
        return node
    found = (
        _normalizer(index, node.field)
        if isinstance(getattr(node, "field", None), str)
        else None
    )
    changes: dict[str, Any] = {}
    for item in fields(node):
        value = getattr(node, item.name)
        if found is not None and item.name in ("value", "values", "selected"):
            changes[item.name] = (
                tuple(found(v) for v in value)
                if isinstance(value, tuple)
                else found(value)
            )
        elif is_dataclass(value) and not isinstance(value, type):
            mapped = _node(index, value)
            if mapped is not value:
                changes[item.name] = mapped
        elif (
            isinstance(value, tuple)
            and value
            and all(is_dataclass(v) and not isinstance(v, type) for v in value)
        ):
            mapped_all = tuple(_node(index, v) for v in value)
            if any(a is not b for a, b in zip(mapped_all, value, strict=True)):
                changes[item.name] = mapped_all
    return replace(node, **changes) if changes else node
