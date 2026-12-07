"""The Fields tab's bucket editor: live counts from the engine, and
suggestions to start from.

A preview tells what a set of buckets does to the real documents: how many
fall in each, the values the field actually has, and how many documents
fall in none, the mistake that's easiest to miss.
"""

import datetime as dt
import math
from decimal import Decimal
from typing import Any

from django.http import HttpRequest

from django_sift import configuration
from django_sift.console.base import console_search
from python_sift.query.facets import RangeFacet, StatsFacet
from python_sift.query.nodes import Exists, Not
from python_sift.schema.fields import Field
from python_sift.schema.index import Index

STARS = 5


def _number(value: Any) -> str:
    """``4``, ``2.5``, ``1,000``: no trailing ``.0``, thousands grouped."""
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return (
        f"{value:,}"
        if isinstance(value, int)
        else f"{value:,.2f}".rstrip("0").rstrip(".")
    )


def _show(declared: Field[Any], value: Any) -> str:
    return value.isoformat() if isinstance(value, dt.date) else _number(value)


def label_for(declared: Field[Any], lower: Any, upper: Any) -> str:
    """A readable name for a range: "Under 50", "50 – 100", "4 & up"."""
    if lower is None and upper is None:
        return "Any"
    if lower is None:
        return f"Under {_show(declared, upper)}"
    if upper is None:
        return f"{_show(declared, lower)} & up"
    return f"{_show(declared, lower)} – {_show(declared, upper)}"


def _search(index: type[Index], request: HttpRequest, backend: str) -> Any:
    return console_search(index, request).using(backend).cache(False).page(1, size=1)


def preview(
    index: type[Index],
    request: HttpRequest,
    name: str,
    raw: list[dict[str, Any]],
    backend: str,
) -> dict[str, Any]:
    """Counts per bucket, the field's values, and documents in no bucket."""
    declared = index.get_fields()[name]
    stored = configuration.stored_buckets(raw)
    with_value = _search(index, request, backend).filter(Exists(name))
    if not stored:
        stats = with_value.facet(StatsFacet(name)).execute()
        found = stats.facets[name].stats
        return {
            "documents": stats.total,
            "min": None if found is None else declared.to_json(found.min),
            "max": None if found is None else declared.to_json(found.max),
            "counts": [],
            "uncovered": stats.total,
        }
    bands = configuration.bands(declared, stored)
    bounds = list(dict.fromkeys(band.bounds for band in bands))
    facet = RangeFacet(name, ranges=tuple(bounds), stats=True)
    results = with_value.facet(facet).execute()
    counted = {bucket.value: bucket.count for bucket in results.facets[name].buckets}
    selection = facet.select(*bounds).selection()
    uncovered = (
        with_value.filter(Not(selection)).execute().total
        if selection is not None
        else 0
    )
    found = results.facets[name].stats
    return {
        "documents": results.total,
        "min": None
        if found is None or found.min is None
        else declared.to_json(found.min),
        "max": None
        if found is None or found.max is None
        else declared.to_json(found.max),
        "counts": [counted.get(band.bounds, 0) for band in bands],
        "uncovered": uncovered,
    }


def _nice(step: float) -> float:
    """A round step near ``step``: 1, 2, 2.5 or 5 times a power of ten."""
    power = 10 ** math.floor(math.log10(step))
    for factor in (1, 2, 2.5, 5, 10):
        if step <= factor * power:
            return factor * power
    return 10 * power


def suggest(
    index: type[Index], request: HttpRequest, name: str, backend: str
) -> list[dict[str, Any]]:
    """Buckets that suit the field's values: stars for ratings, years for
    dates, round bands for other numbers, without empty ones."""
    declared = index.get_fields()[name]
    stats = (
        _search(index, request, backend)
        .filter(Exists(name))
        .facet(StatsFacet(name))
        .execute()
        .facets[name]
        .stats
    )
    if stats is None or stats.min is None or stats.max is None:
        return []
    low, high = stats.min, stats.max
    if isinstance(low, dt.date):
        return _years(declared, low, high)
    low, high = float(low), float(high)
    if (
        0 <= low
        and high <= STARS
        and declared.type_name in ("float", "decimal", "integer")
    ):
        return [
            {"label": f"{stars}★ & up", "from": stars, "to": None}
            for stars in (4, 3, 2, 1)
            if stars >= math.floor(low) and stars > 0
        ][:3]
    if high <= low:
        return []
    step = _nice((high - low) / 4)
    edges = []
    edge = math.ceil(low / step) * step
    if edge <= low:
        edge += step
    while edge < high:
        edges.append(edge)
        edge += step
    if not edges:
        return []
    integral = declared.type_name == "integer" or float(step).is_integer()
    edges = [int(e) if integral else round(e, 6) for e in edges]
    ranges = [(None, edges[0]), *zip(edges, edges[1:], strict=False), (edges[-1], None)]
    counted = {
        bucket.value: bucket.count
        for bucket in _search(index, request, backend)
        .facet(RangeFacet(name, ranges=tuple(ranges)))
        .execute()
        .facets[name]
        .buckets
    }
    merged: list[list[Any]] = []  # [lower, upper, count]
    for lower, upper in ranges:
        count = counted.get((lower, upper), 0)
        if merged and not merged[-1][2]:  # an empty band joins the next one
            merged[-1] = [merged[-1][0], upper, count]
        else:
            merged.append([lower, upper, count])
    if len(merged) > 1 and not merged[-1][2]:  # and an empty last one, the one before
        last = merged.pop()
        merged[-1][1] = last[1]
    return [
        {"label": label_for(declared, lower, upper), "from": lower, "to": upper}
        for lower, upper, _ in merged
    ]


def _years(declared: Field[Any], low: Any, high: Any) -> list[dict[str, Any]]:
    first, last = low.year, high.year
    if last - first > 6:  # many years: decades instead
        first, step = first // 10 * 10, 10
    else:
        step = 1
    found = []
    for year in range(first, last + 1, step):
        start, end = dt.date(year, 1, 1), dt.date(year + step, 1, 1)
        label = str(year) if step == 1 else f"{year}s"
        found.append(
            {
                "label": label,
                "from": declared.to_json(start),
                "to": declared.to_json(end),
            }
        )
    return list(reversed(found))  # newest first, as people look for them
