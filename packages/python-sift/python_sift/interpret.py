"""Turn a project's own search phrases into ordinary filters."""

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

from python_sift.backends.base.steps import Steps
from python_sift.exceptions import ConfigurationError, FieldError
from python_sift.query import corrections
from python_sift.query.nodes import (
    Compare,
    Comparison,
    Hybrid,
    Match,
    Nearest,
    NearestText,
    Node,
    Pinned,
    SimilarTo,
    TextNode,
    UserQuery,
    ValueMatch,
    transform,
)
from python_sift.query.spelling import Suggestion, correct
from python_sift.schema.fields import Field, Numeric, Ordered
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.query.search import Search
    from python_sift.schema.index import Index

_TOKEN = re.compile(r'-?"[^"]*"?|[^\s"]+')
_RANKED = (
    TextNode,
    ValueMatch,
    SimilarTo,
    Nearest,
    NearestText,
    Hybrid,
    Pinned,
)
"""Queries that rank documents, which a filter can't."""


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

    def _sample(self, index: type["Index"]) -> Compare:
        target = index.get_field(self.field.name).element
        if target.type_name != self.field.type_name and not (
            isinstance(target, Numeric) and isinstance(self.field, Numeric)
        ):
            raise FieldError(
                f"{self.field.name!r} can't compare {target.type_name} values "
                f"with a {self.field.type_name} bound."
            )
        token = {"date": "2000-01-01", "datetime": "2000-01-01T00:00:00Z"}.get(
            self.field.type_name, "1"
        )
        sample = self.read(token)
        if sample is None:
            raise FieldError(f"{self.field.name!r} can't read the sample {token!r}.")
        return sample


@dataclass(frozen=True)
class Extracted:
    phrase: str
    condition: Node


@dataclass(frozen=True)
class Interpretation:
    text: str
    """What's left to search for; empty when only punctuation is."""
    matches: tuple[Extracted, ...]
    source: str
    """The input as typed."""
    ends_in_match: bool
    """Whether the last word became (part of) a filter. The text's own last
    word is then complete, not still being typed."""
    _kept: tuple[tuple[int, int], ...] = field(repr=False, compare=False)
    """Where in ``source`` the tokens left as text are."""
    _rules: "QueryFilters" = field(repr=False, compare=False)

    def apply[I: "Index"](self, search: "Search[I]") -> "Search[I]":
        found = search.filter(*(match.condition for match in self.matches)).query(
            self.text
        )
        return replace(found, _interpretation=self)

    def corrected(self, suggestion: Suggestion) -> Suggestion | None:
        """``suggestion``, a correction of ``text``, for the whole input:
        filter phrases as typed, the other words corrected. ``None`` when
        that input would lose one of the filters."""
        found = self._corrected(suggestion)
        return found[0] if found is not None else None

    def verified(
        self, search: "Search[Any]", suggestion: Suggestion
    ) -> Steps[Suggestion | None]:
        """``corrected()``, for a ``suggestion`` that ``search`` bears out.
        A corrected word can complete a filter phrase; what the input then
        finds takes another search to know."""
        found = self._corrected(suggestion)
        if found is None:
            return None
        whole, reading = found
        if reading.text == suggestion.text and reading.matches == self.matches:
            return whole
        search = corrections.with_text(
            search.filter(*(match.condition for match in reading.matches)),
            reading.text,
        )
        query = search.spec.query
        if not reading.text or query is None:
            search = search.query(None)
        elif reading.ends_in_match:
            search = search.query(transform(query, _whole_words))
        proven = Suggestion(reading.text, {})
        return whole if (yield from corrections.borne_out(search, proven)) else None

    def _corrected(
        self, suggestion: Suggestion
    ) -> tuple[Suggestion, "Interpretation"] | None:
        parts: list[str] = []
        at = 0
        for start, end in self._kept:
            token = self.source[start:end]
            fixed = correct(token, suggestion.corrections)
            parts += (self.source[at:start], fixed.text if fixed else token)
            at = end
        source = "".join((*parts, self.source[at:]))
        reading = self._rules.parse(source)
        conditions = [match.condition for match in reading.matches]
        if any(match.condition not in conditions for match in self.matches):
            return None
        return replace(suggestion, text=source), reading


def _whole_words(node: Node) -> Node:
    if isinstance(node, Match | UserQuery) and node.prefix_last:
        return replace(node, prefix_last=False)
    return node


@dataclass
class _Branch:
    children: dict[str, "_Branch"] = field(default_factory=dict)
    rule: Node | Bound | None = None


class QueryFilters:
    """A phrase dictionary. Match left to right, preferring the longest
    complete phrase at each position. Quotes and exclusions stay text."""

    def __init__(self, rules: Mapping[str, Node | Bound]) -> None:
        self._root = _Branch()
        self._entries = tuple(rules.items())
        for phrase, rule in self._entries:
            if not isinstance(rule, Node | Bound):
                raise ConfigurationError(f"Expected a filter or Bound for {phrase!r}.")
            if isinstance(rule, Node) and any(
                isinstance(node, _RANKED) for node in rule.walk()
            ):
                raise ConfigurationError(
                    f"The rule for {phrase!r} is a text or vector query. Give a "
                    "filter, such as `Index.field == value`."
                )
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

    def validate(self, index: type["Index"]) -> None:
        """Check every rule against the index, including rarely typed phrases."""
        from python_sift.query.search import Search

        self.sample_searches(Search(index))

    def sample_searches[I: "Index"](
        self, search: "Search[I]"
    ) -> list[tuple[str, "Search[I]"]]:
        """One search per phrase for backend checks, with a typed value for bounds."""
        found = []
        for phrase, rule in self._entries:
            try:
                condition = (
                    rule._sample(search.index) if isinstance(rule, Bound) else rule
                )
                found.append((phrase, search.filter(condition)))
            except FieldError as error:
                raise ConfigurationError(
                    f"Invalid filter phrase {phrase!r} on {search.index._meta.name}: {error}"
                ) from error
        return found

    def parse(self, text: str) -> Interpretation:
        tokens = list(_TOKEN.finditer(text))
        keys = [_key(token[0]) for token in tokens]
        # Extracting a single branch of an alternative would turn OR into AND.
        if "or" in keys:
            return self._unchanged(text)
        matches: list[Extracted] = []
        kept: list[re.Match[str]] = []
        ends_in_match = False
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
                kept.append(tokens[start])
                if WORD.search(tokens[start][0]):
                    ends_in_match = False
                start += 1
            else:
                end, condition = best
                phrase = text[tokens[start].start() : tokens[end - 1].end()]
                matches.append(Extracted(phrase, condition))
                ends_in_match = True
                start = end
        if not matches:
            return self._unchanged(text)
        left = " ".join(token[0] for token in kept)
        return Interpretation(
            left if WORD.search(left) else "",
            tuple(matches),
            source=text,
            ends_in_match=ends_in_match,
            _kept=tuple(token.span() for token in kept),
            _rules=self,
        )

    def _unchanged(self, text: str) -> Interpretation:
        return Interpretation(
            text,
            (),
            source=text,
            ends_in_match=False,
            _kept=((0, len(text)),),
            _rules=self,
        )
