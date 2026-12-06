"""Values as the hosted engines (Meilisearch, Typesense) store them.

Both filter and sort numbers, not dates or decimals, and return facet values
as strings; these convert in both directions.
"""

import datetime as dt
import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from sift.backends.base.histograms import (
    MAX_BUCKETS,
    check_bucket_count,
    edge,
    numeric_buckets,
)
from sift.query.facets import CalendarInterval, HistogramFacet
from sift.schema.fields import Field, ListField

NUMBER_PREFIX = "sift_n_"
NUMERIC_SHADOW = frozenset({"date", "datetime", "decimal"})


def element(field: Field[Any]) -> Field[Any]:
    return field.inner if isinstance(field, ListField) else field


def number(field: Field[Any], value: Any) -> float | int:
    """Dates (epoch seconds), datetimes (epoch milliseconds) and decimals as numbers."""
    if field.type_name == "date":
        return (value - dt.date(1970, 1, 1)).days * 86400
    if field.type_name == "datetime":
        aware = value if value.tzinfo else value.replace(tzinfo=dt.UTC)
        return round(aware.timestamp() * 1000)
    return float(Decimal(value))


def numbers(field: Field[Any], value: Any) -> Any:
    """The numeric shadow of a (possibly list) field's value."""
    inner = element(field)
    if value is None:
        return None
    if isinstance(field, ListField):
        return [number(inner, v) for v in value]
    return number(inner, value)


def stored_number(declared: Field[Any], value: Any) -> float | int:
    """A value as the number the hosted engines store for it."""
    return number(declared, value) if declared.type_name in NUMERIC_SHADOW else value


def from_number(declared: Field[Any], value: Any) -> Any:
    """A stored number (see ``number``) back as the field's value, e.g. for stats."""
    if value is None:
        return None
    kind = declared.type_name
    if kind == "date":
        return _shadow_to_date(declared, value)
    if kind == "datetime":
        return dt.datetime.fromtimestamp(value / 1000, dt.UTC)
    if kind == "integer":
        return int(value)
    if kind == "decimal":
        return Decimal(str(value))
    return float(value)


def facet_value(field: Field[Any], key: str) -> Any:
    """A facet key, which engines return as a string, as the field's value."""
    if field.type_name == "integer":
        return int(float(key))
    if field.type_name == "float":
        return float(key)
    if field.type_name in ("boolean", "date", "datetime", "decimal"):
        return field.from_json(key)
    if field.type_name == "geo_point":
        return field.from_json(json.loads(key))
    return key


def _shadow_to_date(declared: Field[Any], value: float) -> dt.date:
    if declared.type_name == "datetime":
        return dt.datetime.fromtimestamp(value / 1000, dt.UTC).date()
    return dt.date(1970, 1, 1) + dt.timedelta(days=int(value // 86400))


def _date_to_shadow(declared: Field[Any], day: dt.date) -> int:
    if declared.type_name == "datetime":
        midnight = dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)
        return round(midnight.timestamp() * 1000)
    return (day - dt.date(1970, 1, 1)).days * 86400


@dataclass(frozen=True)
class Span:
    """One bucket or range to count, in the stored (numeric) form."""

    key: Any
    """What the facet result calls it: a bucket's start, or a range's bounds."""
    lower: float | int | None
    """Inclusive; ``None`` for an open end."""
    upper: float | int | None
    """Exclusive; ``None`` for an open end."""


def histogram_buckets(
    declared: Field[Any],
    facet: HistogramFacet,
    low: float,
    high: float,
    *,
    backend: str,
) -> list[Span]:
    """The buckets between a field's stored min and max, for engines that count
    each bucket with a range query; at most ``MAX_BUCKETS`` of them."""
    interval, field = facet.interval, facet.field
    if not isinstance(interval, CalendarInterval):
        width = float(interval)
        found = numeric_buckets(low, high, width, field=field, backend=backend)
        return [
            Span(
                _bucket_key(declared, edge(n, width), width),
                edge(n, width),
                edge(n + 1, width),
            )
            for n in found
        ]
    buckets: list[Span] = []
    start = interval.start(_shadow_to_date(declared, low))
    last = _shadow_to_date(declared, high)
    while start <= last:
        end = interval.following(start)
        buckets.append(
            Span(
                start, _date_to_shadow(declared, start), _date_to_shadow(declared, end)
            )
        )
        start = end
        # Stop counting one past the cap: that's enough to refuse.
        if len(buckets) > MAX_BUCKETS:
            break
    check_bucket_count(len(buckets), field=field, backend=backend)
    return buckets


def range_spans(
    declared: Field[Any], ranges: tuple[tuple[Any, Any], ...]
) -> list[Span]:
    """A range facet's ranges, keyed by their bounds."""
    return [
        Span(
            (lower, upper),
            None if lower is None else stored_number(declared, lower),
            None if upper is None else stored_number(declared, upper),
        )
        for lower, upper in ranges
    ]


def _bucket_key(declared: Field[Any], start: float, interval: float) -> Any:
    if declared.type_name == "integer" and interval.is_integer():
        return int(start)
    if declared.type_name == "decimal":
        return Decimal(repr(start))
    return start
