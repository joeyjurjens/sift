"""PostgreSQL full-text search on one table shared by every index
(``pip install python-sift[sql]`` plus a driver such as ``psycopg``).

Each row holds a prepared document as JSONB plus a ``tsvector`` over its
searchable fields. Text matching uses a GIN index on the vector; equality
filters compile to JSONB containment so a GIN index on the data serves them;
other filters, facets and sorting cast the JSONB values per field type, with
partial expression indexes per index so ranges and sorting stay fast.

The backend creates its table and indexes in ``setup()``, like a search
engine creates its index, so they never need migrations.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.postgres.PostgresBackend",
            "OPTIONS": {
                "url": "postgresql+psycopg://localhost/app",  # or "engine": engine
                "config": "english",   # text search configuration
                "fuzzy": False,        # True: typo tolerance via pg_trgm
                                       # instead of counted typos
                "vectors": False,      # True: vector search via pgvector
            },
        },
    }

With Django, use ``django_sift.backends.postgres.PostgresBackend``, which
runs on a Django database instead.
"""

import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import batched
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.sql.selectable import TableValuedAlias
from sqlalchemy.types import UserDefinedType

from python_sift.backends.base.compiler import handles
from python_sift.backends.base.features import Feature, Features
from python_sift.backends.base.vectors import find_nearest
from python_sift.backends.sql import postgres_analysis as analysis
from python_sift.backends.sql.base import (
    NUMERIC,
    Condition,
    Expr,
    SqlBackend,
    SqlTextCompiler,
    TextPart,
)
from python_sift.backends.sql.postgres_vectors import score as exact_score
from python_sift.backends.sql.postgres_words import IndexedWords
from python_sift.display import highlight
from python_sift.exceptions import ConfigurationError, DocumentError
from python_sift.query import spelling, typos
from python_sift.query.facets import CalendarInterval, HistogramFacet
from python_sift.query.nodes import (
    Autocomplete,
    FieldBoost,
    Fuzzy,
    Match,
    Nearest,
    Node,
    Operator,
    Phrase,
    Similarity,
    TextNode,
)
from python_sift.query.ranking import DistanceBoost, ValueBoost
from python_sift.results import Results
from python_sift.schema.fields import Field, ListField, VectorField
from python_sift.schema.index import Document
from python_sift.text import languages
from python_sift.text.pipeline import tokens
from python_sift.text.words import WORD, words

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

_FIELD_GAP = "'|':100"
"""Between two fields' text vectors: a lexeme no query has (searches use
words), 100 positions on, so phrases and proximity never span two fields."""
_RANGED = NUMERIC | {"date", "datetime"}
_HEADLINE_OPTIONS = (
    f"StartSel={highlight.START}, StopSel={highlight.END}, HighlightAll=true"
)
_TYPO_SHARE = 0.5
"""What a word with typos counts for against one spelled right."""
_BY_LENGTH = 1 | 2 | 8 | 16
"""The normalization flags that look at the whole vector, not only at the
lexemes asked for."""
_LEXEME_WEIGHT = 0.1
"""What PostgreSQL's ranking functions count an unlabelled lexeme (D) for."""
_OWN_WEIGHTS = f"{{{_LEXEME_WEIGHT}, 0, 0, 0}}"
"""For fields with an analyzer: repeats that it removes are labelled C."""
# pgvector operator and the score (higher is closer) it becomes.
_VECTOR_OPERATORS = {
    Similarity.COSINE: ("<=>", lambda d: 1 - d / 2),
    Similarity.DOT_PRODUCT: ("<#>", lambda d: (1 - d) / 2),
    Similarity.L2: ("<->", lambda d: 1 / (1 + sa.func.power(d, 2))),
}
_VECTOR_OPCLASSES = {
    Similarity.COSINE: "vector_cosine_ops",
    Similarity.DOT_PRODUCT: "vector_ip_ops",
    Similarity.L2: "vector_l2_ops",
}


class Vector(UserDefinedType[Any]):
    """pgvector's ``vector`` type, without depending on the pgvector package."""

    cache_ok = True

    def __init__(self, dims: int | None = None) -> None:
        self.dims = dims

    def get_col_spec(self, **kw: Any) -> str:
        return "vector" if self.dims is None else f"vector({self.dims})"


def _has_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, Mapping):
        return any(_has_nul(key) or _has_nul(item) for key, item in value.items())
    if isinstance(value, list | tuple):
        return any(_has_nul(item) for item in value)
    return False


def _key(name: str) -> Any:
    # Field names are inlined, not bound, so query expressions match the
    # expression indexes from setup(). They're Python identifiers, checked
    # here because they enter the SQL text (sub-fields add dots: "author.name").
    if not all(part.isidentifier() for part in name.split(".")):
        raise ValueError(f"Invalid field name {name!r}.")
    return sa.literal_column(f"'{name}'")


def _regconfig(config: str) -> Expr:
    return sa.cast(sa.literal(config, sa.Text()), pg.REGCONFIG)


def _joined(vectors: Sequence[Expr]) -> Expr:
    """Fields' vectors as one, ``_FIELD_GAP`` apart."""
    gap = sa.cast(sa.literal(_FIELD_GAP, sa.Text()), pg.TSVECTOR)
    joined = vectors[0]
    for vector in vectors[1:]:
        joined = joined.op("||", return_type=pg.TSVECTOR())(gap).op(
            "||", return_type=pg.TSVECTOR()
        )(vector)
    return joined


def _paired(parts: Iterable[Expr], operator: str) -> Expr:
    """``parts`` joined two by two: one after the other, a search of hundreds
    of words nests deeper than SQLAlchemy can compile."""
    left = list(parts)
    while len(left) > 1:
        left = [
            pair[0].op(operator)(pair[1]).self_group() if len(pair) == 2 else pair[0]
            for pair in batched(left, 2)
        ]
    return left[0]


def _any(queries: Iterable[Expr]) -> Expr:
    return sa.cast(_paired(queries, "||"), pg.TSQUERY)


def _all(queries: Iterable[Expr]) -> Expr:
    return sa.cast(_paired(queries, "&&"), pg.TSQUERY)


def _tsquery(text: str) -> Expr:
    return sa.cast(sa.literal(text, sa.Text()), pg.TSQUERY)


