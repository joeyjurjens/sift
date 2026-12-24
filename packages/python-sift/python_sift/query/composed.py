"""Text queries combined with ``&``, ``|`` and ``~`` on engines that take one
query string per search.

This module prepares the tree; ``python_sift.query.minimum`` searches its
leaves and combines what they find. Every leaf has to find exactly what it
stands for, since a hit too many under a ``~`` is a result too few:

- The engines read "any of the words" as "all of them, or fewer when that
  finds little", so those words become searches of their own.
- ``or`` typed in a search box has no equivalent there and is read by sift.
- ``~`` moves down to the leaves, so that whatever it leaves out can be
  looked up among the hits of the queries beside it.

One text over several fields (a search profile) is a single engine query and
stays one.
"""

from collections.abc import Iterator
from dataclasses import replace
from typing import TYPE_CHECKING

from python_sift.backends.hosted import analysis
from python_sift.backends.hosted.text import from_profile, served_together
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import stopwords, synonyms, syntax
from python_sift.query.nodes import (
    And,
    Autocomplete,
    Everything,
    Fuzzy,
    Match,
    Node,
    Not,
    Operator,
    Or,
    Phrase,
    TextNode,
    UserQuery,
    ValueMatch,
    transform,
)
from python_sift.text.words import WORD, words

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.schema.index import Index

_ENGINES = frozenset({"meilisearch", "typesense"})
_LEAVES = (
    Match,
    Phrase,
    Fuzzy,
    Autocomplete,
    UserQuery,
    ValueMatch,
    Everything,
    analysis.Analyzed,
)
MEILISEARCH_WORDS = 10
"""Meilisearch ignores the words of a query after these."""


def exceeds_word_limit(backend: "BaseBackend", query: Node) -> bool:
    # A quoted phrase occupies a single slot. Typed syntax has its own
    # item count in _typed_syntax(), before keyword fields are expanded.
    return backend.family == "meilisearch" and any(
        isinstance(part, Match | Fuzzy | Autocomplete)
        and _too_long(part, MEILISEARCH_WORDS)
        for part in query.walk()
    )


def needed(backend: "BaseBackend", query: Node) -> bool:
    """Whether ``query`` combines queries that the engine can't.

    Goes by the engine itself, not by ``Features``: a backend that only
    stands in for one (``behave_like``) combines them natively.
    """
    return exceeds_word_limit(backend, query) or (
        backend.family in _ENGINES
        and isinstance(query, And | Or | Not)
        and not served_together(query)
    )


def check(backend: "BaseBackend", query: Node) -> None:
    """Refuse a combination with anything but text in it."""
    if isinstance(query, And | Or):
        for child in query.children:
            check(backend, child)
    elif isinstance(query, Not):
        check(backend, query.child)
    elif query.family is not None or not isinstance(query, _LEAVES):
        raise UnsupportedFeature(
            f"{type(query).__qualname__} combined with other queries",
            backend=backend.alias,
            hint="sift combines text queries itself on this engine. Mix text and "
            "vectors with hybrid(), put conditions in filter(), and pin on top of "
            "the whole query.",
        )


def bounded(node: Node) -> bool:
    """Whether the leaves of a prepared ``node`` find all its matches.
    Otherwise some only lack a word, and every document is a candidate."""
    if isinstance(node, Or):
        return all(bounded(child) for child in node.children)
    if isinstance(node, And):
        return any(bounded(child) for child in node.children)
    return not isinstance(node, Not | Everything)


def scored(node: Node) -> bool:
    """Whether anything in a prepared ``node`` makes one match better than
    another."""
    if isinstance(node, And | Or):
        return any(scored(child) for child in node.children)
    return not isinstance(node, Not | Everything)


def combines(index: type["Index"], query: Node) -> bool:
    """Whether ``query`` combines queries, rather than being one text over
    the fields of a profile: those are searched as they are alone.

    A question for the query as given: relaxing shortens only some of a
    profile's parts.
    """
    if not isinstance(query, And | Or | Not):
        return False
    return not (isinstance(query, Or) and _is_profile(index, query))


def _is_profile(index: type["Index"], query: Or) -> bool:
    """``served_together`` after rewriting, which gives keyword and analyzed
    fields parts of their own and takes the stopwords out of the parts that
    count words."""
    text: list[TextNode] = []
    texts: set[str] = set()
    for part in query.children:
        if isinstance(part, ValueMatch):
            texts.add(part.text)
        elif isinstance(part, TextNode) and from_profile(part):
            text.append(part)
            texts.add(part.text)
        else:
            return False
    if len(texts) == 1:
        return True
    counting = {part.text for part in text if _counts_words(part)}
    typed = texts - counting
    if len(counting) != 1 or len(typed) != 1:
        return False
    (whole,) = typed
    # A profile counts words in all the parts it matches by words, or in none.
    if any(_matches_words(part) for part in text if part.text == whole):
        return False
    kept = stopwords.remove(Match(whole), stopwords.rules.for_index(index))
    assert isinstance(kept, Match)
    return counting == {kept.text}


def _matches_words(part: TextNode) -> bool:
    source = part.source if isinstance(part, analysis.Analyzed) else part
    return isinstance(source, Match)


def _counts_words(part: TextNode) -> bool:
    source = part.source if isinstance(part, analysis.Analyzed) else part
    return isinstance(source, Match) and source.at_least is not None


