"""Normalizers: keyword values stored and compared without case, accents,
stray spaces or characters that don't matter.

A keyword field matches whole values exactly: "Copper Kettle" isn't
"copper kettle". For an exact match people type, or a list sorted A to Z
that doesn't put "Émile" after "Zoe" and lowercase after uppercase, give
the field a normalizer::

    title_exact = sift.KeywordField(
        variant_of="title", filterable=True, sortable=True,
        normalizer=sift.Normalizer("lowercase", "asciifolding"),
    )

Codes are often typed with or without their separators. ``Remove`` drops
characters, so "AB-12/3", "ab 12 3" and "AB123" all become "ab123"::

    reference_match = sift.KeywordField(
        variant_of="reference", searchable=True,
        normalizer=sift.Normalizer("lowercase", sift.Remove(" -/.")),
    )

The value is normalized when indexed, and so is every value a search
compares it with (``==``, ``any_of()``, ``startswith()``, keyword
lookups, selected facet values, and text searches that read the field),
in Python, so it works alike on every engine. Facets then show normalized
values, so normalize variants used for matching and sorting, not the
field people see.
"""

import unicodedata
from collections.abc import Callable, Iterable, Mapping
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
"""The steps a normalizer applies by name, in the order given."""


@dataclass(frozen=True)
class Remove:
    """A normalizer step that drops every one of ``characters``."""

    characters: str

    def __post_init__(self) -> None:
        if not self.characters:
            raise ConfigurationError("Remove() needs the characters to remove.")

    def __call__(self, text: str) -> str:
        return text.translate(str.maketrans("", "", self.characters))


type Step = str | Remove


@dataclass(frozen=True)
class Normalizer:
    steps: tuple[Step, ...]

    def __init__(self, *steps: Step) -> None:
        unknown = [
            step for step in steps if not isinstance(step, Remove) and step not in STEPS
        ]
        if unknown or not steps:
            raise ConfigurationError(
                f"Normalizer steps are {', '.join(STEPS)} and Remove(characters); "
                f"not {', '.join(map(repr, unknown)) or 'none'}."
            )
        object.__setattr__(self, "steps", tuple(steps))

    def __call__(self, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        for step in self.steps:
            value = step(value) if isinstance(step, Remove) else STEPS[step](value)
        return value

    def as_data(self) -> list[str | dict[str, str]]:
        """The steps as JSON: names, and ``{"remove": characters}``."""
        return [
            {"remove": step.characters} if isinstance(step, Remove) else step
            for step in self.steps
        ]

    @classmethod
    def from_data(cls, data: Iterable[Any]) -> "Normalizer | None":
        """A normalizer from ``as_data()``'s form; ``None`` for no steps."""
        steps: list[Step] = []
        for item in data:
            if isinstance(item, Mapping):
                if set(item) != {"remove"}:
                    raise ConfigurationError(
                        f"Unknown normalizer step {dict(item)!r}; "
                        'steps with settings are {"remove": characters}.'
                    )
                steps.append(Remove(str(item["remove"])))
            else:
                steps.append(str(item))
        return cls(*steps) if steps else None


INSENSITIVE = Normalizer("lowercase", "asciifolding", "trim", "collapse_spaces")
"""Case, accents and spacing don't matter: what people mean by "exactly"."""
