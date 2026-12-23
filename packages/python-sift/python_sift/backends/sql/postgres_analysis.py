"""Fields with a custom analyzer (``python_sift.text.analysis``) on PostgreSQL.

A text search configuration can't cut or change words the way an analyzer
says, so sift does (``python_sift.text.pipeline``) and PostgreSQL gets the
tokens as they are: a ``tsvector`` when writing, a ``tsquery`` when searching,
both as text.

The tokens sit in the same ``search`` column as the other fields' lexemes, so
one GIN index serves both. Each starts with a tag naming its field, which no
text search configuration produces: a field with an analyzer only matches
searches analysed its way, and the tokens of two such fields stay apart.
"""

import hashlib
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import chain, combinations, islice, pairwise, product
from typing import TYPE_CHECKING, Any

from python_sift.display import highlight
from python_sift.query import spelling
from python_sift.query.evaluate import stored_values
from python_sift.query.nodes import (
    And,
    Autocomplete,
    Fuzzy,
    Match,
    Node,
    Or,
    Phrase,
    Pinned,
)
from python_sift.query.typos import Typos
from python_sift.text.analysis import Analyzer
from python_sift.text.pipeline import stages, tokens
from python_sift.text.readers import Spelling, word_spellings
from python_sift.text.words import WORD

if TYPE_CHECKING:
    from python_sift.schema.index import Index

_MARK = "\x01"
"""Three of these are in every tag, so a tagged token is never within two
typos of a plain word in the table of indexed words."""
_LONGEST = 2046
"""Bytes PostgreSQL takes in one lexeme."""
_VALUE_GAP = 10
"""Positions between two values of a list, so phrases don't span them."""
_PREFIX_SHARE = 0.5
"""What a word that a prefix only starts counts for, against the whole word."""
_MOST_SPELLINGS = 64
"""Ways to write one phrase that are searched for: a phrase of many words that
each split into parts has countless."""
_WIDEST = 8
"""Positions a joined word may take up for a phrase to go on after it."""

type Weighted = list[tuple[str, float]]
"""Queries (``tsquery`` text) that rank, each with what it counts for."""
type Alike = Mapping[str, Collection[str]]
"""Tokens that may stand in for a typed one: those within its typos."""


def _fitting(lexeme: str) -> str:
    """``lexeme``, its end replaced by a digest where it is too long."""
    encoded = lexeme.encode()
    if len(encoded) <= _LONGEST:
        return lexeme
    digest = _MARK + hashlib.sha256(encoded).hexdigest()
    return encoded[: _LONGEST - len(digest)].decode(errors="ignore") + digest


def quoted(lexeme: str) -> str:
    """``lexeme`` as ``tsvector`` and ``tsquery`` text read it, whatever
    characters it has. NUL is left out: PostgreSQL can't store it."""
    escaped = _fitting(lexeme.replace("\x00", "")).replace("\\", "\\\\")
    return "'" + escaped.replace("'", "''") + "'"


@dataclass(frozen=True)
class Term:
    """What a field's analyzer makes of one word (as its tokenizer cuts
    them) of a search."""

    start: int
    end: int
    position: int
    spellings: tuple[Spelling, ...]
    """Any of these finds the word."""

    def tokens(self) -> Iterator[str]:
        for spelled in self.spellings:
            yield from chain(*spelled)


