"""Turn a project's own search phrases into ordinary filters."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from python_sift.exceptions import ConfigurationError
from python_sift.query.nodes import Compare, Comparison, Node
from python_sift.schema.fields import Field, Ordered

if TYPE_CHECKING:
    from python_sift.query.search import Search
    from python_sift.schema.index import Index

_TOKEN = re.compile(r'-?"[^"]*"?|[^\s"]+')


def _key(word: str) -> str:
    return unicodedata.normalize("NFC", word).casefold()


@dataclass(frozen=True)
class Bound:
    """A comparison with the number or date after a phrase."""

    field: Field[Any]
    op: Literal["lt", "lte", "gt", "gte"]

    def __post_init__(self) -> None:
        if not isinstance(self.field, Ordered) or not self.field.filterable:
            raise ConfigurationError("A bound needs a filterable number or date field.")
        if self.op not in ("lt", "lte", "gt", "gte"):
            raise ConfigurationError("Use lt, lte, gt or gte for a bound.")

    def read(self, token: str) -> Compare | None:
        if len(token) > 64:
            return None
        try:
            value = self.field.parse(token)
        except (ValueError, OverflowError):
            return None
        return Compare(self.field.name, Comparison(self.op), value)


@dataclass(frozen=True)
class Extracted:
    phrase: str
    condition: Node


@dataclass(frozen=True)
class Interpretation:
    text: str
    matches: tuple[Extracted, ...]

    def apply[I: "Index"](self, search: "Search[I]") -> "Search[I]":
        return search.filter(*(match.condition for match in self.matches)).query(
            self.text
        )


@dataclass
class _Branch:
    children: dict[str, "_Branch"] = field(default_factory=dict)
    rule: Node | Bound | None = None


class QueryFilters:
    """A phrase dictionary. Match left to right, preferring the longest
    complete phrase at each position. Quotes and exclusions stay text."""

    def __init__(self, rules: Mapping[str, Node | Bound]) -> None:
        self._root = _Branch()
        for phrase, rule in rules.items():
            if not isinstance(rule, Node | Bound):
                raise ConfigurationError(f"Expected a filter or Bound for {phrase!r}.")
            words = _key(phrase).split()
            if (
                not words
                or "or" in words
                or '"' in phrase
                or any(word.startswith("-") for word in words)
            ):
                raise ConfigurationError(f"Invalid filter phrase: {phrase!r}.")
            branch = self._root
            for word in words:
                branch = branch.children.setdefault(word, _Branch())
            if branch.rule is not None:
                raise ConfigurationError(f"Duplicate filter phrase: {phrase!r}.")
            branch.rule = rule

    def parse(self, text: str) -> Interpretation:
        tokens = list(_TOKEN.finditer(text))
        keys = [_key(token[0]) for token in tokens]
        # Extracting a single branch of an alternative would turn OR into AND.
        if "or" in keys:
            return Interpretation(text, ())
        matches: list[Extracted] = []
        kept: list[str] = []
        start = 0
        while start < len(tokens):
            branch = self._root
            best = None
            for pos in range(start, len(tokens)):
                child = branch.children.get(keys[pos])
                if child is None:
                    break
                branch = child
                rule = branch.rule
                end = pos + 1
                if isinstance(rule, Bound):
                    rule = rule.read(tokens[end][0]) if end < len(tokens) else None
                    end += 1
                if rule is not None:
                    best = (end, rule)
            if best is None:
                kept.append(tokens[start][0])
                start += 1
            else:
                end, condition = best
                phrase = text[tokens[start].start() : tokens[end - 1].end()]
                matches.append(Extracted(phrase, condition))
                start = end
        return Interpretation(" ".join(kept) if matches else text, tuple(matches))
