"""Value groups: many raw values shown as one facet value, like a shop's
"navy", "marine blue" and "sky blue" as one **Blue**.

Groups apply when documents are indexed: a grouped field stores each
document's groups next to the raw values, so facet counts are exact (a
product in navy and sky blue counts once under Blue) and filtering is a
plain value match on every engine. Values in no group stay as they are,
so nothing disappears from a facet.

A value lands in a group when it equals one of the group's ``values``, or
else when it contains one of its ``contains`` words as a whole word:
"blue" catches "navy blue" and "Blue-grey" but not "blueberry".
Comparisons ignore case and extra spaces. Exact values win over words,
and earlier groups over later ones, so the outcome never depends on luck.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

MAX_GROUPS = 100
MAX_RULES = 500
SWATCH = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalized(value: Any) -> str:
    return " ".join(str(value).casefold().split())


@dataclass(frozen=True)
class ValueGroup:
    """One facet value standing for several raw values."""

    label: str
    values: tuple[str, ...] = ()
    """Raw values that belong here, compared ignoring case and spacing."""
    contains: tuple[str, ...] = ()
    """Words that put any value containing them here, e.g. ``("blue",)``."""
    swatch: str = ""
    """A colour to show with the group, ``#1e40af``, e.g. for colour filters."""

    def __post_init__(self) -> None:
        if not self.label.strip():
            raise ValueError("A group needs a label.")
        if self.swatch and not SWATCH.match(self.swatch):
            raise ValueError(f"{self.label!r}: a swatch is a colour like #1e40af.")


@dataclass(frozen=True)
class Grouping:
    """How one field's values group. ``groups`` are tried in order."""

    groups: tuple[ValueGroup, ...]
    _exact: dict[str, str] = field(init=False, repr=False, compare=False)
    _words: tuple[tuple[re.Pattern[str], str], ...] = field(
        init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        if len(self.groups) > MAX_GROUPS:
            raise ValueError(f"At most {MAX_GROUPS} groups.")
        labels = [normalized(group.label) for group in self.groups]
        if len(set(labels)) != len(labels):
            raise ValueError("Two groups have the same label.")
        if sum(len(g.values) + len(g.contains) for g in self.groups) > MAX_RULES:
            raise ValueError(f"At most {MAX_RULES} values and words in all.")
        exact: dict[str, str] = {}
        words: list[tuple[re.Pattern[str], str]] = []
        for group in self.groups:
            for value in group.values:
                exact.setdefault(normalized(value), group.label)
            for word in group.contains:
                if normalized(word):
                    pattern = rf"(?<!\w){re.escape(normalized(word))}(?!\w)"
                    words.append((re.compile(pattern), group.label))
        object.__setattr__(self, "_exact", exact)
        object.__setattr__(self, "_words", tuple(words))

    @classmethod
    def from_json(cls, data: Sequence[dict[str, Any]]) -> "Grouping":
        """From the stored form: ``[{"label", "values", "contains", "swatch"}]``."""
        return cls(
            tuple(
                ValueGroup(
                    str(item.get("label", "")).strip(),
                    tuple(str(v) for v in item.get("values") or () if str(v).strip()),
                    tuple(str(w) for w in item.get("contains") or () if str(w).strip()),
                    str(item.get("swatch") or ""),
                )
                for item in data
            )
        )

    def to_json(self) -> list[dict[str, Any]]:
        return [
            {
                "label": group.label,
                "values": list(group.values),
                "contains": list(group.contains),
                "swatch": group.swatch,
            }
            for group in self.groups
        ]

    @property
    def fingerprint(self) -> str:
        """What indexed documents depend on: the rules, not the swatches."""
        return repr(
            [
                (g.label, sorted(map(normalized, g.values)), g.contains)
                for g in self.groups
            ]
        )

    def group_of(self, value: Any) -> str | None:
        """The label of the group ``value`` lands in, if any."""
        text = normalized(value)
        found = self._exact.get(text)
        if found is not None:
            return found
        for pattern, label in self._words:
            if pattern.search(text):
                return label
        return None

    def apply(self, values: Any) -> list[str]:
        """The facet values for a document's raw value or values: each one's
        group, or the value itself; each once, in order."""
        if values is None:
            return []
        items: Iterable[Any] = values if isinstance(values, list | tuple) else [values]
        result: dict[str, None] = {}
        for value in items:
            if value is None or str(value).strip() == "":
                continue
            result[self.group_of(value) or str(value)] = None
        return list(result)

    def swatches(self) -> dict[str, str]:
        return {group.label: group.swatch for group in self.groups if group.swatch}