class FieldAnalysis:
    """One field's analyzer. Remembers the words it has seen, so make one
    per search or batch of documents."""

    def __init__(self, name: str, analyzer: Analyzer) -> None:
        self.name = name
        self.analyzer = analyzer
        self.tag = f"{_MARK}{_MARK}{name}{_MARK}"
        self._seen: dict[tuple[str, bool], tuple[Spelling, ...]] = {}
        kinds = {step.kind for step in analyzer.filters}
        self._once = "unique" in kinds
        self._splits = "word_parts" in kinds

    def cut(self, text: str) -> Iterator[tuple[int, int]]:
        """Where the tokenizer's words start and end in ``text``."""
        end = 0
        for word in next(stages(self.analyzer, text, False)).tokens:
            start = text.index(word, end)
            end = start + len(word)
            yield start, end

    def spellings(self, word: str, *, searching: bool) -> tuple[Spelling, ...]:
        """One of the tokenizer's words after the analyzer's steps; empty
        where they leave it out."""
        key = word, searching
        if key not in self._seen:
            self._seen[key] = word_spellings(self.analyzer, word, searching=searching)
        return self._seen[key]

    def tokens(self, word: str, *, searching: bool) -> set[str]:
        spellings = self.spellings(word, searching=searching)
        return {token for spelling in spellings for token in chain(*spelling)}

    def terms(self, text: str) -> list[Term]:
        """The words of a search; those the analyzer leaves out (stopwords)
        aren't there, but keep their position."""
        return [
            Term(start, end, position, spellings)
            for position, (start, end) in enumerate(self.cut(text))
            if (spellings := self.spellings(text[start:end], searching=True))
        ]

    def _lexeme(self, token: str) -> str:
        return quoted(self.tag + token)

    def _wide(self, token: str, width: int) -> str:
        """The lexeme beside a token that takes up ``width`` positions, as
        "desklamp" does where its parts are stored too; 0 where it doesn't
        take up just one."""
        return quoted(f"{self.tag}{_MARK}{width}{_MARK}{token}")

    def vector(self, value: Any) -> str:
        """A field's value as ``tsvector`` text. The prefixes of a word share
        its position; its parts follow each other.

        Repeats that a "unique" step removes are kept for phrases, labelled C
        so that ranks can leave them out.
        """
        places: dict[str, list[str]] = {}
        position = 1
        for text in _texts(value):
            left = Counter(tokens(self.analyzer, text, searching=False))
            for start, end in self.cut(text):
                spellings = self.spellings(text[start:end], searching=False)
                # A word left out still takes up its place.
                length = max(map(len, spellings), default=1)
                widths: dict[tuple[int, str], set[int]] = {}
                for spelled in spellings:
                    for n, found in enumerate(spelled):
                        for token in found:
                            width = length if len(spelled) == 1 else 1
                            widths.setdefault((n, token), set()).add(width)
                for (n, token), taken in widths.items():
                    at = str(position + n)
                    label = "" if left[token] or not self._once else "C"
                    left[token] -= 1
                    places.setdefault(self._lexeme(token), []).append(at + label)
                    marks = {width for width in taken if 1 < width <= _WIDEST}
                    for width in sorted(marks | (set() if 1 in taken else {0})):
                        places.setdefault(self._wide(token, width), []).append(at)
                position += length
            position += _VALUE_GAP
        return " ".join(f"{lexeme}:{','.join(at)}" for lexeme, at in places.items())

    def vocabulary(self, value: Any) -> Iterator[str]:
        """The value's tokens as searches make them, tagged, to compare
        tokens with typos to. Stored prefixes aren't words, so leave them out."""
        for text in _texts(value):
            for start, end in self.cut(text):
                for token in self.tokens(text[start:end], searching=True):
                    yield self.tag + token

    def written(
        self, terms: list[Term], *, prefix: bool = False, alike: Alike | None = None
    ) -> str:
        """``terms`` next to each other, in any spelling, as ``tsquery`` text;
        with ``prefix``, the last is still being typed."""
        steps = [1, *(b.position - a.position for a, b in pairwise(terms))]
        # The parts come first: a word that splits is always stored that way.
        every = product(*(reversed(term.spellings) for term in terms))
        spellings = [
            [
                (step if n == 0 else 1, (*found, *_stand_ins(found, alike)))
                for step, spelling in zip(steps, spelled, strict=True)
                for n, found in enumerate(spelling)
            ]
            for spelled in islice(every, _MOST_SPELLINGS)
        ]
        # Written out one by one: PostgreSQL counts an "or" of a longer and a
        # shorter phrase as the longer one, and the next word from there.
        most = max(map(len, spellings)) if self._splits else 1
        phrases = (
            self._sequence(places, widths, prefix)
            for wide in range(most)
            for places in spellings
            for widths in _widths(len(places) - 1, wide)
        )
        return f"({' | '.join(islice(phrases, _MOST_SPELLINGS))})"

    def _sequence(
        self,
        places: list[tuple[int, tuple[str, ...]]],
        widths: Mapping[int, int],
        prefix: bool,
    ) -> str:
        """Tokens in order as ``tsquery`` text, each place with how far it is
        from the end of the one before, and ``widths`` where a place takes up
        more than one position."""
        query = ""
        for n, (distance, found) in enumerate(places):
            if n == len(places) - 1:
                # What comes after the last place doesn't matter.
                end = ":*" if prefix else ""
                lexemes = [self._lexeme(token) + end for token in found]
            elif n in widths:
                lexemes = [self._wide(token, widths[n]) for token in found]
            elif self._splits:
                lexemes = [
                    f"({self._lexeme(token)} & !{self._wide(token, 0)})"
                    for token in found
                ]
            else:
                lexemes = [self._lexeme(token) for token in found]
            place = f"({' | '.join(lexemes)})"
            distance += widths.get(n - 1, 1) - 1
            query += f" <{distance}> {place}" if query else place
        return f"({query})"

    def ranking(self, found: Iterable[str], *, prefix: bool = False) -> str:
        """Any of the tokens ``found``, however they are placed."""
        end = ":*" if prefix else ""
        return " | ".join(self._lexeme(token) + end for token in dict.fromkeys(found))


