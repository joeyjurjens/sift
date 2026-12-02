"""Vector similarity for backends that compute it themselves.

Scores follow Elasticsearch's normalisation so they are positive and higher
means closer: cosine ``(1 + cos) / 2``, dot product ``(1 + dot) / 2`` and
L2 ``1 / (1 + distance²)``.
"""

import math
from collections.abc import Sequence

from django_sift.core.query.nodes import Nearest, Node, Pinned, Similarity


def score(similarity: Similarity, a: Sequence[float], b: Sequence[float]) -> float:
    if similarity is Similarity.L2:
        return 1 / (1 + sum((x - y) ** 2 for x, y in zip(a, b, strict=True)))
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    if similarity is Similarity.DOT_PRODUCT:
        return (1 + dot) / 2
    norms = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return (1 + dot / norms) / 2 if norms else 0.5


def find_nearest(node: Node | None) -> Nearest | None:
    """The ``Nearest`` a query is built on: the query itself, or inside ``Pinned``."""
    if isinstance(node, Pinned):
        return find_nearest(node.query)
    return node if isinstance(node, Nearest) else None