def _word_query(config: Expr, word: str, typing: bool = False) -> Expr:
    """``word`` as a lexeme and, while still ``typing`` it, as a prefix
    (``'trai':*``). The lexeme also matches the prefix, so a whole word ranks
    first. Words are letters, digits and marks (``WORD``): quoting is safe."""
    lexeme = sa.func.plainto_tsquery(config, word)
    if not typing:
        return lexeme
    return _any([lexeme, sa.func.to_tsquery(config, f"'{word}':*")])


def _matches(vector: Expr, query: Expr) -> Condition:
    return vector.op("@@", is_comparison=True)(query)


def _any_word(config: Expr, found: Iterable[str]) -> Expr:
    """A query for any of ``found``, as one value however many there are.
    They are letters, digits and marks (``WORD``): quoting them is safe."""
    return sa.func.to_tsquery(config, " | ".join(f"'{word}'" for word in found))


@dataclass(frozen=True)
class Headlines:
    """Highlights of what any of ``queries`` (a tsquery per text search
    configuration) matches."""

    compiler: "TextCompiler"
    queries: tuple[Callable[[Expr], Expr], ...]

    def __call__(self, name: str) -> Expr:
        if name in self.compiler.analyses:
            # Marked in Python, from the original text (``_execute``).
            return sa.cast(sa.null(), sa.Text())
        config = self.compiler.config(name)
        return sa.func.ts_headline(
            config,
            sa.func.coalesce(self.compiler.backend.scalar(name), ""),
            _any(query(config) for query in self.queries),
            _HEADLINE_OPTIONS,
        )

    def __or__(self, other: "Headlines") -> "Headlines":
        return Headlines(self.compiler, self.queries + other.queries)