def _stand_ins(found: tuple[str, ...], alike: Alike | None) -> Iterator[str]:
    for token in found:
        yield from sorted((alike or {}).get(token, ()))


def _widths(places: int, wide: int) -> Iterator[dict[int, int]]:
    """Every way for ``wide`` of the ``places`` to take up more than one
    position."""
    for at in combinations(range(places), wide):
        for sizes in product(range(2, _WIDEST + 1), repeat=wide):
            yield dict(zip(at, sizes, strict=True))


def _texts(value: Any) -> list[str]:
    return [str(item) for item in stored_values(value) if item is not None]


def for_index(index: type["Index"]) -> dict[str, FieldAnalysis]:
    """The analysis of each searchable field with an analyzer, by name."""
    return {
        name: FieldAnalysis(name, analyzer)
        for name, declared in index.get_fields().items()
        if declared.searchable and (analyzer := declared.element.analyzer)
    }


@dataclass(frozen=True)
class Unit:
    """A word of a search. Fields cut the text differently ("dark grey" is
    one token or two), so words are counted by the part of it they are."""

    start: int
    end: int
    word: str | None
    """``None`` for signs that only a field with an analyzer reads ("++")."""


class Typed:
    """A search's text as each of the fields ``analyses`` reads it."""

    def __init__(
        self,
        text: str,
        analyses: Mapping[str, FieldAnalysis],
        *,
        prefix_last: bool = False,
    ) -> None:
        self.analyses = analyses
        self.terms = {name: field.terms(text) for name, field in analyses.items()}
        words = [Unit(*match.span(), match.group()) for match in WORD.finditer(text)]
        signs = {
            Unit(term.start, term.end, None)
            for terms in self.terms.values()
            for term in terms
            if not WORD.search(text, term.start, term.end)
        }
        self.units = sorted([*words, *signs], key=lambda unit: unit.start)
        self._typing = self.units[-1].end if prefix_last and self.units else None
        # Fields that read all of the words as one value. Apart, as repeating
        # the value for each of its words would grow with the square of them.
        whole = {
            name
            for name, terms in self.terms.items()
            if len(self.units) > 1
            and any(all(_overlap(term, unit) for unit in self.units) for term in terms)
        }
        self.at_once = any_of(self.words(name) for name in sorted(whole))
        """All of the words in one of those fields; empty without any."""
        self._word_by_word = {
            name: terms for name, terms in self.terms.items() if name not in whole
        }

    def is_typing(self, term: Term | Unit) -> bool:
        """Whether ``term`` is the last word, matched as a prefix."""
        return self._typing is not None and term.end >= self._typing

    def words(self, name: str, alike: Alike | None = None) -> str:
        """Any of the words in the field ``name``; empty where it reads none."""
        field = self.analyses[name]
        return " | ".join(
            field.written([term], prefix=self.is_typing(term), alike=alike)
            for term in self.terms[name]
        )

    def phrase(self, name: str) -> str:
        """The words next to each other in the field ``name``."""
        terms = self.terms[name]
        return self.analyses[name].written(terms) if terms else ""

    def ranks(self, name: str) -> Weighted:
        """What ranks the words in the field ``name``."""
        field, terms = self.analyses[name], self.terms[name]
        if not terms:
            return []
        found = [(field.ranking(chain(*(term.tokens() for term in terms))), 1.0)]
        if self.is_typing(terms[-1]):
            last = chain(*(spelled[-1] for spelled in terms[-1].spellings))
            found.append((field.ranking(last, prefix=True), _PREFIX_SHARE))
        return found

    def kept(self) -> dict[tuple[int, ...], list[str]]:
        """The units that fields read, each with the fields reading exactly
        those: a stopword to one field may be a word to another. Without the
        fields of ``at_once``."""
        found: dict[tuple[int, ...], list[str]] = {}
        for name, terms in self._word_by_word.items():
            units = tuple(
                n
                for n, unit in enumerate(self.units)
                if any(_overlap(term, unit) for term in terms)
            )
            if units:
                found.setdefault(units, []).append(name)
        return found

    def unit(self, n: int) -> str:
        """Unit ``n`` in any of the fields but those of ``at_once``; empty
        where none reads it."""
        return " | ".join(
            self.analyses[name].written([term], prefix=self.is_typing(term))
            for name, terms in self._word_by_word.items()
            for term in terms
            if _overlap(term, self.units[n])
        )


