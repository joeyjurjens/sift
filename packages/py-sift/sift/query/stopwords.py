"""Stopwords: common words left out of queries, so they don't match nearly everything.

Removal touches ``Match`` text only; phrases keep every word, and a query
made of nothing but stopwords is kept as typed. Engines with native
stopwords (``Feature.STOPWORDS``) get the list instead (``set_stopwords``).
"""

import re
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from sift.backends.base.features import Feature
from sift.query.nodes import Match, Node, transform
from sift.query.rewrite import RuleSource

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

_WORD = re.compile(r"\w+")


def parse(text: str | Iterable[str]) -> frozenset[str]:
    """Words from text (separated by spaces, commas or lines) or an iterable."""
    raw = text if isinstance(text, str) else " ".join(text)
    return frozenset(word.lower() for word in _WORD.findall(raw))


def remove(node: Node | None, stopwords: frozenset[str]) -> Node | None:
    """``node`` with stopwords left out of its ``Match`` texts."""
    if node is None or not stopwords:
        return node
    return transform(node, lambda found: _without(found, stopwords))


def _without(node: Node, stopwords: frozenset[str]) -> Node:
    if isinstance(node, Match):
        kept = [
            word for word in _WORD.findall(node.text) if word.lower() not in stopwords
        ]
        if not kept or len(kept) == len(_WORD.findall(node.text)):
            return node
        return replace(node, text=" ".join(kept))
    return node


def _apply(
    index: type["Index"], spec: "SearchSpec", stopwords: frozenset[str]
) -> "SearchSpec":
    return replace(spec, query=remove(spec.query, stopwords))


rules = RuleSource(frozenset[str](), _apply, native=Feature.STOPWORDS)
"""Stopwords left out of every search:
``stopwords.rules.use(lambda index: parse("the, a"))``. Engines with native
stopwords get the list on setup and rebuild (and ``backend.set_stopwords()``
pushes changes); other backends get queries without them."""
