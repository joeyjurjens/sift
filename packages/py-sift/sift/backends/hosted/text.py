"""Text queries on the hosted engines, which take one query string per search."""

from collections.abc import Iterable

from sift.query import spelling
from sift.query.nodes import Node, Or, TextNode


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


def matched_words(hits: Iterable[Iterable[str]]) -> dict[str, int]:
    """How many hits matched each word, given the text each hit matched:
    "did you mean" candidates from typo-tolerant searches."""
    counts: dict[str, int] = {}
    for matched in hits:
        for word in {word for text in matched for word in spelling.typed_words(text)}:
            counts[word] = counts.get(word, 0) + 1
    return counts
