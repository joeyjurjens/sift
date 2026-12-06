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


def normalize_spec(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """``spec`` comparing normalized fields with normalized values."""
    from sift.query.nodes import transform

    normalizers = {
        name: found
        for name, declared in index.get_fields().items()
        if (found := getattr(getattr(declared, "inner", declared), "normalizer", None))
        is not None
    }
    if not normalizers:
        return spec

    def normalized(node: Any) -> Any:
        found = normalizers.get(getattr(node, "field", None))
        if found is None or not is_dataclass(node):
            return node
        changes = {
            item.name: _values(found, getattr(node, item.name))
            for item in fields(node)
            if item.name in ("value", "values", "selected")
        }
        return replace(node, **changes) if changes else node

    return replace(
        spec,
        query=transform(spec.query, normalized) if spec.query is not None else None,
        filters=tuple(transform(node, normalized) for node in spec.filters),
        facets=tuple(normalized(facet) for facet in spec.facets),
    )


def _values(normalizer: Normalizer, value: Any) -> Any:
    if isinstance(value, tuple):
        return tuple(normalizer(item) for item in value)
    return normalizer(value)
