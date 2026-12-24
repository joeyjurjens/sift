"""The JSON Request API bodies a search becomes."""

import datetime as dt
from typing import TYPE_CHECKING, Any

from python_sift.backends.base import vectors
from python_sift.backends.base.facet_values import ValuePage
from python_sift.backends.base.histograms import edge, numeric_buckets
from python_sift.backends.solr.compiler import Boosted, FilterCompiler, TextCompiler
from python_sift.backends.solr.schema import ROOTS, SOURCE_FIELD
from python_sift.backends.solr.values import (
    Json,
    literal,
    quoted,
    solr_name,
    solr_value,
)
from python_sift.display import highlight
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import ranking
from python_sift.query.facets import (
    CalendarInterval,
    ConditionsFacet,
    Facet,
    HistogramFacet,
    RangeFacet,
    StatsFacet,
    TermsFacet,
)
from python_sift.query.nodes import AnyOf, Pinned
from python_sift.query.ranking import DistanceBoost, ValueBoost
from python_sift.query.sorting import SCORE, by_score

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

SELECTION_TAG = "sel_"
COLLAPSE_TAG = "sift_collapse"
CONDITION = "sift_condition_"
"""Names the queries that conditional boosts test, with their position."""
PREFILTER = "sift_prefilter"
"""Names the query holding all filters, for a boosted vector query."""
COUNTED = "sift_counted_"
"""Names the queries whose matches are counted, with their position."""
_CALENDAR_GAPS = {
    CalendarInterval.DAY: "+1DAY",
    CalendarInterval.WEEK: "+7DAYS",
    CalendarInterval.MONTH: "+1MONTH",
    CalendarInterval.YEAR: "+1YEAR",
}


def build_body(index: type["Index"], spec: "SearchSpec") -> Json:
    filters = FilterCompiler(index)
    filter_list: list[Any] = [filters.compile(node) for node in spec.filters]
    if index.nested_fields():
        # Nested elements are child documents; searches find their parents.
        filter_list.append(ROOTS)
    narrowing = list(filter_list)
    for facet in spec.facets:
        if isinstance(facet, TermsFacet) and facet.selected:
            selection = filters.compile(AnyOf(facet.field, facet.selected))
            filter_list.append({f"#{SELECTION_TAG}{facet.field}": selection})
            narrowing.append(selection)
    if spec.collapse is not None:
        # Solr leaves out documents without a value, unless told otherwise.
        collapse = f"field={solr_name(spec.collapse)} nullPolicy=expand"
        filter_list.append({f"#{COLLAPSE_TAG}": f"{{!collapse {collapse}}}"})
    queries: Json = {}
    query: Any = "*:*"
    if spec.boosts or (
        isinstance(spec.query, Pinned) and vectors.find_nearest(spec.query) is not None
    ):
        for n, condition in enumerate(ranking.conditions(spec.boosts)):
            queries[f"{CONDITION}{n}"] = filters.compile(condition)
        query, prefilter = _ranked(index, spec, narrowing)
        queries |= prefilter
    elif spec.query is not None:
        query = TextCompiler(index).compile(spec.query)
    body: Json = {
        "query": query,
        "filter": filter_list,
        "offset": 0 if spec.after is not None else (spec.page - 1) * spec.page_size,
        "limit": spec.page_size,
        "fields": ",".join(["id", SOURCE_FIELD, "score", *sort_fields(spec)]),
        "sort": ", ".join(sort_clauses(spec)),
    }
    for facet in spec.facets:
        if isinstance(facet, ConditionsFacet):
            for n, condition in enumerate(facet.conditions):
                queries[f"{COUNTED}{n}_{facet.field}"] = filters.compile(condition)
    if queries:
        body["queries"] = queries
    facets: Json = {}
    for facet in spec.facets:
        facets.update(facet_request(index, facet))
    if facets:
        body["facet"] = facets
    params: Json = {}
    if spec.after is not None:
        # Solr's own cursor: it continues after the last hit's sort
        # values, relevance and distance included.
        params["cursorMark"] = spec.after[-1]
    elif spec.page == 1 and spec.collapse is None:
        # Ask for a cursor on first pages, for next_cursor.
        params["cursorMark"] = "*"
    if spec.highlight:
        params.update(
            {
                "hl": "true",
                "hl.fl": ",".join(solr_name(name) for name in spec.highlight),
                "hl.method": "unified",
                "hl.fragsize": 0,
                "hl.tag.pre": highlight.START,
                "hl.tag.post": highlight.END,
                "hl.requireFieldMatch": "true",
            }
        )
    if params:
        body["params"] = params
    return body


