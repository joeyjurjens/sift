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
from dataclasses import dataclass
from typing import Any

from python_sift.exceptions import ConfigurationError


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
