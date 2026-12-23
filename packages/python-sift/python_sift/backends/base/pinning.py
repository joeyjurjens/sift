"""Pinning by score, for backends without a pinning query of their own."""


def pin_score(position: int) -> float:
    """The score of the pinned document at ``position``, from 0.

    Each is a millionth below the one before, which float32 scores
    (Lucene's) still tell apart. All are far above any relevance score,
    also one multiplied by ``python_sift.query.ranking.MAX_MULTIPLIER``.
    Scaling by a power of two is exact.
    """
    return (1e6 - position) * 2.0**100
