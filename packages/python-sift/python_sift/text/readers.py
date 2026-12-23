"""How a field reads its text and the queries on it.

For backends that match analyzed words themselves, or check what an engine
found. A query's words are matched one typed word at a time, whatever a
field's analyzer makes of them: a whole-value field reads several as one,
and splitting "40W" into parts gives other ways to write that same word.
"""

import functools
import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from itertools import chain, zip_longest
from typing import Any

from python_sift.text.analysis import Analyzer, Step
from python_sift.text.pipeline import tokens
from python_sift.text.words import WORD


def texts(value: Any) -> list[str]:
    """The texts in a stored value: one, or a list field's."""
    items = value if isinstance(value, list | tuple) else (value,)
    return [str(item) for item in items if item is not None]


def plain_words(value: Any) -> list[str]:
    return [word for text in texts(value) for word in WORD.findall(text.lower())]


type Position = tuple[str, ...]
"""The tokens at one place in a text; any of them can match there."""
type Spelling = tuple[Position, ...]
"""One way to write a word: "40W" is one token, or "40" and then "W"."""


@dataclass(frozen=True)
class Typed:
    """A piece of a query, cut as the field cuts its text."""

    words: frozenset[str]
    """The typed words in it: a whole-value field reads several as one."""
    spellings: tuple[Spelling, ...]
    """None when the field's analyzer leaves the piece out (a stopword)."""
    starts: tuple[str, ...]
    """What a word must start with where the piece is still being typed."""

    def is_word(self, tokens: Position) -> bool:
        return any(
            len(spelled) == 1 and not set(spelled[0]).isdisjoint(tokens)
            for spelled in self.spellings
        )

    def begins(self, originals: Position) -> bool:
        return any(word.startswith(self.starts) for word in originals)


@dataclass(frozen=True)
class Words:
    """A field's text as searches compare it."""

    counts: Counter[str]
    pieces: list[tuple[Position, Position]]
    """Each word's tokens, and the unstemmed forms that prefixes compare."""
    positions: list[Position]
    """The tokens in order, for phrases; empty where a word was left out."""
    spans: dict[tuple[int, str], int] = field(default_factory=dict)
    """Joined tokens consume all their parts, not just the first."""

    def times(self, spelled: Spelling) -> int:
        if len(spelled) == 1:
            return max(self.counts[token] for token in spelled[0])
        return sum(self._at(start, spelled) for start in range(len(self.positions)))

    def count(self, piece: Typed) -> int:
        return max(map(self.times, piece.spellings), default=0)

    def has_phrase(self, phrase: list[Typed]) -> bool:
        kept = [n for n, piece in enumerate(phrase) if piece.spellings]
        # Most texts miss a word altogether, which is quicker to see.
        if not kept or not all(self.count(phrase[n]) for n in kept):
            return False
        # Track the possible next positions rather than enumerating every
        # combination of split and joined spellings of a long phrase.
        starts = set(range(len(self.positions)))
        for piece in phrase[kept[0] : kept[-1] + 1]:
            if not piece.spellings:
                starts = {i + 1 for i in starts}
                continue
            ends = set()
            for spelling in piece.spellings:
                at = starts
                for alternatives in spelling:
                    at = {
                        i + self.spans.get((i, token), 1)
                        for i in at
                        if i < len(self.positions)
                        for token in alternatives
                        if token in self.positions[i]
                    }
                ends.update(at)
            if not ends:
                return False
            starts = ends
        return True

    def _at(self, start: int, spelled: Spelling) -> bool:
        found = self.positions[start : start + len(spelled)]
        return len(found) == len(spelled) and all(
            not set(tokens).isdisjoint(stored)
            for tokens, stored in zip(spelled, found, strict=True)
        )


class Reader:
    """Reads a field's text and the queries on it: words without case,
    stemmed where the field has a language."""

    pattern = WORD

    def __init__(self, stem: Callable[[str], str] = str) -> None:
        self.stem = stem

    def stored(self, value: Any) -> Words:
        originals = plain_words(value)
        stems = [self.stem(word) for word in originals]
        positions: list[Position] = [(stem,) for stem in stems]
        pieces: list[tuple[Position, Position]] = [
            (position, (word,))
            for position, word in zip(positions, originals, strict=True)
        ]
        return Words(Counter(stems), pieces, positions)

    def typed(self, text: str) -> list[Typed]:
        return [
            Typed(frozenset({word}), (((self.stem(word),),),), (word,))
            for word in plain_words(text)
        ]


