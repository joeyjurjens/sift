"""Value helpers shared by the hosted-engine backends (Meilisearch, Typesense).

Both filter and sort numbers, not dates or decimals, and return facet values
as strings; these convert in both directions.
"""

import datetime as dt
import json
from decimal import Decimal
from typing import Any

from django_sift.core.fields import Field, ListField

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
