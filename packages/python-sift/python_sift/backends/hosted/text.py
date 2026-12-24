"""Text queries on the hosted engines, which take one query string per search."""

import re
from collections.abc import Iterable

from python_sift.query import spelling
from python_sift.query.nodes import Node, Or, TextNode, UserQuery
from python_sift.text.words import WORD

# Quotes (phrases), a leading "-" (excluded words) and a lone "*" (match all).
_QUERY_SYNTAX = re.compile(r'"|(?<!\S)-+|(?<!\S)\*+(?!\S)')


def plain_text(text: str) -> str:
    """``text`` with the query syntax both engines read in their one query
    string taken out, so it's searched as words: Meilisearch and Typesense
    read ``"..."`` as a phrase and ``-word`` as a word to exclude, and
    Typesense reads ``*`` as every document."""
    return _QUERY_SYNTAX.sub(" ", text)


def finds_nothing(node: Node | None) -> bool:
    """Whether a text query has no words to match: the engines would take
    its query string as no query at all and match everything; the other
    backends match nothing. Typed search syntax without words is still no
    query, as everywhere."""
    parts = profile_parts(node) if node is not None else None
    text = parts[0] if parts else node
    return (
        isinstance(text, TextNode)
        and not isinstance(text, UserQuery)
        and WORD.search(plain_text(text.text)) is None
    )


def profile_parts(node: Node) -> list[TextNode] | None:
    """The parts of a profile mixing ways of matching (an ``Or`` of the same
    text over different fields), which the engines run as one query; None
    for anything else."""
    if not isinstance(node, Or) or not node.children:
        return None
    parts = [child for child in node.children if isinstance(child, TextNode)]
    if len(parts) != len(node.children) or len({part.text for part in parts}) != 1:
        return None
    return parts


def from_profile(part: Node) -> bool:
    """Whether ``part`` can be one of a profile's: text over fields it names.
    Without fields it reads all of them, which one query over the named
    fields would leave out."""
    return (
        isinstance(part, TextNode)
        and bool(part.fields)
        and not isinstance(part, UserQuery)
    )


def served_together(node: Node) -> bool:
    """Whether the engines run ``node`` as one query, as they do a profile."""
    parts = profile_parts(node)
    return parts is not None and all(map(from_profile, parts))


def matched_words(hits: Iterable[Iterable[str]]) -> dict[str, int]:
    """How many hits matched each word, given the text each hit matched:
    "did you mean" candidates from typo-tolerant searches."""
    counts: dict[str, int] = {}
    for matched in hits:
        for word in {word for text in matched for word in spelling.typed_words(text)}:
            counts[word] = counts.get(word, 0) + 1
    return counts
