"""Synonyms by query expansion, so they work on every backend.

Rules use the common (Solr/Elasticsearch) format:

- ``tv, television, telly``: equivalents; any of them finds all of them.
- ``ipod, i-pod => ipod``: one-way; the left side is replaced by the right.

Terms may have several words (``new york, nyc``). Expansion only touches
``Match`` text; phrases, fuzzy and autocomplete queries are left as typed.
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from sift.query.nodes import (
    And,
    Hybrid,
    Match,
    Node,
    Not,
    Operator,
    Or,
    Pinned,
)

if TYPE_CHECKING:
    from sift.schema.index import Index

_WORD = re.compile(r"\w+")
MAX_TERM_WORDS = 4


def words(text: str) -> tuple[str, ...]:
    return tuple(_WORD.findall(text.lower()))


@dataclass(frozen=True)
class Synonyms:
    """Term (as a tuple of words) -> the terms a search for it should use."""

    mapping: Mapping[tuple[str, ...], tuple[tuple[str, ...], ...]] = field(
        default_factory=dict
    )

    def __bool__(self) -> bool:
        return bool(self.mapping)


class InvalidRule(ValueError):
    pass


type Source = Callable[[type["Index"]], "Synonyms"]

source: Source | None = None
"""Where backends with native synonyms get an index's rules when they set it
up or rebuild it; django-sift sets it to the admin-managed rules."""


def set_source(rules: Source | None) -> None:
    global source
    source = rules


def rules_for(index: type["Index"]) -> "Synonyms":
    return source(index) if source is not None else Synonyms()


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
        for source in sources:
            add(source, targets)
    return Synonyms({term: tuple(targets) for term, targets in mapping.items()})


def _groups(
    tokens: tuple[str, ...], synonyms: Synonyms
) -> list[tuple[tuple[str, ...], ...]]:
    """Split the query into terms (longest synonym match first), each with its alternatives."""
    groups = []
    position = 0
    while position < len(tokens):
        for size in range(min(MAX_TERM_WORDS, len(tokens) - position), 0, -1):
            term = tokens[position : position + size]
            if term in synonyms.mapping:
                groups.append(synonyms.mapping[term])
                position += size
                break
        else:
            groups.append((tokens[position : position + 1],))
            position += 1
    return groups


def expand(node: Node | None, synonyms: Synonyms) -> Node | None:
    """``node`` with the words of its ``Match`` queries expanded."""
    if node is None or not synonyms:
        return node
    if isinstance(node, Match):
        tokens = words(node.text)
        groups = _groups(tokens, synonyms)
        unchanged = (
            all(len(group) == 1 for group in groups)
            and tuple(word for group in groups for word in group[0]) == tokens
        )
        if unchanged:
            return node
        if node.operator is Operator.OR:
            # Any word may match: one query with every alternative's words.
            text = " ".join(
                dict.fromkeys(
                    word for group in groups for term in group for word in term
                )
            )
            return replace(node, text=text)
        # Every term must match, through any of its alternatives.
        return And(
            tuple(
                Or(tuple(replace(node, text=" ".join(term)) for term in group))
                if len(group) > 1
                else replace(node, text=" ".join(group[0]))
                for group in groups
            )
        )
    if isinstance(node, And):
        return And(tuple(expand(child, synonyms) or child for child in node.children))
    if isinstance(node, Or):
        return Or(tuple(expand(child, synonyms) or child for child in node.children))
    if isinstance(node, Not):
        return Not(expand(node.child, synonyms) or node.child)
    if isinstance(node, Pinned):
        return Pinned(node.ids, expand(node.query, synonyms) or node.query)
    if isinstance(node, Hybrid):
        return replace(node, text=expand(node.text, synonyms) or node.text)
    return node


def use(rules: Source) -> None:
    """Apply ``rules(index)`` to every search, without Django.

    Engines with native synonyms get the rules on setup and rebuild (and
    ``backend.set_synonyms()`` pushes changes); other backends get expanded
    queries. django-sift does this for its admin-managed rules.
    """
    from sift.backends.base.features import Feature, Support
    from sift.query.rewrite import register_rewriter

    set_source(rules)

    def apply(index: type["Index"], spec: Any, backend: Any) -> Any:
        if backend.features.support(Feature.SYNONYMS) is Support.NATIVE:
            return spec
        found = rules(index)
        return replace(spec, query=expand(spec.query, found)) if found else spec

    register_rewriter(apply)
