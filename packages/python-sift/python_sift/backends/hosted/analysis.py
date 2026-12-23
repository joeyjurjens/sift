"""Custom token streams alongside the original text on hosted engines."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING, Any

from python_sift.exceptions import ConfigurationError
from python_sift.query.nodes import (
    And,
    Autocomplete,
    Match,
    Node,
    Or,
    Phrase,
    TextNode,
)
from python_sift.text import pipeline, readers
from python_sift.text.analysis import Analyzer
from python_sift.text.readers import Typed

if TYPE_CHECKING:
    from python_sift.schema.index import Document, Index


def attribute(name: str) -> str:
    return "sift_tokens_" + name


def fields(index: type["Index"]) -> dict[str, Analyzer]:
    declared = index.get_fields()
    result = {}
    for name, field in declared.items():
        if field.searchable and (recipe := field.element.analyzer):
            if attribute(name) in declared:
                raise ConfigurationError(
                    f"{attribute(name)!r} is reserved for the tokens of {name!r}."
                )
            result[name] = recipe
    return result


# Keep the encoded value under engine token and facet limits. Longer
# tokens sharing a key are distinguished using the original field.
_BYTES = 48


def key(token: str) -> str:
    # Filter comparisons can fold case and punctuation. Hex keeps the
    # analyzer's distinctions and preserves prefixes, even across spaces.
    return "t" + token.encode()[:_BYTES].hex()


def attributes(index: type["Index"], doc: "Document") -> dict[str, list[str]]:
    return {
        attribute(name): list(
            dict.fromkeys(
                key(token)
                for text in readers.texts(doc.data.get(name))
                for token in pipeline.tokens(recipe, text, searching=False)
            )
        )
        for name, recipe in fields(index).items()
    }


@dataclass(frozen=True)
class Token(Node):
    """A filter: ``field`` has the token, or with ``prefix`` one it starts."""

    field: str
    value: str
    prefix: bool = False


@dataclass(frozen=True, kw_only=True)
class Analyzed(TextNode):
    """``source`` on one field with an analyzer, found by its tokens."""

    source: Match | Autocomplete | Phrase

    def __post_init__(self) -> None:
        # Relaxing drops words from the source.
        object.__setattr__(self, "text", self.source.text)

    def walk(self) -> Iterator[Node]:
        yield self
        yield from self.source.walk()


def _any(nodes: Iterable[Node]) -> Node:
    ways = tuple(dict.fromkeys(nodes))
    return ways[0] if len(ways) == 1 else Or(ways)


def _all(nodes: Iterable[Node]) -> Node:
    parts = tuple(dict.fromkeys(nodes))
    return parts[0] if len(parts) == 1 else And(parts)


_STARTED = 0.5
"""What a word that a prefix only starts counts for, against the whole word."""


class FieldSearch:
    """What to ask the engine for an ``Analyzed`` node, and which typed words
    a document it finds has.

    A filter knows which tokens a document has, not where. What depends on
    their order (phrases, "40 W" for "40W") is read from the original text.
    """

    def __init__(self, node: Analyzed, analyzer: Analyzer) -> None:
        source = node.source
        self.field = node.fields[0].field
        self.phrase = isinstance(source, Phrase)
        self.completes = isinstance(source, Autocomplete)
        self.reader = readers.AnalyzedReader(analyzer)
        self.pieces = self.reader.typed(node.text)
        words, self.left_out = readers.typed_words(node.text, [self.pieces])
        self.words = words - self.left_out
        self.needed = (
            source.words_needed(len(words)) if isinstance(source, Match) else len(words)
        ) - len(self.left_out)
        """How many of ``words`` a result has; the words left out count as
        found."""
        prefixed = self.completes or (isinstance(source, Match) and source.prefix_last)
        self.last = self.pieces[-1] if prefixed and self.pieces else None
        self.from_text = self._needs_text()

    def _prefixes(self, piece: Typed) -> tuple[str, ...]:
        """The tokens hold stems, so a complete word ("lamps") is also tried
        as its stem."""
        stems = (
            token
            for spelled in piece.spellings
            if len(spelled) == 1
            for token in spelled[0]
        )
        return tuple(dict.fromkeys((*piece.starts, *stems)))

    def _needs_text(self) -> bool:
        kept = [piece for piece in self.pieces if piece.spellings]
        spellings = [spelled for piece in kept for spelled in piece.spellings]
        values = [token for spelled in spellings for token in chain(*spelled)]
        if self.last is not None:
            prefixes = self._prefixes(self.last)
            if prefixes != self.last.starts:
                return True
            values.extend(prefixes)
        return (
            (self.phrase and len(kept) > 1)
            or any(len(spelled) > 1 for spelled in spellings)
            or any(len(value.encode()) >= _BYTES for value in values)
        )

    def _filters(self, piece: Typed, *, started: bool) -> list[Node]:
        """The ways to have a piece; ``started`` also as the start of a word."""
        ways: list[Node] = []
        if not (self.completes and piece is self.last):
            ways.extend(
                _all(
                    _any(Token(self.field, token) for token in position)
                    for position in spelled
                )
                for spelled in piece.spellings
            )
        if started and piece is self.last:
            ways.extend(
                Token(self.field, value, prefix=True) for value in self._prefixes(piece)
            )
        return ways

    def _every(self, *, started: bool) -> list[Node]:
        """A condition per word, met by any piece that has it."""
        filters = [
            (piece.words, self._filters(piece, started=started))
            for piece in self.pieces
        ]
        conditions = [
            _any(way for words, ways in filters if word in words for way in ways)
            for word in dict.fromkeys(chain(*(sorted(words) for words, _ in filters)))
            if word in self.words
        ]
        if started and self.last and (self.completes or not conditions):
            ways = self._filters(self.last, started=True)
            conditions.extend([_any(ways)] if ways else [])
        return conditions

    def probes(self) -> dict[Node, dict[str, float]]:
        """Filters, and what the documents each finds have of the typed
        words. The best matches come first: an engine returns only so many
        hits per filter, and doesn't rank them."""
        probes: dict[Node, dict[str, float]] = {}
        every = dict.fromkeys(self.words, 1.0)
        begun = dict.fromkeys(self.last.words, _STARTED) if self.last else {}
        if not self.completes and (conditions := self._every(started=False)):
            probes[_all(conditions)] = every
        if self.last and (conditions := self._every(started=True)):
            has = every if self.completes else {**every, **begun}
            probes.setdefault(_all(conditions), has)
        if self.needed >= len(self.words):
            return probes
        filters = [self._filters(piece, started=True) for piece in self.pieces]
        for n, piece in enumerate(self.pieces):
            # Where one piece isn't enough, leave out hits without another.
            others = [*chain(*filters[:n]), *chain(*filters[n + 1 :])]
            also = [_any(others)] if self.needed > len(piece.words) else []
            if whole := self._filters(piece, started=False):
                has = dict.fromkeys(piece.words, 1.0)
                probes.setdefault(_all([_any(whole), *also]), has)
            if piece is self.last and filters[n]:
                probes.setdefault(_all([_any(filters[n]), *also]), begun)
        return probes

    def found(self, value: Any) -> dict[str, float]:
        """The typed words in a field's original text."""
        text = self.reader.stored(value)
        if self.phrase:
            matched = text.has_phrase(self.pieces)
            return dict.fromkeys(self.words, 1.0) if matched else {}
        found: dict[str, float] = {}
        begins = self.last is not None and any(
            self.last.begins(originals) for _, originals in text.pieces
        )
        if self.completes and not begins:
            return {}
        for piece in self.pieces:
            last = piece is self.last
            if begins and last:
                merge(
                    found,
                    dict.fromkeys(piece.words, 1.0 if self.completes else _STARTED),
                )
            if not (last and self.completes) and text.count(piece):
                merge(found, dict.fromkeys(piece.words, 1.0))
        return found

    def share(self, found: Mapping[str, float]) -> float:
        """How much of the query a document with these words has, up to 1; 0
        when that isn't enough of it."""
        if len(self.words.intersection(found)) < self.needed:
            return 0.0
        return min(1.0, sum(found.values()) / (len(self.words) or 1))


def merge(found: dict[str, float], more: Mapping[str, float]) -> None:
    for word, share in more.items():
        found[word] = max(share, found.get(word, 0.0))
