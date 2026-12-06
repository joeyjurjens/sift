"""Value helpers shared by the hosted-engine backends (Meilisearch, Typesense).

Both filter and sort numbers, not dates or decimals, and return facet values
as strings; these convert in both directions.
"""

import datetime as dt
import json
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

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


MAX_BUCKETS = 100
"""Histograms are counted per bucket, so their number is capped."""


def _shadow_to_date(declared: Field[Any], value: float) -> dt.date:
    if declared.type_name == "datetime":
        return dt.datetime.fromtimestamp(value / 1000, dt.UTC).date()
    return dt.date(1970, 1, 1) + dt.timedelta(days=int(value // 86400))


def _date_to_shadow(declared: Field[Any], day: dt.date) -> int:
    if declared.type_name == "datetime":
        midnight = dt.datetime(day.year, day.month, day.day, tzinfo=dt.UTC)
        return round(midnight.timestamp() * 1000)
    return (day - dt.date(1970, 1, 1)).days * 86400


def _period_start(day: dt.date, interval: Any) -> dt.date:
    from sift.query.facets import CalendarInterval

    if interval is CalendarInterval.WEEK:
        return day - dt.timedelta(days=day.weekday())
    if interval is CalendarInterval.MONTH:
        return day.replace(day=1)
    if interval is CalendarInterval.YEAR:
        return day.replace(month=1, day=1)
    return day


def _next_period(start: dt.date, interval: Any) -> dt.date:
    from sift.query.facets import CalendarInterval

    if interval is CalendarInterval.WEEK:
        return start + dt.timedelta(days=7)
    if interval is CalendarInterval.MONTH:
        return (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
    if interval is CalendarInterval.YEAR:
        return start.replace(year=start.year + 1)
    return start + dt.timedelta(days=1)


@dataclass(frozen=True)
class HistogramBucket:
    key: Any
    lower: float | int
    """Inclusive, in the stored (numeric) form."""
    upper: float | int
    """Exclusive."""


def histogram_buckets(
    declared: Field[Any], facet: Any, low: float, high: float
) -> list[HistogramBucket]:
    """The buckets between a field's stored min and max, for engines that count
    each bucket with a range query. Raises ``ValueError`` beyond ``MAX_BUCKETS``."""
    from sift.query.facets import CalendarInterval

    buckets: list[HistogramBucket] = []
    if isinstance(facet.interval, CalendarInterval):
        start = _period_start(_shadow_to_date(declared, low), facet.interval)
        last = _shadow_to_date(declared, high)
        while start <= last:
            end = _next_period(start, facet.interval)
            buckets.append(
                HistogramBucket(
                    start,
                    _date_to_shadow(declared, start),
                    _date_to_shadow(declared, end),
                )
            )
            start = end
            if len(buckets) > MAX_BUCKETS:
                break
    else:
        interval = float(facet.interval)
        position = math.floor(low / interval) * interval
        while position <= high:
            if declared.type_name == "integer" and interval.is_integer():
                key: Any = int(position)
            elif declared.type_name == "decimal":
                key = Decimal(str(position))
            else:
                key = position
            buckets.append(HistogramBucket(key, position, position + interval))
            position += interval
            if len(buckets) > MAX_BUCKETS:
                break
    if len(buckets) > MAX_BUCKETS:
        raise ValueError(
            f"A histogram on {getattr(declared, 'name', 'this field')} would have more "
            f"than {MAX_BUCKETS} buckets here; use a larger interval."
        )
    return buckets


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


def stored_number(declared: Field[Any], value: Any) -> float | int:
    """A value as the number the hosted engines store for it."""
    return number(declared, value) if declared.type_name in NUMERIC_SHADOW else value