def _ranked(
    index: type["Index"], spec: "SearchSpec", narrowing: list[Any]
) -> tuple[Any, Json]:
    """The spec's query with its boosts, and the query it needs besides."""
    prefilter: Json = {}
    if narrowing and vectors.find_nearest(spec.query) is not None:
        prefilter[PREFILTER] = {"bool": {"must": narrowing}}
    pins, query = ranking.without_pins(spec.query)
    ranked = Boosted(query, _factor(spec)) if spec.boosts else query
    assert ranked is not None
    compiler = TextCompiler(index, PREFILTER if prefilter else None)
    return compiler.compile(Pinned(pins, ranked) if pins else ranked), prefilter


def _factor(spec: "SearchSpec") -> str:
    """What the boosts multiply the score by, as a Solr function."""
    parts = []
    if values := [boost_function(boost) for boost in ranking.by_value(spec.boosts)]:
        parts.append(f"sum(1,{','.join(values)})")
    conditions = [
        f"if(exists(query(${CONDITION}{n})),{boost.factor!r},1)"
        for n, boost in enumerate(ranking.by_condition(spec.boosts))
    ]
    if ranking.needs_cap(spec.boosts):
        # Written out: Solr reads digits without a point as a long.
        most = f"{ranking.MAX_MULTIPLIER:.1f}"
        conditions = [f"min(product({','.join(conditions)}),{most})"]
    parts += conditions
    return parts[0] if len(parts) == 1 else f"product({','.join(parts)})"


def boost_function(boost: ValueBoost) -> str:
    """``weight * f(value)`` as a Solr function; 0 without a value."""
    field = solr_name(boost.field)
    if isinstance(boost, DistanceBoost):
        # LatLonPoint's geodist is positive infinity without a point, so
        # the decay is zero. Solr can't read a spatial field with exists().
        lat, lon = boost.origin
        distance = f"geodist({field},{lat!r},{lon!r})"
        return f"mul({boost.weight!r},pow(0.5,div({distance},{boost.half_life_km!r})))"
    if boost.half_life is None:
        return f"mul({boost.weight!r},ln(sum(1,max(def({field},0),0))))"
    half_life_ms = boost.half_life * 1000
    decay = f"pow(0.5,div(max(ms(NOW,{field}),0),{half_life_ms!r}))"
    return f"if(exists({field}),mul({boost.weight!r},{decay}),0)"


def sort_clauses(spec: "SearchSpec") -> list[str]:
    clauses = []
    for item in spec.sort:
        direction = "desc" if item.descending else "asc"
        if item.field == SCORE:
            clauses.append(f"score {direction}")
        elif item.origin is not None:
            lat, lon = item.origin
            clauses.append(
                f"geodist({solr_name(item.field)},{lat!r},{lon!r}) {direction}"
            )
        else:
            clauses.append(f"{solr_name(item.field)} {direction}")
    if not spec.sort and by_score(spec):
        clauses.append("score desc")
    clauses.append("id asc")
    return clauses


def sort_fields(spec: "SearchSpec") -> list[str]:
    """The fields to return for cursors: those sorted by, besides relevance
    and distance."""
    return [
        solr_name(item.field)
        for item in spec.sort
        if item.field != SCORE and item.origin is None
    ]


