"""Synonyms by query expansion, so they work on every backend.

Rules use the common (Solr/Elasticsearch) format:

- ``tv, television, telly``: equivalents; any of them finds all of them.
- ``ipod, i-pod => ipod``: one-way; the left side is replaced by the right.

Terms may have several words (``new york, nyc``). Expansion only touches
``Match`` text; phrases, fuzzy and autocomplete queries are left as typed.
A last word matched as a prefix (``Match(prefix_last=True)``) stays a
prefix, and its synonyms are added as whole words.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature
from python_sift.exceptions import InvalidRule
from python_sift.query.nodes import (
    And,
    Match,
    Node,
    Operator,
    Or,
    transform,
)
from python_sift.query.rewrite import RuleSource
from python_sift.text.words import words

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MAX_TERM_WORDS = 4


@dataclass(frozen=True)
class Synonyms:
    """Term (as a tuple of words) -> the terms a search for it should use."""

    mapping: Mapping[tuple[str, ...], tuple[tuple[str, ...], ...]] = field(
        default_factory=dict
    )

    def __bool__(self) -> bool:
        return bool(self.mapping)


def pairs(synonyms: "Synonyms") -> dict[str, list[str]]:
    """The rules as ``{term: [terms it also finds]}``, the shape engines take."""
    return {
        " ".join(term): [" ".join(t) for t in targets if t != term]
        for term, targets in synonyms.mapping.items()
        if any(t != term for t in targets)
    }


def parse(rules: Iterable[str]) -> Synonyms:
    mapping: dict[tuple[str, ...], list[tuple[str, ...]]] = {}

    def add(term: tuple[str, ...], targets: Iterable[tuple[str, ...]]) -> None:
        existing = mapping.setdefault(term, [])
        existing.extend(target for target in targets if target not in existing)

    for rule in rules:
        left, arrow, right = rule.partition("=>")
        sources = [words(part) for part in left.split(",") if words(part)]
        targets = (
            [words(part) for part in right.split(",") if words(part)]
            if arrow
            else sources
        )
        if not sources or (arrow and not targets):
            raise InvalidRule(f"Not a synonym rule: {rule!r}")
        if any(len(term) > MAX_TERM_WORDS for term in (*sources, *targets)):
            raise InvalidRule(f"Terms have at most {MAX_TERM_WORDS} words: {rule!r}")
        for term in sources:
            add(term, targets)
    return Synonyms({term: tuple(targets) for term, targets in mapping.items()})


type Term = tuple[str, ...]


def _groups(tokens: Term, synonyms: Synonyms) -> list[tuple[Term, tuple[Term, ...]]]:
    """Split the query into terms (longest synonym match first), each with
    its alternatives."""
    groups: list[tuple[Term, tuple[Term, ...]]] = []
    position = 0
    while position < len(tokens):
        for size in range(min(MAX_TERM_WORDS, len(tokens) - position), 0, -1):
            term = tokens[position : position + size]
            if term in synonyms.mapping:
                groups.append((term, synonyms.mapping[term]))
                position += size
                break
        else:
            term = tokens[position : position + 1]
            groups.append((term, (term,)))
            position += 1
    return groups


def expand(node: Node | None, synonyms: Synonyms) -> Node | None:
    """``node`` with the words of its ``Match`` queries expanded."""
    if node is None or not synonyms:
        return node
    return transform(node, lambda found: _expanded(found, synonyms))


def _expanded(node: Node, synonyms: Synonyms) -> Node:
    if not isinstance(node, Match):
        return node
    tokens = words(node.text)
    groups = _groups(tokens, synonyms)
    if all(alternatives == (term,) for term, alternatives in groups):
        return node
    if node.split_join:
        from python_sift.query import spacing

        # A synonym isn't a neighbor of the word it replaces.
        original = _expanded(replace(node, split_join=False), synonyms)
        spaced = spacing.expand(node)
        return (
            Or((original, *spaced.children[1:])) if isinstance(spaced, Or) else original
        )
    if node.operator is Operator.OR:
        # Any word may match: one query with every alternative's words. A
        # last word matched as a prefix stays last, unless a one-way rule
        # replaced it.
        expanded = dict.fromkeys(
            word for _, alternatives in groups for term in alternatives for word in term
        )
        prefix_last = node.prefix_last and tokens[-1] in expanded
        if prefix_last:
            del expanded[tokens[-1]]
            expanded[tokens[-1]] = None
        return replace(node, text=" ".join(expanded), prefix_last=prefix_last)
    # Every term must match, through any of its alternatives. Only the
    # last term as typed is matched as a prefix; its synonyms are whole.
    parts: list[Node] = []
    for position, (typed, alternatives) in enumerate(groups):
        last = position == len(groups) - 1
        options = tuple(
            replace(
                node,
                text=" ".join(term),
                prefix_last=node.prefix_last and last and term == typed,
            )
            for term in alternatives
        )
        parts.append(options[0] if len(options) == 1 else Or(options))
    return And(tuple(parts))


def _apply(
    index: type["Index"], spec: "SearchSpec", synonyms: Synonyms
) -> "SearchSpec":
    return replace(spec, query=expand(spec.query, synonyms))


rules = RuleSource(Synonyms(), _apply, order=4, native=Feature.TEXT_SYNONYMS)
"""Synonyms for every search: ``synonyms.rules.use(lambda index, language: parse([...]))``.
Engines with native synonyms get them on setup and rebuild (and
``backend.set_synonyms()`` pushes changes); other backends get expanded
queries. django-sift points ``rules.source`` at its admin-managed rules."""