_PIECES = {
    "standard": WORD,
    "whitespace": re.compile(r"\S+"),
    "keyword": re.compile(r".+", re.DOTALL),
}
"""Where each tokenizer cuts a text, to know a token's place in it."""
_KEPT_IN_PREFIXES = frozenset({"lowercase", "asciifolding", "word_parts"})
"""Steps that also apply to a word still being typed; a stem or a stopword
can't be recognised before the word is complete."""


def _run(steps: tuple[Step, ...], word: str) -> tuple[str, ...]:
    return tokens(Analyzer("", Step("keyword"), steps), word, searching=False)


def word_spellings(
    analyzer: Analyzer, word: str, *, searching: bool
) -> tuple[Spelling, ...]:
    """The ways to write one piece of text after analysis. Splitting a word
    into parts gives several: as written, joined, and its parts in order."""
    steps = analyzer.search_filters if searching else analyzer.filters
    split = next((n for n, step in enumerate(steps) if step.kind == "word_parts"), None)
    whole = _run(steps[:split], word) if split is not None else ()
    if split is None or len(whole) != 1:
        found = tokens(analyzer, word, searching=searching)
        return ((tuple(dict.fromkeys(found)),),) if found else ()
    written, *others = _run((steps[split],), whole[0])
    joined = "".join(WORD.findall(written)).replace("_", "")
    parts = [part for part in others if part != joined]
    spellings = (
        tuple(filter(None, (_run(steps[split + 1 :], part) for part in spelling)))
        for spelling in ([written], [joined], parts)
    )
    return tuple(dict.fromkeys(filter(None, spellings)))


class AnalyzedReader(Reader):
    """Reads a field with its own analyzer."""

    def __init__(self, analyzer: Analyzer) -> None:
        self.analyzer = analyzer
        self.unfinished = replace(
            analyzer,
            filters=tuple(s for s in analyzer.filters if s.kind in _KEPT_IN_PREFIXES),
        )
        self.pattern = _PIECES[analyzer.tokenizer.kind]
        self._piece = functools.lru_cache(maxsize=4096)(self._analyze_piece)

    def _analyze_piece(self, text: str) -> tuple[Spelling, Position, Position]:
        """The tokens at each position the piece takes up, and its unstemmed
        forms."""
        spellings = word_spellings(self.analyzer, text, searching=False)
        positions = tuple(
            tuple(dict.fromkeys(chain.from_iterable(together)))
            for together in zip_longest(*spellings, fillvalue=())
        )
        # A word that isn't stored can't be found by its start either.
        originals = tokens(self.unfinished, text, searching=False) if positions else ()
        joined = (
            tuple(
                token
                for spelling in spellings
                if len(spelling) == 1
                for token in spelling[0]
            )
            if len(positions) > 1
            else ()
        )
        return positions, originals, joined

    def stored(self, value: Any) -> Words:
        words = Words(Counter(), [], [])
        for text in texts(value):
            words.counts.update(tokens(self.analyzer, text, searching=False))
            for piece in self.pattern.findall(text):
                positions, originals, joined = self._piece(piece)
                for token in joined:
                    words.spans[len(words.positions), token] = len(positions)
                words.pieces.append((tuple(chain(*positions)), originals))
                words.positions.extend(positions or ((),))
        return words

    def typed(self, text: str) -> list[Typed]:
        return [
            Typed(
                # Punctuation the field keeps is a word of its own.
                frozenset(plain_words(piece)) or frozenset({piece}),
                word_spellings(self.analyzer, piece, searching=True),
                tuple(
                    token
                    for spelling in word_spellings(
                        self.unfinished, piece, searching=True
                    )
                    if len(spelling) == 1
                    for token in spelling[0]
                ),
            )
            for piece in self.pattern.findall(text)
        ]


def typed_words(
    text: str, fields: Iterable[list[Typed]]
) -> tuple[frozenset[str], frozenset[str]]:
    """The words typed, and those a result needn't have because one of the
    fields leaves them out (stopwords)."""
    fields = list(fields)
    words = frozenset(plain_words(text)).union(
        *(piece.words for pieces in fields for piece in pieces)
    )
    left_out = [
        words.difference(*(piece.words for piece in pieces if piece.spellings))
        for pieces in fields
    ]
    return words, frozenset().union(*left_out)