def _overlap(term: Term, unit: Unit) -> bool:
    return term.start < unit.end and unit.start < term.end


class Marker:
    """Marks the words of a field's original text that a search matched.

    ``ts_headline`` cuts and compares words its own way, so it would mark
    others than the analyzer matched.
    """

    def __init__(
        self,
        field: FieldAnalysis,
        query: Node,
        forgiven: Callable[[Fuzzy], Typos | None],
    ) -> None:
        """``forgiven`` gives the typos a ``Fuzzy`` forgives here, if any."""
        self.field = field
        self.words: set[str] = set()
        self.prefixes: set[str] = set()
        self.alike: dict[str, int] = {}
        for node in _wanted(query):
            prefix_last = isinstance(node, Autocomplete) or (
                isinstance(node, Match) and node.prefix_last
            )
            typed = Typed(node.text, {field.name: field}, prefix_last=prefix_last)
            rules = forgiven(node) if isinstance(node, Fuzzy) else None
            for term in typed.terms[field.name]:
                self.words.update(term.tokens())
                if typed.is_typing(term):
                    self.prefixes.update(
                        token for spelled in term.spellings for token in spelled[-1]
                    )
                if rules is not None:
                    for token in term.tokens():
                        self.alike[token] = rules.edits(token)

    def _matches(self, word: str) -> bool:
        stored = self.field.tokens(word, searching=False)
        if not self.words.isdisjoint(stored) or any(
            token.startswith(prefix) for token in stored for prefix in self.prefixes
        ):
            return True
        return any(
            spelling.distance(typed, token, edits) <= edits
            for typed, edits in self.alike.items()
            for token in self.field.tokens(word, searching=True)
        )

    def mark(self, value: Any) -> Iterator[str]:
        """Each of the field's values with a match, its matches marked."""
        for text in _texts(value):
            parts: list[str] = []
            done = 0
            for start, end in self.field.cut(text):
                if self._matches(text[start:end]):
                    marked = highlight.START + text[start:end] + highlight.END
                    parts += [text[done:start], marked]
                    done = end
            if parts:
                yield "".join([*parts, text[done:]])


def _wanted(node: Node) -> Iterator[Match | Phrase | Autocomplete | Fuzzy]:
    """The text nodes a match may come from: none under a negation."""
    if isinstance(node, And | Or):
        for child in node.children:
            yield from _wanted(child)
    elif isinstance(node, Pinned):
        yield from _wanted(node.query)
    elif isinstance(node, Match | Phrase | Autocomplete | Fuzzy):
        yield node


def any_of(queries: Iterable[str]) -> str:
    """What any of ``queries`` finds, as one ``tsquery`` text."""
    return " | ".join(filter(None, queries))
