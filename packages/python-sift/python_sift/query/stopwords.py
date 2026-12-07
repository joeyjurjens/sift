"""Stopwords: common words left out of queries, so they don't match nearly everything.

Removal touches ``Match`` text only; phrases keep every word, and a query
made of nothing but stopwords is kept as typed. Engines with native
stopwords (``Feature.TEXT_STOPWORDS``) get the list instead (``set_stopwords``).
"""

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature
from python_sift.query.nodes import Match, Node, transform
from python_sift.query.rewrite import RuleSource
from python_sift.text.words import WORD, words

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def parse(text: str | Iterable[str]) -> frozenset[str]:
    """Words from text (separated by spaces, commas or lines) or an iterable."""
    return frozenset(words(text if isinstance(text, str) else " ".join(text)))


def remove(node: Node | None, stopwords: frozenset[str]) -> Node | None:
    """``node`` with stopwords left out of its ``Match`` texts."""
    if node is None or not stopwords:
        return node
    return transform(node, lambda found: _without(found, stopwords))


def _without(node: Node, stopwords: frozenset[str]) -> Node:
    if isinstance(node, Match):
        typed = WORD.findall(node.text)
        kept = [word for word in typed if word.lower() not in stopwords]
        if not kept or len(kept) == len(typed):
            return node
        return replace(node, text=" ".join(kept))
    return node


def _apply(
    index: type["Index"], spec: "SearchSpec", stopwords: frozenset[str]
) -> "SearchSpec":
    return replace(spec, query=remove(spec.query, stopwords))


rules = RuleSource(frozenset[str](), _apply, order=2, native=Feature.TEXT_STOPWORDS)
"""Stopwords left out of every search:
``stopwords.rules.use(lambda index: parse("the, a"))``. Engines with native
stopwords get the list on setup and rebuild (and ``backend.set_stopwords()``
pushes changes); other backends get queries without them."""