class TextCompiler(SqlTextCompiler["PostgresBackend"]):
    """Text nodes as a ``tsvector`` match, a rank and a headline query."""

    def __init__(
        self, backend: "PostgresBackend", index: type["Index"], candidates: Condition
    ) -> None:
        super().__init__(backend, index, candidates)
        self.analyses = analysis.for_index(index)
        """The fields with an analyzer: their queries come from ``Typed``."""

    def config(self, name: str | None = None) -> Expr:
        """A field's text search configuration: its language's, else the
        backend's ``config``."""
        return _regconfig(self.backend.config_for(self.index, name))

    def _vector(self, name: str) -> Expr:
        if name in self.analyses:
            return self._own_tokens(self.analyses[name].tag)
        return sa.func.to_tsvector(
            self.config(name), sa.func.coalesce(self.backend.scalar(name), "")
        )

    def _own_tokens(self, tag: str) -> Expr:
        """The stored vector with only the tokens that start with ``tag``:
        the text can't be analysed again in SQL."""
        table = self.backend.table
        lexeme = (
            sa.func.unnest(sa.func.tsvector_to_array(table.c.search))
            .table_valued(sa.column("lexeme", sa.Text()))
            .render_derived()
        )
        others = (
            sa.select(lexeme.c.lexeme)
            .select_from(lexeme)
            .where(sa.func.left(lexeme.c.lexeme, len(tag)) != tag)
            .correlate(table)
        )
        return sa.func.ts_delete(
            table.c.search, sa.func.array(others.scalar_subquery()), type_=pg.TSVECTOR()
        )

    def _typed(self, node: TextNode, *, prefix_last: bool = False) -> analysis.Typed:
        """The text as the searched fields with an analyzer read it."""
        chosen = {
            b.field: self.analyses[b.field]
            for b in self.fields_of(node)
            if b.field in self.analyses
        }
        return analysis.Typed(node.text, chosen, prefix_last=prefix_last)

    def _configs(self, node: TextNode) -> list[str]:
        """The text search configurations of the searched fields, without
        those that have an analyzer."""
        return sorted(
            {
                self.backend.config_for(self.index, b.field)
                for b in self.fields_of(node)
                if b.field not in self.analyses
            }
        )

    def _text(
        self,
        node: Match | Phrase | Autocomplete | Fuzzy,
        query_in: Callable[[Expr], Expr],
        own: Expr | None,
        ranks: Mapping[str, analysis.Weighted],
    ) -> TextPart:
        """``query_in(config)`` builds the query in one configuration: each
        field is matched with a query analysed as it was. For the fields with
        an analyzer, ``own`` finds and ``ranks`` has what ranks each."""
        worded = WORD.search(node.text) is not None
        queries = [
            query_in(_regconfig(config)) for config in self._configs(node) if worded
        ]
        if own is not None:
            queries.append(own)
        if not queries:
            return self.empty()
        rank = sa.literal(0.0)
        for boost in self.fields_of(node):
            if boost.field not in self.analyses:
                if worded:
                    rank += boost.boost * self._rank(
                        self._vector(boost.field), query_in(self.config(boost.field))
                    )
            else:
                rank += self._own_rank(boost, ranks[boost.field])
        return TextPart(
            self._found(_any(queries), node.fields),
            rank,
            Headlines(self, (query_in,)) if worded else None,
        )

    def _rank(self, vector: Expr, query: Expr) -> Expr:
        rank = getattr(sa.func, self.backend.rank)
        return rank(vector, query, self.backend.rank_normalization)

    def _own_rank(self, boost: FieldBoost, ranks: analysis.Weighted) -> Expr:
        """The rank of a field with an analyzer. Its tokens are its own, so
        the stored vector will do, unless the field's length matters."""
        vector = self.backend.table.c.search
        if self.backend.rank_normalization & _BY_LENGTH:
            vector = self._vector(boost.field)
        rank = getattr(sa.func, self.backend.rank)
        found = sa.literal(0.0)
        for query, share in ranks:
            found += share * rank(
                sa.literal_column(f"CAST('{_OWN_WEIGHTS}' AS real[])"),
                vector,
                _tsquery(query),
                self.backend.rank_normalization,
            )
        return boost.boost * found

    def _searched(self, chosen: tuple[FieldBoost, ...]) -> Expr:
        """The vector of the ``chosen`` fields; the stored one when there are
        none, or when each has tokens of its own there."""
        if all(b.field in self.analyses for b in chosen):
            return self.backend.table.c.search
        return _joined([self._vector(b.field) for b in chosen])

    def _found(self, query: Expr, chosen: tuple[FieldBoost, ...]) -> Condition:
        """Rows ``query`` matches, in the ``chosen`` fields if there are any."""
        # The stored vector holds every searchable field, each in its
        # configuration, and has the GIN index.
        stored = self.backend.table.c.search
        condition = _matches(stored, query)
        vector = self._searched(chosen)
        if vector is stored:
            return condition
        # Only the chosen fields count: their own vectors, joined like the
        # stored one, decide among the rows the index found. Fields outside
        # the stored vector can't use it.
        narrowed = _matches(vector, query)
        searchable = {b.field for b in self.default_fields}
        if all(b.field in searchable for b in chosen):
            return sa.and_(condition, narrowed)
        return narrowed

    @handles(Match)
    def match(self, node: Match) -> TextPart:
        words = WORD.findall(node.text)
        every = node.operator is Operator.AND

        def query_in(config: Expr) -> Expr:
            if not node.prefix_last:
                if every:
                    return sa.func.plainto_tsquery(config, node.text)
                return _any(_word_query(config, word) for word in words)
            *complete, typing = words
            last = _word_query(config, typing, typing=True)
            if every:
                if not complete:
                    return last
                before = sa.func.plainto_tsquery(config, " ".join(complete))
                return _all([before, last])
            return _any([*(_word_query(config, word) for word in complete), last])

        typed = self._typed(node, prefix_last=node.prefix_last)
        own = (
            self._every(node, typed)
            if every
            else self._own(map(typed.words, typed.analyses))
        )
        part = self._text(node, query_in, own, self._ranks(typed))
        if node.at_least is None or not node.strict:
            return part
        return replace(
            part, condition=sa.and_(part.condition, self._enough_words(node, typed))
        )

    def _anywhere(self, node: TextNode, typed: analysis.Typed, n: int) -> Expr:
        """Word ``n`` of the search in any of its fields, as each reads it."""
        unit = typed.units[n]
        queries = []
        if unit.word is not None:
            queries = [
                _word_query(_regconfig(config), unit.word, typed.is_typing(unit))
                for config in self._configs(node)
            ]
        if own := typed.unit(n):
            queries.append(_tsquery(own))
        return _any(queries)

    @staticmethod
    def _own(queries: Iterable[str]) -> Expr | None:
        """What any of ``queries`` finds; ``None`` if they are all empty."""
        found = analysis.any_of(queries)
        return _tsquery(found) if found else None

    @staticmethod
    def _ranks(typed: analysis.Typed) -> dict[str, analysis.Weighted]:
        return {name: typed.ranks(name) for name in typed.analyses}

    @staticmethod
    def _of_these(typed: analysis.Typed, names: list[str]) -> Expr:
        """Any word in one of the fields ``names``."""
        return _tsquery(analysis.any_of(map(typed.words, names)))

    def _every(self, node: TextNode, typed: analysis.Typed) -> Expr | None:
        """All words, each in whichever field has it; ``None`` without fields
        with an analyzer that read any.

        Fields can leave out different words (stopwords). The words of one
        field are enough where it has any of them: "the lamp" is found by
        "lamp" in a field without "the", but not by another field's "lamp".
        """
        ways = [_tsquery(typed.at_once)] if typed.at_once else []
        groups = typed.kept()
        if not groups:
            return _any(ways) if ways else None
        for units, names in groups.items():
            needed = [self._anywhere(node, typed, n) for n in units]
            if len(units) < len(typed.units):
                needed.append(self._of_these(typed, names))
            ways.append(_all(needed))
        words = [(n, unit.word) for n, unit in enumerate(typed.units) if unit.word]
        for name in self._configs(node) if words else ():
            config = _regconfig(name)
            needed = []
            for n, word in words:
                lexeme = sa.func.plainto_tsquery(config, word)
                # An empty query, a stopword's, adds nothing to the others.
                needed.append(
                    sa.case(
                        (sa.func.numnode(lexeme) == 0, lexeme),
                        else_=self._anywhere(node, typed, n),
                    )
                )
            own = (
                _word_query(config, word, typed.is_typing(typed.units[n]))
                for n, word in words
            )
            ways.append(_all([*needed, _any(own)]))
        return _any(ways)

    def _enough_words(self, node: Match, typed: analysis.Typed) -> Condition:
        """At least ``node.words_needed()`` of the words in the searched
        fields, each counted once whichever field or configuration has it.

        As in ``_every()``, the words that one field reads are enough where it
        has any of them: "the garden" is one word to a field without "the".
        """
        vector = self._searched(node.fields)

        def has(n: int) -> Expr:
            found = _matches(vector, self._anywhere(node, typed, n))
            return sa.cast(found, sa.Integer())

        ways = []
        if typed.at_once:
            ways.append(_matches(vector, _tsquery(typed.at_once)))
        for units, names in typed.kept().items():
            enough = _paired(map(has, units), "+") >= node.words_needed(len(units))
            own = _matches(vector, self._of_these(typed, names))
            ways.append(sa.and_(own, enough))
        words = [(n, unit.word) for n, unit in enumerate(typed.units) if unit.word]
        for name in self._configs(node) if words else ():
            config = _regconfig(name)
            read = [
                sa.func.numnode(sa.func.plainto_tsquery(config, word)) > 0
                for _, word in words
            ]
            kept = _paired((sa.cast(one, sa.Integer()) for one in read), "+")
            found = _paired(
                (
                    sa.case((one, has(n)), else_=0)
                    for one, (n, _) in zip(read, words, strict=True)
                ),
                "+",
            )
            needed = sa.case(
                {n: node.words_needed(n) for n in range(1, len(words) + 1)},
                value=kept,
                else_=len(words) + 1,
            )
            own = _any(
                _word_query(config, word, typed.is_typing(typed.units[n]))
                for n, word in words
            )
            ways.append(sa.and_(_matches(vector, own), found >= needed))
        return sa.or_(sa.false(), *ways)

    @handles(Phrase)
    def phrase(self, node: Phrase) -> TextPart:
        typed = self._typed(node)
        return self._text(
            node,
            lambda config: sa.func.phraseto_tsquery(config, node.text),
            self._own(map(typed.phrase, typed.analyses)),
            self._ranks(typed),
        )

    @handles(Autocomplete)
    def autocomplete(self, node: Autocomplete) -> TextPart:
        """All words as lexemes, the last as a prefix (``'vi':*``).

        Words are letters, digits and marks (``WORD``), so quoting them can't
        inject tsquery syntax.
        """
        terms = " & ".join(f"'{word}'" for word in WORD.findall(node.text))
        typed = self._typed(node, prefix_last=True)
        return self._text(
            node,
            lambda config: sa.func.to_tsquery(config, f"{terms}:*"),
            self._every(node, typed),
            self._ranks(typed),
        )

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> TextPart:
        return self._alike(node) if self.backend.fuzzy else self._despite_typos(node)

    def _despite_typos(self, node: Fuzzy) -> TextPart:
        """The words as ``Match`` finds them, and the index's words within
        their typos, which count half. Fields with an analyzer compare their
        own tokens."""
        rules = typos.for_search(self.index, node) or typos.AUTO
        words = dict(rules.per_word(node.text))
        typed = self._typed(node)
        tokens = {
            field.tag + token: rules.edits(token)
            for name, field in typed.analyses.items()
            for term in typed.terms[name]
            for token in term.tokens()
        }
        plain = words if self._configs(node) else {}
        near = self.backend.words.near(
            self.index._meta.name,
            {word: n for word, n in {**plain, **tokens}.items() if n},
        )
        found = sorted(set(words).union(*(near.get(word, ()) for word in plain)))

        def query_in(config: Expr) -> Expr:
            return _any_word(config, found)

        # Fields' tags can be as close to each other as words with a typo.
        alike = {
            name: {
                token.removeprefix(field.tag): {
                    other.removeprefix(field.tag)
                    for other in near.get(token, ())
                    if other.startswith(field.tag) and other not in tokens
                }
                for token in tokens
                if token.startswith(field.tag)
            }
            for name, field in typed.analyses.items()
        }
        ranks = {
            name: [*typed.ranks(name), *self._typos_rank(field, alike[name])]
            for name, field in typed.analyses.items()
        }
        own = self._own(typed.words(name, alike[name]) for name in typed.analyses)
        part = self._text(node, query_in, own, ranks)
        if len(found) == len(words):
            return part
        rank = sa.literal(0.0)
        for boost in self.fields_of(node):
            if boost.field not in self.analyses:
                rank += boost.boost * self._typo_rank(boost.field, words, found)
            else:
                rank += self._own_rank(boost, ranks[boost.field])
        return replace(part, rank=rank)

    def _typos_rank(
        self, field: analysis.FieldAnalysis, alike: Mapping[str, set[str]]
    ) -> analysis.Weighted:
        """What ranks the stored tokens that are ``alike`` the typed ones."""
        found = sorted(set().union(*alike.values()))
        if not found:
            return []
        share = _TYPO_SHARE
        if self.backend.rank == "ts_rank":
            # As in _typo_rank(): only the typed tokens divide the rank.
            share *= len(found) / len(alike)
        return [(field.ranking(found), share)]

    def _typo_rank(self, name: str, typed: Iterable[str], found: list[str]) -> Expr:
        """The rank of ``found`` in a field, with those not ``typed`` counting
        for ``_TYPO_SHARE``: the lexemes spelled right are labelled A."""
        config = self.config(name)
        right = sa.func.to_tsvector(config, " ".join(typed))
        labelled = sa.func.setweight(
            self._vector(name),
            sa.literal_column("'A'"),
            sa.func.tsvector_to_array(right),
        )
        weights = f"{{{_TYPO_SHARE * _LEXEME_WEIGHT}, 0, 0, {_LEXEME_WEIGHT}}}"
        rank = getattr(sa.func, self.backend.rank)(
            sa.literal_column(f"CAST('{weights}' AS real[])"),
            labelled,
            _any_word(config, found),
            self.backend.rank_normalization,
        )
        if self.backend.rank != "ts_rank":
            return rank
        # ts_rank divides by the number of lexemes asked for. Only the typed
        # ones should count, so that a word's score doesn't drop with every
        # word that happens to look like it.
        asked = sa.func.length(sa.func.to_tsvector(config, " ".join(found)))
        return rank * asked / sa.func.greatest(sa.func.length(right), 1)

    def documents_with(self, asked: list[str], names: list[str]) -> sa.Select[str, int]:
        """Each of the ``asked`` words with how many documents a search for
        it finds in the fields ``names``.

        A word that a field's configuration leaves out (a stopword) finds
        nothing, but isn't misspelled either: it counts as in every document.
        """
        own = {name: self.analyses[name] for name in names if name in self.analyses}
        # What the fields with an analyzer make of each word: an empty query
        # where one of them leaves it out.
        queries_of_own = []
        for one in asked if own else ():
            typed = analysis.Typed(one, own)
            found = [typed.words(name) for name in own]
            queries_of_own.append(analysis.any_of(found) if all(found) else "")
        columns = [asked, *([queries_of_own] if own else [])]
        word = (
            sa.func.unnest(*(sa.literal(c, pg.ARRAY(sa.Text())) for c in columns))
            .table_valued(
                *(sa.column(c, sa.Text()) for c in ("word", "own")[: len(columns)])
            )
            .render_derived()
        )
        configs = sorted(
            {
                self.backend.config_for(self.index, name)
                for name in names
                if name not in own
            }
        )
        queries: list[Expr] = [
            sa.func.plainto_tsquery(_regconfig(config), word.c.word)
            for config in configs
        ]
        if own:
            queries.append(sa.cast(word.c.own, pg.TSQUERY))
        searchable = {b.field for b in self.default_fields}
        chosen = () if set(names) == searchable else tuple(map(FieldBoost, names))
        table = self.backend.table
        documents = (
            sa.select(sa.func.count())
            .select_from(table)
            .where(table.c.index_name == self.index._meta.name)
        )
        matching = documents.where(self._found(_any(queries), chosen))
        return sa.select(
            word.c.word,
            sa.case(
                (
                    sa.or_(*(sa.func.numnode(query) == 0 for query in queries)),
                    documents.scalar_subquery(),
                ),
                else_=matching.correlate(word).scalar_subquery(),
            ),
        )

    def _alike(self, node: Fuzzy) -> TextPart:
        """Trigram word similarity (pg_trgm), so misspellings still match.

        Uses pg_trgm's ``word_similarity_threshold`` (0.6 by default), which
        has no count of typos: with typo rules, a word that may have none
        (too short, kept exact, with digits) must be there as typed, and
        the others match by similarity.
        """
        fields = self.fields_of(node)
        if not fields:
            return self.empty()
        values = [sa.func.coalesce(self.backend.scalar(b.field), "") for b in fields]
        rules = typos.for_search(self.index, node)
        pieces = [(node.text, 1)] if rules is None else rules.per_word(node.text)
        if not pieces:
            return self.empty()

        def found(word: str, edits: int, value: Any) -> Any:
            if edits:
                return sa.literal(word, sa.Text()).op("<%", is_comparison=True)(value)
            return value.op("~*", is_comparison=True)(rf"\m{re.escape(word)}\M")

        condition = sa.or_(
            *(found(word, edits, value) for word, edits in pieces for value in values)
        )
        rank = sum(
            (
                boost.boost
                * sa.func.word_similarity(sa.literal(word, sa.Text()), value)
                for word, _edits in pieces
                for boost, value in zip(fields, values, strict=True)
            ),
            start=sa.literal(0.0),
        )
        return TextPart(condition, rank)

    @handles(Nearest)
    def nearest(self, node: Nearest) -> TextPart:
        """The k closest among the filtered documents.

        With pgvector, read from ``data`` with the same expression as the
        per-index HNSW index, so the planner can use it.
        """
        declared = self.index.get_field(node.field)
        assert isinstance(declared, VectorField)
        if not self.backend.vectors:
            stored = self.backend.table.c.data.op("->", return_type=pg.JSONB())(
                _key(node.field)
            )
            present = sa.func.jsonb_typeof(stored) == "array"
            # A boolean query can rank rows without a vector too.
            value = exact_score(
                sa.case((present, stored)), node.vector, declared.similarity
            )
            return self.closest(node.k, present, value.desc(), value)
        operator, score = _VECTOR_OPERATORS[declared.similarity]
        query = "[" + ",".join(repr(x) for x in node.vector) + "]"
        distance = self.backend.vector(node.field, declared).op(
            operator, return_type=sa.Float()
        )(sa.cast(sa.literal(query, sa.Text()), Vector()))
        present = self.backend.has_value(node.field, False)
        return self.closest(node.k, present, distance, score(distance))


