"""Attribute sources: values per document that configuration turns into fields.

Sites differ in what they index: one shop filters on color and size,
another on wattage. Code declares where such values come from, once; which
of them become fields (and how they're used) is configuration, e.g. edited
in django-sift's admin:

    class ProductIndex(sift.Index):
        # A JSONField (or any mapping attribute)...
        specs = sift.Attributes("specs")
        # ...or anything a function returns, e.g. an attribute table:
        attributes = sift.Attributes(
            lambda product: {v.attribute.code: v.value for v in product.values.all()}
        )

A source gives a mapping of keys to values per object (lists for several
values). Attributes aren't stored themselves: only the fields
configuration adds from them (see ``sift.configuration``).
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sift.exceptions import ConfigurationError

type Source = str | Callable[[Any], Mapping[str, Any] | None]


class Attributes:
    """Where an index's attribute values come from: an attribute path (a
    dict or JSONField) or a function of the source object."""

    name: str

    def __init__(self, source: Source, *, description: str = "") -> None:
        self.source = source
        self.description = description

    def __set_name__(self, owner: type, name: str) -> None:
        if not hasattr(self, "name"):
            self.name = name

    def values(self, obj: Any) -> Mapping[str, Any]:
        """The object's attributes; an empty mapping when it has none."""
        if callable(self.source):
            found = self.source(obj)
        else:
            found = obj
            for part in self.source.split("."):
                found = (
                    found.get(part)
                    if isinstance(found, Mapping)
                    else getattr(found, part, None)
                )
                if found is None:
                    break
            if callable(found):
                found = found()
        if found is None:
            return {}
        if not isinstance(found, Mapping):
            raise ConfigurationError(
                f"Attributes {self.name!r} gave {type(found).__name__}, not a mapping."
            )
        return found

    def __repr__(self) -> str:
        return f"<Attributes {getattr(self, 'name', '?')}>"


@dataclass(frozen=True)
class Sample:
    """A key seen in an attribute source, for choosing fields to add."""

    key: str
    count: int
    """How many of the sampled objects have it."""
    examples: tuple[str, ...]
    type: str
    """A guess: the field type its values fit (``keyword`` when unsure)."""
    many: bool
    """Whether values come as lists."""


def sample(
    source: Attributes, objs: Iterable[Any], *, limit: int = 200
) -> list[Sample]:
    """The keys of ``source`` in the first ``limit`` objects, most common
    first, with example values and a guessed type: what an admin shows when
    someone picks attributes to turn into fields."""
    seen: dict[str, list[Any]] = {}
    counts: dict[str, int] = {}
    many: dict[str, bool] = {}
    for position, obj in enumerate(objs):
        if position >= limit:
            break
        for key, value in source.values(obj).items():
            counts[key] = counts.get(key, 0) + 1
            items = list(value) if isinstance(value, list | tuple) else [value]
            many[key] = many.get(key, False) or isinstance(value, list | tuple)
            seen.setdefault(key, []).extend(item for item in items if item is not None)
    return sorted(
        (
            Sample(
                key,
                counts[key],
                tuple(dict.fromkeys(str(v) for v in seen[key]))[:5],
                guess_type(seen[key]),
                many[key],
            )
            for key in counts
        ),
        key=lambda found: (-found.count, found.key),
    )


def guess_type(values: list[Any]) -> str:
    import datetime as dt
    from decimal import Decimal, InvalidOperation

    if not values:
        return "keyword"
    if all(isinstance(v, bool) for v in values):
        return "boolean"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in values):
        return "integer"
    if all(isinstance(v, int | float) and not isinstance(v, bool) for v in values):
        return "float"
    if all(isinstance(v, dt.datetime) for v in values):
        return "datetime"
    if all(isinstance(v, dt.date) for v in values):
        return "date"
    texts = [str(v) for v in values]
    try:
        if all(text.lstrip("-").isdigit() for text in texts):
            return "integer"
        for text in texts:
            Decimal(text)
        return "float"
    except InvalidOperation:
        pass
    if max(len(text) for text in texts) > 60:
        return "text"
    return "keyword"