def prepared(backend: "BaseBackend", index: type["Index"], query: Node) -> Node:
    """``query`` with exact leaves and ``Not`` only around those."""
    left_out = stopwords.rules.for_index(index)
    return _pushed(_exact(backend, index, query, left_out), negated=False)


def _pushed(node: Node, *, negated: bool) -> Node:
    if isinstance(node, Not):
        return _pushed(node.child, negated=not negated)
    if isinstance(node, And | Or):
        children = tuple(_pushed(child, negated=negated) for child in node.children)
        return And(children) if isinstance(node, And) is not negated else Or(children)
    if not negated:
        return node
    return Or(()) if isinstance(node, Everything) else Not(node)


def _exact(
    backend: "BaseBackend", index: type["Index"], node: Node, left_out: frozenset[str]
) -> Node:
    def exact(child: Node) -> Node:
        return _exact(backend, index, child, left_out)

    most = MEILISEARCH_WORDS if backend.family == "meilisearch" else None
    if isinstance(node, And | Or):
        return replace(node, children=tuple(map(exact, node.children)))
    if isinstance(node, Not):
        return Not(exact(node.child))
    if isinstance(node, UserQuery):
        read = _typed_syntax(node, most)
        return node if read is node else exact(read)
    if isinstance(node, Autocomplete) and _too_long(node, most):
        fields = node.fields or index.autocomplete_fields()
        node = Match(node.text, fields, operator=Operator.AND, prefix_last=True)
    if isinstance(node, Match):
        return _exact_match(index, node, left_out, most)
    if isinstance(node, Fuzzy):
        return _exact_fuzzy(backend, node, left_out)
    return node


def _too_long(node: TextNode, most: int | None) -> bool:
    return most is not None and len(WORD.findall(node.text)) > most


def _exact_match(
    index: type["Index"], node: Match, left_out: frozenset[str], most: int | None
) -> Node:
    # Relaxing is up to the whole search: an engine that drops words from
    # one leaf would find other documents than the query asks for.
    node = replace(node, relax=False)
    if node.operator is Operator.AND and not _too_long(node, most):
        return node
    # On its own a stopword finds everything or nothing.
    kept = stopwords.remove(node, left_out)
    assert isinstance(kept, Match)
    count = len(WORD.findall(kept.text))
    if kept.at_least is not None:
        return kept
    if count < 2:
        # The engine may split one word further, and needs all of its parts.
        return replace(kept, operator=Operator.AND)
    if kept.operator is Operator.AND:
        return replace(kept, operator=Operator.OR, at_least=count)
    any_word = replace(kept, at_least=1)
    together = tuple(_synonym_terms(index, node))
    return Or((any_word, *together)) if together else any_word


def _synonym_terms(index: type["Index"], node: Match) -> Iterator[Match]:
    """The terms of several words in ``node`` that have synonyms. The engine
    only knows those by seeing the words together."""
    rules = synonyms.rules.for_index(index).mapping
    typed = words(node.text)
    for size in range(2, synonyms.MAX_TERM_WORDS + 1):
        for start in range(len(typed) - size + 1):
            term = tuple(typed[start : start + size])
            if term in rules:
                yield Match(" ".join(term), node.fields, operator=Operator.AND)


def _exact_fuzzy(backend: "BaseBackend", node: Fuzzy, left_out: frozenset[str]) -> Node:
    typed = WORD.findall(node.text)
    kept = [word for word in typed if word.lower() not in left_out] or typed
    if len(kept) < 2:
        return replace(node, text=" ".join(kept))
    *others, last = (replace(node, text=word) for word in kept)
    if backend.family == "meilisearch":
        # Forgives typos in every query, but reads the end of a Fuzzy one as
        # the start of a word.
        return Or(
            (
                *(Match(o.text, o.fields, operator=Operator.AND) for o in others),
                last,
            )
        )
    return Or((*others, last))


def expand_syntax(backend: "BaseBackend", query: Node) -> Node:
    """Keep the original input for rules, but never send an approximation of
    typed alternatives to an engine with only one query string."""
    if backend.family not in _ENGINES or not any(
        isinstance(node, UserQuery) for node in query.walk()
    ):
        return query
    most = MEILISEARCH_WORDS if backend.family == "meilisearch" else None

    def expand(node: Node) -> Node:
        if isinstance(node, UserQuery):
            return _typed_syntax(node, most, standalone=True)
        return node

    return transform(query, expand)


def _typed_syntax(
    node: UserQuery, most: int | None, *, standalone: bool = False
) -> Node:
    """``node`` as a tree where the engine doesn't read its syntax in full."""
    parsed = syntax.parse(node.text)
    items = len(parsed.groups) + len(parsed.excluded)
    if (
        (standalone or parsed.groups)
        and not parsed.has_or
        and (most is None or items <= most)
    ):
        return node
    tree = syntax.to_node(
        replace(parsed, excluded=()), node.fields, prefix_last=node.prefix_last
    )
    # The engines leave out words as typed. A phrase forgives no typos either.
    excluded = [
        Not(Phrase(" ".join(item.words), node.fields)) for item in parsed.excluded
    ]
    parts = (*([tree] if tree is not None else []), *excluded)
    if not parts:
        return Everything()
    return parts[0] if len(parts) == 1 else And(parts)
