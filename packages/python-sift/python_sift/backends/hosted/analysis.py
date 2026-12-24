"""Custom token streams alongside the original text on hosted engines."""

import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING

from python_sift.exceptions import ConfigurationError, UnsupportedFeature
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


PREFIX = "sift_tokens_"


def attribute(name: str) -> str:
    return PREFIX + name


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


_BYTES = 48
"""Of a token, before engines' own limits on the length of filter values."""
_CUT = 36
"""How much of a longer token is kept, before a hash of all of it."""


def key(token: str, *, prefix: bool = False) -> str:
    # Filter comparisons can fold case and punctuation. Hex keeps the
    # analyzer's distinctions and preserves prefixes, even across spaces.
    encoded = token.encode()
    if len(encoded) <= (_CUT if prefix else _BYTES):
        return "t" + encoded.hex()
    if prefix:
        return "t" + encoded[:_CUT].hex()
    return f"t{encoded[:_CUT].hex()}{hashlib.sha256(encoded).hexdigest()[:24]}"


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


class FieldSearch:
    """The filters that find an ``Analyzed`` node by the stored tokens.

    A filter knows which tokens a document has, not where. "40W" also finds
    a text with "40" and "W" apart, and a phrase can't be told from its words.
    """

    def __init__(self, node: Analyzed, analyzer: Analyzer, backend: str) -> None:
        source = node.source
        self.field = node.fields[0].field
        self.completes = isinstance(source, Autocomplete)
        self.pieces = readers.AnalyzedReader(analyzer).typed(node.text)
        if isinstance(source, Phrase) and len(self.pieces) > 1:
            raise UnsupportedFeature(
                "phrases in a field with an analyzer",
                backend=backend,
                hint="The engine only filters by the field's tokens, not by their "
                "order. Use Match with Operator.AND, or a field without an analyzer.",
            )
        words, left_out = readers.typed_words(node.text, [self.pieces])
        self.words = words - left_out
        prefixed = self.completes or (isinstance(source, Match) and source.prefix_last)
        self.last = self.pieces[-1] if prefixed and self.pieces else None
        self.loose = isinstance(source, Match) and not source.strict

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

    @property
    def whole(self) -> list[Node]:
        """Every typed word, complete."""
        conditions = [] if self.completes else self._every(started=False)
        return [_all(conditions)] if conditions else []

    @property
    def begun(self) -> list[Node]:
        """Every typed word, the last one still being typed."""
        conditions = self._every(started=True) if self.last else []
        return [_all(conditions)] if conditions else []

    @property
    def some(self) -> list[Node]:
        """Any typed word, where that's enough."""
        if not self.loose or len(self.pieces) < 2:
            return []
        ways = [w for piece in self.pieces for w in self._filters(piece, started=True)]
        return [_any(ways)] if ways else []