class PostgresBackend(SqlBackend):
    family = "postgres"
    dialect_name = "postgresql"
    async_capable = True
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_MINIMUM_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_KEYWORD_VALUES,
                Feature.TEXT_LANGUAGE,
                Feature.TEXT_STEMMING,
                Feature.RANKING_PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO_DISTANCE,
                Feature.RANKING_BOOST,
                Feature.RANKING_BOOST_IF,
                Feature.RANKING_BOOST_SCORE,
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_ANALYZE,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.PAGINATION_CURSOR,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
            }
        ),
        # Typos are counted by sift, among the words of the index.
        emulated=frozenset(
            {
                Feature.FACET_SEARCH,
                Feature.TEXT_ANALYZERS,
                Feature.TEXT_FUZZY,
                Feature.TEXT_SUGGEST,
                Feature.TEXT_TYPO_RULES,
                Feature.TEXT_TYPO_PER_SEARCH,
                Feature.TEXT_TYPO_EXACT_WORDS,
                Feature.VECTOR_NEAREST,
            }
        ),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.config: str = self.options.get("config", "english")
        self.rank: str = self.options.get("rank", "ts_rank")
        if self.rank not in ("ts_rank", "ts_rank_cd"):
            raise ConfigurationError(
                f"OPTIONS['rank'] is 'ts_rank' or 'ts_rank_cd', not {self.rank!r}."
            )
        self.rank_normalization: int = int(self.options.get("rank_normalization", 0))
        if not 0 <= self.rank_normalization <= 63:
            raise ConfigurationError(
                "OPTIONS['rank_normalization'] is a sum of PostgreSQL's "
                "normalization flags (0 to 63)."
            )
        vector_index = dict(self.options.get("vector_index", {}))
        unknown = set(vector_index) - {"m", "ef_construction", "ef_search"}
        if unknown:
            raise ConfigurationError(
                f"OPTIONS['vector_index'] takes m, ef_construction and ef_search, "
                f"not {', '.join(sorted(unknown))}."
            )
        self.hnsw_build: dict[str, int] = {
            key: int(vector_index[key])
            for key in ("m", "ef_construction")
            if key in vector_index
        }
        self.ef_search: int | None = (
            int(vector_index["ef_search"]) if "ef_search" in vector_index else None
        )
        self.fuzzy: bool = self.options.get("fuzzy", False)
        self.words = IndexedWords(self.metadata, f"{self.table_name}_words", self.run)
        # pg_trgm compares how alike words look; it counts no typos.
        self.approximate_typos = self.fuzzy
        self.vectors: bool = self.options.get("vectors", False)
        self._iterative: bool | None = None
        # pg_trgm does these itself; the typo rules stay sift's.
        extra = {Feature.TEXT_FUZZY, Feature.TEXT_SUGGEST} if self.fuzzy else set()
        if self.vectors:
            extra.add(Feature.VECTOR_NEAREST)
        if extra:
            features = type(self).features
            self.features = replace(
                features,
                supported=features.supported | extra,
                emulated=features.emulated - extra,
            )

    def build_table(self, metadata: sa.MetaData) -> sa.Table:
        name = self.table_name
        table = sa.Table(
            name,
            metadata,
            sa.Column("index_name", sa.Text(), primary_key=True),
            sa.Column("doc_id", sa.Text(), primary_key=True),
            sa.Column("data", pg.JSONB(), nullable=False),
            sa.Column("search", pg.TSVECTOR(), nullable=False),
        )
        sa.Index(f"{name}_search", table.c.search, postgresql_using="gin")
        sa.Index(
            f"{name}_data",
            table.c.data,
            postgresql_using="gin",
            postgresql_ops={"data": "jsonb_path_ops"},
        )
        return table

    def scalar(self, name: str) -> Expr:
        return self.table.c.data.op("->>", return_type=sa.Text())(_key(name))

    def list_values(self, name: str) -> TableValuedAlias:
        return sa.func.jsonb_array_elements_text(
            self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        ).table_valued("value")

    def element_values(self, name: str) -> TableValuedAlias:
        return sa.func.jsonb_array_elements(
            self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        ).table_valued(sa.column("value", pg.JSONB()))

    def element_value(self, element: Expr, attr: str) -> Expr:
        return element.op("->>", return_type=sa.Text())(_key(attr))

    def vector(self, name: str, declared: VectorField) -> Expr:
        # ->> turns both absent keys and legacy JSON nulls into SQL NULL.
        return sa.cast(self.scalar(name), Vector(declared.dims))

    def cast(self, expr: Expr, declared: Field[Any]) -> Expr:
        if declared.type_name in NUMERIC:
            return sa.cast(expr, sa.Numeric())
        if declared.type_name == "boolean":
            return sa.cast(expr, sa.Boolean())
        return expr

    def equals(self, index: type["Index"], name: str, value: Any) -> Condition | None:
        declared = index.get_field(name)
        inner = declared.element
        if inner.type_name == "decimal":
            return None  # "1.50" and "1.5" are equal numbers but not equal JSON
        encoded = inner.to_json(value)
        document = [encoded] if isinstance(declared, ListField) else encoded
        # Containment, so the GIN index on data serves equality filters.
        return self.table.c.data.op("@>", is_comparison=True)(
            sa.cast(sa.literal(json.dumps({name: document}), sa.Text()), pg.JSONB())
        )

    def has_value(self, name: str, is_list: bool) -> Condition:
        if is_list:
            value = self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
            return sa.func.jsonb_array_length(value) > 0
        return self.scalar(name).is_not(None)

    def starts_with(self, expr: Expr, prefix: str) -> Condition:
        return expr.startswith(prefix, autoescape=True)

    def coordinates(self, name: str) -> tuple[Expr, Expr]:
        point = self.table.c.data.op("->", return_type=pg.JSONB())(_key(name))
        return (
            sa.cast(point.op("->>", return_type=sa.Text())("lat"), sa.Float()),
            sa.cast(point.op("->>", return_type=sa.Text())("lon"), sa.Float()),
        )

    def distance_km(self, name: str, lat: float, lon: float) -> Expr:
        point_lat, point_lon = self.coordinates(name)
        f = sa.func
        chord = f.sqrt(
            f.power(f.sin(f.radians(point_lat - lat) / 2), 2)
            + f.cos(f.radians(lat))
            * f.cos(f.radians(point_lat))
            * f.power(f.sin(f.radians(point_lon - lon) / 2), 2)
        )
        # Clamp rounding at antipodes. PostgreSQL's least(NULL, 1) would
        # give a missing point the maximum distance instead of NULL.
        return 6371.0 * 2 * f.asin(sa.case((chord > 1, 1.0), else_=chord))

    def compile_text(
        self, index: type["Index"], node: Node, candidates: Condition
    ) -> tuple[TextPart, sa.FromClause]:
        return TextCompiler(self, index, candidates).compile(node), self.table

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> Results[I]:
        results = super()._execute(index, spec)
        analyses = analysis.for_index(index) if spec.query is not None else {}
        if analyses.keys().isdisjoint(spec.highlight):
            return results
        assert spec.query is not None

        def forgiven(node: Fuzzy) -> typos.Typos | None:
            # pg_trgm counts no typos to mark by.
            if self.fuzzy:
                return None
            return typos.for_search(index, node) or typos.AUTO

        markers = {
            name: analysis.Marker(analyses[name], spec.query, forgiven)
            for name in spec.highlight
            if name in analyses
        }
        words = highlight.Typed.of(spec.query)
        hits = []
        for hit in results.hits:
            marked = {
                name: tuple(
                    fragment
                    for text in marker.mark(hit.doc._data.get(name))
                    for fragment in highlight.fragments(text, spec.snippets, words)
                )
                for name, marker in markers.items()
            }
            found = {**hit.highlights, **marked}
            highlights = {
                name: found[name] for name in spec.highlight if found.get(name)
            }
            hits.append(replace(hit, highlights=highlights))
        return replace(results, hits=tuple(hits))

    def before_search(self, spec: "SearchSpec") -> None:
        # HNSW scans stop after ef_search candidates, so a filtered search
        # could return fewer than k hits. Iterative scans (pgvector 0.8+)
        # keep scanning until enough rows pass the filters.
        if not self.vectors or find_nearest(spec.query) is None:
            return
        if self.iterative_scans():
            self.run(sa.text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        if self.ef_search is not None:
            self.run(sa.text(f"SET LOCAL hnsw.ef_search = {self.ef_search:d}"))

    def iterative_scans(self) -> bool:
        if self._iterative is None:
            rows = self.run(
                sa.text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            version = (
                tuple(int(part) for part in rows[0][0].split(".")[:2]) if rows else ()
            )
            self._iterative = version >= (0, 8)
        return self._iterative

    def boost_factor(self, index: type["Index"], boost: ValueBoost) -> Expr:
        if isinstance(boost, DistanceBoost):
            distance = self.distance_km(boost.field, *boost.origin)
            # PostgreSQL raises on underflow instead of rounding a distant
            # point's lift to zero. Test the distance before dividing, too.
            decay = sa.func.power(0.5, distance / boost.half_life_km)
            return sa.case(
                (distance <= 1022 * boost.half_life_km, boost.weight * decay)
            )
        value = self.scalar(boost.field)
        if boost.half_life is None:
            number = sa.func.greatest(sa.cast(value, sa.Float()), 0.0)
            return boost.weight * sa.func.ln(1 + number)
        # Dates and naive datetimes are UTC, as everywhere in sift (aware
        # ones are stored in UTC), whatever the session's time zone.
        moment = sa.func.timezone("UTC", sa.cast(value, sa.DateTime()))
        age = sa.func.extract("epoch", sa.func.now()) - sa.func.extract("epoch", moment)
        # Guard before greatest(): PostgreSQL ignores NULL arguments there
        # and raises on underflow for very old dates.
        decay = sa.func.power(0.5, sa.func.greatest(age, 0.0) / boost.half_life)
        return sa.case((age <= 1022 * boost.half_life, boost.weight * decay))

    def null_score(self) -> Expr:
        return sa.cast(sa.null(), sa.Float())

    def setup(self, index: type["Index"]) -> None:
        with self.connection.atomic():
            if self.fuzzy:
                self.run(sa.text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
            if self.vectors:
                self.run(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
            self.run(CreateTable(self.table, if_not_exists=True))
            for table_index in self.table.indexes:
                self.run(CreateIndex(table_index, if_not_exists=True))
            if not self.fuzzy:
                self.words.setup()
            expected = self.field_indexes(index)
            # A changed field (type, sortability, vector options) gets an
            # index under a new name; the old one would only cost writes.
            names = {field_index.name for field_index in expected}
            quote = self.connection.dialect.identifier_preparer.quote
            for (existing,) in self.run(
                sa.text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = current_schema() AND tablename = :table"
                ).bindparams(table=self.table_name)
            ):
                if existing.startswith(self._index_prefix(index)) and (
                    existing not in names
                ):
                    self.run(sa.text(f"DROP INDEX IF EXISTS {quote(existing)}"))
            for field_index in expected:
                self.run(CreateIndex(field_index, if_not_exists=True))

    def _index_prefix(self, index: type["Index"]) -> str:
        digest = hashlib.sha1(index._meta.name.encode()).hexdigest()
        return f"{self.table_name}_{digest[:8]}_"

    def _field_index(
        self, index: type["Index"], build: Callable[[str], sa.Index]
    ) -> sa.Index:
        """``build(name)``, named after the index it belongs to and its own
        definition, so a definition that changes gets a new name."""
        draft = build("draft")
        definition = str(CreateIndex(draft).compile(dialect=pg.dialect()))
        digest = hashlib.sha1(definition.encode()).hexdigest()
        built = build(f"{self._index_prefix(index)}{digest[:12]}")
        # Per-index, so not part of the shared table's own indexes.
        self.table.indexes.discard(draft)
        self.table.indexes.discard(built)
        return built

    def field_indexes(self, index: type["Index"]) -> list[sa.Index]:
        """Partial expression indexes for one index's range filters, sorting and vectors.

        Equality is already served by the GIN index on ``data``; these cover
        ``<``/``>``/ranges and ORDER BY on sortable and numeric/date fields.
        They're built from the same expressions queries use, so they match.
        """
        built: list[sa.Index] = []
        only_this = self.table.c.index_name == sa.literal_column(
            "'" + index._meta.name.replace("'", "''") + "'"
        )
        for name, declared in index.get_fields().items():
            if isinstance(declared, VectorField):
                if self.vectors:
                    built.append(
                        self._field_index(
                            index,
                            lambda index_name, name=name, declared=declared: (
                                self._vector_index(
                                    index_name, name, declared, only_this
                                )
                            ),
                        )
                    )
                continue
            ranged = declared.filterable and declared.type_name in _RANGED
            if isinstance(declared, ListField) or not (declared.sortable or ranged):
                continue
            built.append(
                self._field_index(
                    index,
                    lambda index_name, name=name, declared=declared: sa.Index(
                        index_name,
                        self.cast(self.scalar(name), declared),
                        postgresql_where=only_this,
                    ),
                )
            )
        return built

    def _vector_index(
        self, index_name: str, name: str, declared: VectorField, only_this: Condition
    ) -> sa.Index:
        """A partial HNSW index over one index's vectors in the shared table."""
        # Labelled, so postgresql_ops can name the expression.
        vector = self.vector(name, declared).label("vector")
        return sa.Index(
            index_name,
            vector,
            postgresql_using="hnsw",
            postgresql_ops={"vector": _VECTOR_OPCLASSES[declared.similarity]},
            postgresql_with=self.hnsw_build,
            postgresql_where=sa.and_(only_this, self.has_value(name, False)),
        )

    def config_for(self, index: type["Index"], name: str | None) -> str:
        """The text search configuration for a field: its language's, where
        PostgreSQL ships one, else ``config``."""
        declared = index.get_fields().get(name) if name is not None else None
        if declared is not None:
            found = languages.get(getattr(declared.element, "language", None))
            if found is not None and found.postgres:
                return found.postgres
        return self.config

    def check_document(self, index: type["Index"], doc: Document) -> None:
        """PostgreSQL's text and jsonb can't hold the NUL character."""
        if "\x00" in doc.id:
            raise DocumentError(
                f"The {index._meta.name} document id {doc.id!r} has a NUL "
                "character (\\x00), which PostgreSQL can't store. Use ids without one."
            )
        for name, value in doc.data.items():
            if _has_nul(value):
                raise DocumentError(
                    f"{index._meta.name}.{name} of document {doc.id!r} has a NUL "
                    "character (\\x00), which PostgreSQL can't store in text or "
                    "JSON. Remove it from the value, e.g. in prepare()."
                )

    @staticmethod
    def _text(value: Any) -> str:
        if isinstance(value, list | tuple):
            return "\n".join(str(item) for item in value if item is not None)
        return "" if value is None else str(value)

    def write(self, name: str, index: type["Index"], docs: list[Document]) -> int:
        table = self.table
        searchable = [boost.field for boost in index.searchable_fields()]
        analyses = analysis.for_index(index)
        configured = [field for field in searchable if field not in analyses]
        # One vector per field, each in its language's configuration, kept
        # apart in the stored one (see _FIELD_GAP).
        vectors = [
            sa.func.to_tsvector(
                _regconfig(self.config_for(index, field)),
                sa.bindparam(f"text_{n}", type_=sa.Text()),
            )
            for n, field in enumerate(configured)
        ] or [sa.func.to_tsvector(_regconfig(self.config), "")]
        search = _joined(vectors)
        if analyses:
            # Their tokens are tagged, so they need no gap.
            search = search.op("||", return_type=pg.TSVECTOR())(
                sa.cast(sa.bindparam("tokens", type_=sa.Text()), pg.TSVECTOR)
            )
        statement = pg.insert(table).values(
            index_name=sa.bindparam("index_name", type_=sa.Text()),
            doc_id=sa.bindparam("doc_id", type_=sa.Text()),
            data=sa.cast(sa.bindparam("data", type_=sa.Text()), pg.JSONB()),
            search=search,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.index_name, table.c.doc_id],
            set_={"data": statement.excluded.data, "search": statement.excluded.search},
        )
        vector_fields = {
            key
            for key, field in index.get_fields().items()
            if isinstance(field, VectorField)
        }

        def encoded(doc: Document) -> str:
            data = index.to_json(doc.data)
            # The partial HNSW index uses key presence. JSON null would be
            # cast to the literal text "null", which isn't a pgvector.
            for key in vector_fields:
                if data.get(key) is None:
                    data.pop(key, None)
            return json.dumps(data)

        rows = [
            {
                "index_name": name,
                "doc_id": doc.id,
                "data": encoded(doc),
                **{
                    f"text_{n}": self._text(doc.data.get(field))
                    for n, field in enumerate(configured)
                },
            }
            for doc in docs
        ]
        if analyses:
            for row, doc in zip(rows, docs, strict=True):
                row["tokens"] = " ".join(
                    field.vector(doc.data.get(key)) for key, field in analyses.items()
                )
        with self.connection.atomic():
            if not self.fuzzy:
                self.words.add(name, self._vocabulary(docs, searchable, analyses))
            return self.connection.executemany(statement, rows)

    def _vocabulary(
        self,
        docs: list[Document],
        searchable: list[str],
        analyses: Mapping[str, analysis.FieldAnalysis],
    ) -> Iterator[str]:
        """The words of ``docs`` that typed ones may be a typo of."""
        for doc in docs:
            for field in searchable:
                yield from words(self._text(doc.data.get(field)))
            for key, field in analyses.items():
                yield from field.vocabulary(doc.data.get(key))

    def remove(self, name: str, ids: list[str]) -> int:
        table = self.table
        executed = self.connection.execute(
            sa.delete(table).where(
                table.c.index_name == name,
                table.c.doc_id == sa.any_(sa.literal(ids, pg.ARRAY(sa.Text()))),
            )
        )
        return executed.rowcount

    def remove_all(self, name: str) -> int:
        table = self.table
        with self.connection.atomic():
            if not self.fuzzy:
                self.words.clear(name)
            return self.connection.execute(
                sa.delete(table).where(table.c.index_name == name)
            ).rowcount

    def replace(self, name: str, staging: str) -> None:
        table = self.table
        with self.connection.atomic():
            self.run(sa.delete(table).where(table.c.index_name == name))
            self.run(
                sa.update(table)
                .where(table.c.index_name == staging)
                .values(index_name=name)
            )
            if not self.fuzzy:
                self.words.replace(name, staging)

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        """The lexemes ``field``'s configuration makes of ``text``, in order
        (``ts_debug``), or its analyzer's tokens."""
        analyzer = index.get_field(field).element.analyzer
        if analyzer is not None:
            return list(tokens(analyzer, text, searching=False))
        rows = self.run(
            sa.text(
                "SELECT lexeme FROM ts_debug(CAST(:config AS regconfig), :text), "
                "unnest(lexemes) AS lexeme WHERE lexemes IS NOT NULL"
            ).bindparams(config=self.config_for(index, field), text=text)
        )
        return [row[0] for row in rows]

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        if self.fuzzy:
            return self._alike_words(index, words, fields)
        near = self.words.near(
            index._meta.name, {word: spelling.max_distance(word) for word in words}
        )
        asked = sorted(set(words).union(*near.values()))
        compiler = TextCompiler(self, index, sa.true())
        documents = dict(self.run(compiler.documents_with(asked, fields)))
        analyzed = [name for name in fields if name in compiler.analyses]
        for word in words if analyzed else ():
            # An analyzer can tell apart what these lowercase words don't
            # ("Lamp", "AB-12"): one that a field has is spelled right anyway.
            if word in near[word] and not documents[word]:
                documents[word] = int(self._has_word(index, word, analyzed))
        return {
            word: {found: documents[found] for found in (word, *near[word])}
            for word in words
        }

    def _has_word(self, index: type["Index"], word: str, fields: list[str]) -> bool:
        """Whether a document has ``word`` in one of ``fields`` as written,
        whatever its case. Reads the documents, so ask it of few words."""
        pattern = rf"\m{re.escape(word)}\M"
        written = sa.exists().where(
            self.table.c.index_name == index._meta.name,
            sa.or_(
                *(
                    self.scalar(name).op("~*", is_comparison=True)(pattern)
                    for name in fields
                )
            ),
        )
        return self.run(sa.select(written))[0][0]

    def _alike_words(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Indexed words similar to each typed one, by trigram similarity (pg_trgm).

        Reads the index's documents for each word, so keep it for searches
        that found little, as "did you mean" is used.
        """
        table = self.table
        text = sa.func.lower(
            sa.func.concat_ws(" ", *(self.scalar(name) for name in fields))
        )
        tokens = (
            sa.func.regexp_split_to_table(text, "[^[:alnum:]_]+")
            .table_valued("w")
            .render_derived()
        )
        found = {}
        for word in words:
            rows = self.run(
                sa.select(tokens.c.w, sa.func.count(sa.distinct(table.c.doc_id)))
                .select_from(table)
                .join(tokens, sa.true())
                .where(
                    table.c.index_name == index._meta.name,
                    tokens.c.w.op("%", is_comparison=True)(word),
                )
                .group_by(tokens.c.w)
            )
            found[word] = dict(rows)
        return found

    def facet_key(self, declared: Field[Any], value: Any) -> Any:
        return str(declared.to_json(value))  # ->> returns text

    def histogram_bucket(
        self, declared: Field[Any], facet: HistogramFacet, v: Expr
    ) -> Expr:
        if isinstance(facet.interval, CalendarInterval):
            moment = (
                sa.func.timezone("UTC", sa.cast(v, sa.DateTime(timezone=True)))
                if declared.type_name == "datetime"
                else sa.cast(v, sa.Date())
            )
            return sa.cast(sa.func.date_trunc(facet.interval.value, moment), sa.Date())
        interval = sa.literal(facet.interval, sa.Numeric())
        return sa.func.floor(sa.cast(v, sa.Numeric()) / interval) * interval

    def bucket_value(
        self, declared: Field[Any], facet: HistogramFacet, value: Any
    ) -> Any:
        if isinstance(facet.interval, CalendarInterval):
            return value
        return super().bucket_value(declared, facet, value)