def facet_request(index: type["Index"], facet: Facet) -> Json:
    field = solr_name(facet.field)
    excluded = [COLLAPSE_TAG]
    if isinstance(facet, TermsFacet) and facet.multi:
        excluded.append(SELECTION_TAG + facet.field)
    domain = {"excludeTags": ",".join(excluded)}
    if isinstance(facet, TermsFacet):
        requests: Json = {
            f"facet_{facet.field}": {
                "type": "terms",
                "field": field,
                "limit": facet.size,
                "sort": "count desc",
                "domain": domain,
            }
        }
        if isinstance(facet, ValuePage):
            requests[f"facet_{facet.field}"]["offset"] = facet.offset
        declared = index.get_field(facet.field)
        for n, value in enumerate(facet.selected):
            term = str(solr_value(declared, value))
            requests[f"sel_{n}_{facet.field}"] = {
                "type": "query",
                "q": f"{field}:{quoted(term)}",
                "domain": domain,
            }
        return requests
    if isinstance(facet, RangeFacet):
        declared = index.get_field(facet.field)
        requests = {}
        for n, (lower, upper) in enumerate(
            facet.bounds_for(declared.element.type_name)
        ):
            low = "*" if lower is None else literal(declared, lower)
            high = "*" if upper is None else literal(declared, upper)
            requests[f"r{n}_{facet.field}"] = {
                "type": "query",
                "q": f"{field}:[{low} TO {high}}}",
                "domain": domain,
            }
        if facet.stats:
            requests[f"min_{facet.field}"] = f"min({field})"
            requests[f"max_{facet.field}"] = f"max({field})"
        return requests
    if isinstance(facet, ConditionsFacet):
        return {
            f"c{n}_{facet.field}": {
                "type": "query",
                "q": f"{{!frange l=1}}if(exists(query(${COUNTED}{n}_{facet.field})),1,0)",
                "domain": domain,
            }
            for n in range(len(facet.conditions))
        }
    if isinstance(facet, StatsFacet):
        return {
            f"min_{facet.field}": f"min({field})",
            f"max_{facet.field}": f"max({field})",
        }
    if isinstance(facet, HistogramFacet):
        # Their bounds; the buckets take a second request (histogram_body).
        return {
            f"h_min_{facet.field}": f"min({field})",
            f"h_max_{facet.field}": f"max({field})",
        }
    raise UnsupportedFeature(type(facet).__qualname__, backend="solr")


def histogram_body(
    index: type["Index"],
    spec: "SearchSpec",
    body: Json,
    found: Json,
    *,
    backend: str,
) -> Json | None:
    """The second request histograms take: range facets between the min and
    max the first one found (``found``: its ``facets``), as Solr's range
    facets need both ends. ``body`` is the first request, whose query and
    filters (facet selections included) it keeps; None when there's nothing
    to count."""
    facets: Json = {}
    for facet in spec.facets:
        if not isinstance(facet, HistogramFacet):
            continue
        low = found.get(f"h_min_{facet.field}")
        high = found.get(f"h_max_{facet.field}")
        if low is None or high is None:
            continue
        facets[f"facet_{facet.field}"] = _histogram_request(
            index, facet, low, high, backend=backend
        )
    if not facets:
        return None
    counting = {key: value for key, value in body.items() if key != "params"}
    return {**counting, "facet": facets, "offset": 0, "limit": 0}


def _histogram_request(
    index: type["Index"], facet: HistogramFacet, low: Any, high: Any, *, backend: str
) -> Json:
    field = solr_name(facet.field)
    domain = {"excludeTags": COLLAPSE_TAG}
    if isinstance(facet.interval, CalendarInterval):
        first = facet.interval.start(dt.date.fromisoformat(str(low)[:10]))
        return {
            "type": "range",
            "field": field,
            "start": f"{first.isoformat()}T00:00:00Z",
            "end": f"{str(high)[:10]}T00:00:00Z+1DAY",
            "gap": _CALENDAR_GAPS[facet.interval],
            "mincount": 1,
            "hardend": False,
            "domain": domain,
        }
    interval: float = float(facet.interval)
    buckets = numeric_buckets(
        float(low), float(high), interval, field=facet.field, backend=backend
    )
    start: float = edge(buckets.start, interval)
    end: float = edge(buckets.stop, interval)
    if (
        index.get_field(facet.field).element.type_name == "integer"
        and interval.is_integer()
    ):
        # Integer fields take integer bounds.
        interval, start, end = int(interval), int(start), int(end)
    return {
        "type": "range",
        "field": field,
        "start": start,
        "end": end,
        "gap": interval,
        "mincount": 1,
        "domain": domain,
    }
