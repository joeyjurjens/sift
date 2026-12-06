"""Stopwords: common words left out of queries, so they don't match nearly everything.

Removal touches ``Match`` text only; phrases keep every word, and a query
made of nothing but stopwords is kept as typed. Engines with native
stopwords (``Feature.STOPWORDS``) get the list instead (``set_stopwords``).
"""

import re
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sift.query.nodes import And, Hybrid, Match, Node, Not, Or, Pinned

if TYPE_CHECKING:
    from sift.schema.index import Index

_WORD = re.compile(r"\w+")

type Source = Callable[[type["Index"]], frozenset[str]]

source: Source | None = None
"""Where native-stopword backends get an index's list on setup or rebuild."""


def set_source(lists: Source | None) -> None:
    global source
    source = lists


def words_for(index: type["Index"]) -> frozenset[str]:
    return source(index) if source is not None else frozenset()


def parse(text: str | Iterable[str]) -> frozenset[str]:
    """Words from text (separated by spaces, commas or lines) or an iterable."""
    raw = text if isinstance(text, str) else " ".join(text)
    return frozenset(word.lower() for word in _WORD.findall(raw))


def remove(node: Node | None, stopwords: frozenset[str]) -> Node | None:
    """``node`` with stopwords left out of its ``Match`` texts."""
    if node is None or not stopwords:
        return node
    if isinstance(node, Match):
        kept = [
            word for word in _WORD.findall(node.text) if word.lower() not in stopwords
        ]
        if not kept or len(kept) == len(_WORD.findall(node.text)):
            return node
        return replace(node, text=" ".join(kept))
    if isinstance(node, And):
        return And(tuple(remove(child, stopwords) or child for child in node.children))
    if isinstance(node, Or):
        return Or(tuple(remove(child, stopwords) or child for child in node.children))
    if isinstance(node, Not):
        return Not(remove(node.child, stopwords) or node.child)
    if isinstance(node, Pinned):
        return Pinned(node.ids, remove(node.query, stopwords) or node.query)
    if isinstance(node, Hybrid):
        return replace(node, text=remove(node.text, stopwords) or node.text)
    return node


def use(words: Source) -> None:
    """Leave ``words(index)`` out of every search, without Django.

    Engines with native stopwords get the list on setup and rebuild (and
    ``backend.set_stopwords()`` pushes changes); other backends get queries
    without them.
    """
    from sift.backends.base.features import Feature, Support
    from sift.query.rewrite import register_rewriter

    set_source(words)

    def apply(index: type["Index"], spec: Any, backend: Any) -> Any:
        if backend.features.support(Feature.STOPWORDS) is Support.NATIVE:
            return spec
        found = words(index)
        return replace(spec, query=remove(spec.query, found)) if found else spec

    register_rewriter(apply)
