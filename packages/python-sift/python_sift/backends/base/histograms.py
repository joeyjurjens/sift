"""Histograms on engines that are sent each bucket's bounds, which a narrow
interval over a wide range would make huge; the same cap holds on all."""

import math
from decimal import Decimal

from python_sift.exceptions import UnsupportedFeature

MAX_BUCKETS = 100


def check_bucket_count(count: int, *, field: str, backend: str) -> None:
    if count > MAX_BUCKETS:
        raise UnsupportedFeature(
            f"a histogram on {field} with more than {MAX_BUCKETS} buckets",
            backend=backend,
            hint="Use a larger interval, or filter to a narrower range first.",
        )


def numeric_buckets(
    low: float, high: float, interval: float, *, field: str, backend: str
) -> range:
    """Which buckets ``low`` to ``high`` span: bucket ``n`` holds
    ``edge(n, interval)`` up to (not including) ``edge(n + 1, interval)``."""
    buckets = range(math.floor(low / interval), math.floor(high / interval) + 1)
    check_bucket_count(len(buckets), field=field, backend=backend)
    return buckets


def edge(n: int, interval: float) -> float:
    """Where bucket ``n`` starts, computed in decimal rather than added up, so
    edges come out as written (``3 * 0.1`` is ``0.3``, not ``0.30000000000000004``)."""
    return float(Decimal(repr(interval)) * n)
