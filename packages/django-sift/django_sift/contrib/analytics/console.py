"""Insights: what visitors search for, and where search lets them down.

Built from the per-day counts analytics records (``SearchQueryDay``),
over a chosen period and against the one before it. Searches that found nothing come first, each searched again now
so the page says whether a synonym or a new product fixed it since, with
what the admin's rules already do to it and a way to act: try it in the
search preview (to pin results there) or add synonyms.
"""

import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import F, Max, Q, Sum
from django.db.models.functions import NullIf
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.utils.translation import gettext as _

from django_sift import clock
from django_sift.configuration import changes, rewrites
from django_sift.console import access, charts
from django_sift.console.base import IndexPage, console_search, index_title
from django_sift.console.merchandising import titles
from django_sift.contrib.analytics import popularity, recording
from django_sift.contrib.analytics.models import (
    SearchConversion,
    SearchQueryDay,
    SearchReformulation,
)
from django_sift.models import Curation, SuggestedSearch
from django_sift.suggestions.searches import normalise
from python_sift.exceptions import SiftError
from python_sift.fallback import first_match
from python_sift.schema.popularity import fields_of, ranking_fields
from python_sift.text.words import words

REFORMULATIONS_MIN = 2
"""How often a pair happened before Insights shows it."""
PERIODS = (7, 30, 90)
"""The periods to choose from, in days."""
FIXES_CHECKED = 10
"""How many searches to check on each visit. Each may also need a spelling
lookup, the corrected search and evidence for each replacement."""
SHOWN = 20
WELL_SEARCHED = 20
"""Searches in the period before a low conversion rate is pointed out."""
MIN_CLICKS = 20


@dataclass
class QueryRow:
    query: str
    searches: int
    zero_results: int
    last_day: dt.date
    clicks: int = 0
    click_positions: int = 0
    previous: int = 0
    """Searches in the period before."""
    previous_zero: int = 0
    previous_position: float | None = None
    visitors: int = 0
    finds_now: int | None = None
    """For searches that found nothing: how many results they find today."""
    rules: list[str] = field(default_factory=list)
    """What the admin's rules already do to it: “synonyms”, “curated”."""
    did_you_mean: str = ""
    """For searches still finding nothing: a spelling the index has."""
    did_you_mean_finds: int = 0
    then_searched: str = ""
    """What people most often searched next."""
    fix_url: str = ""
    """A synonym rule from it to ``did_you_mean`` or ``then_searched``."""
    try_url: str = ""
    synonym_url: str = ""
    curate_url: str = ""
    """Its curation's page, or a new curation for it."""
    conversions: dict[str, int] = field(default_factory=dict)
    """What it led to in the period, per kind (``conversions``)."""
    value: Decimal = Decimal(0)
    """What those were worth, as the project reported them."""
    below_average: bool = False
    """Searched often, but converting at under half the index's rate."""

    @property
    def converted(self) -> int:
        return sum(self.conversions.values())

    @property
    def conversion_rate(self) -> float | None:
        """Conversions per hundred searches; None before any."""
        if not self.converted or not self.searches:
            return None
        return round(self.converted * 100 / self.searches, 1)

    @property
    def trend(self) -> int | None:
        """The change against the period before, in percent; None if new."""
        if not self.previous:
            return None
        return round((self.searches - self.previous) * 100 / self.previous)

    @property
    def zero_share(self) -> int:
        return round(self.zero_results * 100 / self.searches) if self.searches else 0

    @property
    def click_rate(self) -> int | None:
        """Clicks per hundred searches; None before any click."""
        if not self.clicks or not self.searches:
            return None
        return round(self.clicks * 100 / self.searches)

    @property
    def average_position(self) -> float | None:
        """Where the clicked results were, on average: 1 is the first."""
        return round(self.click_positions / self.clicks, 1) if self.clicks else None


@dataclass
class PopularRow:
    title: str
    """Empty when the index has no such item (any more)."""
    document_id: str
    clicks: int
    conversions: dict[str, int]
    score: int
    """Its popularity, of 100."""
    try_url: str = ""


def _totals(rows: Any) -> dict[str, int]:
    found = rows.aggregate(
        searches=Sum("searches"),
        zero=Sum("zero_results"),
        clicks=Sum("clicks"),
        positions=Sum("click_positions"),
    )
    return {
        "searches": found["searches"] or 0,
        "zero": found["zero"] or 0,
        "clicks": found["clicks"] or 0,
        "positions": found["positions"] or 0,
        "queries": rows.values("query").distinct().count(),
    }


def _days(rows: Any, start: dt.date, days: int) -> list[charts.Day]:
    """Every day of the period, days without searches included."""
    found = {
        item["day"]: item
        for item in rows.values("day").annotate(
            searches=Sum("searches"), zero=Sum("zero_results"), clicks=Sum("clicks")
        )
    }
    result = []
    for offset in range(days):
        day = start + dt.timedelta(days=offset)
        item = found.get(day, {})
        result.append(
            charts.Day(
                day,
                item.get("searches") or 0,
                item.get("zero") or 0,
                item.get("clicks") or 0,
            )
        )
    return result


def _change(now: int, before: int) -> int | None:
    return round((now - before) * 100 / before) if before else None


def _regressions(rows: Any, start: dt.date) -> list[QueryRow]:
    """Rank by extra misses at today's volume, so a rise in traffic alone
    doesn't look like a drop in search quality."""
    current = Q(day__gte=start)
    previous = Q(day__lt=start)
    grouped = (
        rows.values("query")
        .annotate(
            total=Sum("searches", filter=current),
            zero=Sum("zero_results", filter=current),
            prior=Sum("searches", filter=previous),
            prior_zero=Sum("zero_results", filter=previous),
            last=Max("day"),
        )
        .filter(total__gte=WELL_SEARCHED, prior__gte=WELL_SEARCHED)
        # Compare before division so a ten-point rise is included at the boundary.
        .alias(
            delta=1.0 * F("zero") * F("prior") - 1.0 * F("prior_zero") * F("total"),
            points=10 * F("delta"),
            extra=F("delta") / NullIf(F("prior"), 0),
        )
        .filter(points__gte=1.0 * F("total") * F("prior"))
        .order_by("-extra", "query")[:SHOWN]
    )
    return [
        QueryRow(
            item["query"],
            item["total"],
            item["zero"],
            item["last"],
            previous=item["prior"],
            previous_zero=item["prior_zero"],
        )
        for item in grouped
    ]


def _deeper_clicks(rows: Any, start: dt.date) -> list[QueryRow]:
    """Weight each position by its clicks, not each day equally. Rank by
    the extra places visitors looked down the list at today's volume."""
    current, previous = Q(day__gte=start), Q(day__lt=start)
    grouped = (
        rows.values("query")
        .annotate(
            total=Sum("searches", filter=current),
            zero=Sum("zero_results", filter=current),
            clicked=Sum("clicks", filter=current),
            positions=Sum("click_positions", filter=current),
            prior=Sum("clicks", filter=previous),
            prior_positions=Sum("click_positions", filter=previous),
            last=Max("day"),
        )
        .filter(clicked__gte=MIN_CLICKS, prior__gte=MIN_CLICKS)
        .alias(
            delta=1.0 * F("positions") * F("prior")
            - 1.0 * F("prior_positions") * F("clicked"),
            extra=F("delta") / NullIf(F("prior"), 0),
        )
        .filter(delta__gte=2.0 * F("clicked") * F("prior"))
        .order_by("-extra", "query")[:SHOWN]
    )
    return [
        QueryRow(
            item["query"],
            item["total"],
            item["zero"],
            item["last"],
            clicks=item["clicked"],
            click_positions=item["positions"],
            previous_position=round(item["prior_positions"] / item["prior"], 1),
        )
        for item in grouped
    ]


class Insights(IndexPage):
    tab = "insights"
    template_name = "sift/console/insights.html"
    edit_permissions = access.SUGGEST

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        context["title"] = _("Insights · %(index)s") % {
            "index": index_title(self.index)
        }
        if not access.has_perm(request, access.VIEW_QUERIES):
            # What people type can be personal: a permission of its own.
            context["not_allowed"] = True
            return self.respond(request, context)
        asked = request.GET.get("days", "")
        days = int(asked) if asked in {str(period) for period in PERIODS} else 30
        today = clock.today()
        start = today - dt.timedelta(days=days - 1)
        before = start - dt.timedelta(days=days)
        rows = SearchQueryDay.objects.filter(index_name=name)
        current = rows.filter(day__gte=start, day__lte=today)
        previous = rows.filter(day__gte=before, day__lt=start)
        top = self._rows(current, previous, "-total", SHOWN)
        minimum = recording.suggest_min_visitors()
        hidden = set(
            SuggestedSearch.objects.filter(
                index_name=name, hidden=True, query__in=[row.query for row in top]
            ).values_list("query", flat=True)
        )
        cases = [
            {
                "name": f"Search {number}",
                "query": row.query,
                "has_results": True,
                "top": 1,
            }
            for number, row in enumerate(top, 1)
            if row.visitors >= minimum
            and row.searches
            and not row.zero_results
            and row.query not in hidden
        ]
        if request.GET.get("download") == "cases" and cases:
            return JsonResponse(
                cases,
                safe=False,
                json_dumps_params={"indent": 2, "ensure_ascii": False},
                headers={
                    "Content-Disposition": 'attachment; filename="relevance-cases.json"',
                    "Cache-Control": "private, no-store",
                },
            )
        context["case_count"] = len(cases)
        totals, earlier = _totals(current), _totals(previous)
        daily = _days(current, start, days)
        empty = self._rows(current, previous, "-zero", SHOWN)
        periods = rows.filter(day__range=(before, today))
        regressions = _regressions(periods, start)
        deeper = (
            _deeper_clicks(periods, start)
            if totals["clicks"] and earlier["clicks"]
            else []
        )
        self._check_fixes(empty[:FIXES_CHECKED], start)
        self._curations = {
            tuple(words(query)): pk
            for pk, query in Curation.objects.filter(
                index_name=name, match_type=Curation.MatchType.EXACT
            ).values_list("pk", "query")
        }
        for row in [*top, *empty, *regressions, *deeper]:
            self._links(row)
        conversions = SearchConversion.objects.filter(
            index_name=name, day__gte=start, day__lte=today
        )
        kinds = list(
            conversions.values("kind")
            .annotate(count=Sum("count"), value=Sum("value"))
            .order_by("-count", "kind")
        )
        converted = sum(kind["count"] for kind in kinds)
        overall = converted / totals["searches"] if totals["searches"] else 0
        self._conversions(conversions, top, overall)
        leading = self._leading(conversions, current)
        context.update(
            days=days,
            periods=[
                {"days": period, "url": f"?days={period}", "current": period == days}
                for period in PERIODS
            ],
            totals=totals,
            zero_share=round(totals["zero"] * 100 / totals["searches"])
            if totals["searches"]
            else 0,
            change=_change(totals["searches"], earlier["searches"]),
            click_rate=round(totals["clicks"] * 100 / totals["searches"])
            if totals["searches"] and totals["clicks"]
            else None,
            average_position=round(totals["positions"] / totals["clicks"], 1)
            if totals["clicks"]
            else None,
            chart=charts.searches_per_day(
                daily,
                {"searches": _("searches"), "nothing": _("found nothing")},
            ),
            daily=daily,
            top=top,
            kinds=kinds,
            converted=converted,
            conversion_rate=round(overall * 100, 1) if converted else None,
            leading=leading,
            empty=empty,
            regressions=regressions,
            deeper_clicks=deeper,
            min_clicks=MIN_CLICKS,
            min_searches=WELL_SEARCHED,
            recorded=rows.exists(),
            popular=self._popular(),
            popularity_days=recording.retention_days(),
            popularity_ranks=bool(ranking_fields(self.index)),
            popularity_missing=not fields_of(self.index),
            reformulations=self._reformulations(current, start),
            suggested=self._suggested(),
            can_suggest=access.has_perm(request, *access.SUGGEST),
        )
        return self.respond(request, context)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        """Hide, show again or add a suggested search."""
        query = normalise(request.POST.get("query", ""))
        action = request.POST.get("action", "")
        if query and action in ("hide", "add"):
            changes.decide_suggestion(name, query, hidden=action == "hide")
            said = (
                _("Hid “%(q)s” from suggestions.")
                if action == "hide"
                else _("“%(q)s” is suggested to those who type its start.")
            )
            messages.success(request, said % {"q": query})
        elif query and action == "reset":
            changes.reset_suggestion(name, query)
            messages.success(
                request, _("“%(q)s” follows the rule again.") % {"q": query}
            )
        return HttpResponseRedirect(f"{self.host.url('insights', name)}#suggested")

    def _conversions(
        self, conversions: Any, rows: list[QueryRow], overall: float
    ) -> None:
        """Each row's conversions per kind, and whether it converts well
        below the index's rate for how often it's searched."""
        for item in (
            conversions.filter(query__in=[row.query for row in rows])
            .values("query", "kind")
            .annotate(count=Sum("count"), value=Sum("value"))
        ):
            for row in rows:
                if row.query == item["query"]:
                    row.conversions[item["kind"]] = item["count"]
                    row.value += item["value"] or 0
        for row in rows:
            row.below_average = bool(
                overall
                and row.searches >= WELL_SEARCHED
                and row.converted / row.searches < overall / 2
            )

    def _leading(self, conversions: Any, current: Any) -> list[QueryRow]:
        """The searches that led to the most, with their searches."""
        best = list(
            conversions.values("query")
            .annotate(count=Sum("count"))
            .order_by("-count", "query")
            .values_list("query", flat=True)[:SHOWN]
        )
        if not best:
            return []
        searched = {
            item["query"]: item
            for item in current.filter(query__in=best)
            .values("query")
            .annotate(total=Sum("searches"), zero=Sum("zero_results"), last=Max("day"))
        }
        rows = [
            QueryRow(
                query,
                searched.get(query, {}).get("total") or 0,
                searched.get(query, {}).get("zero") or 0,
                searched.get(query, {}).get("last") or clock.today(),
            )
            for query in best
        ]
        self._conversions(conversions, rows, 0)
        for row in rows:
            self._links(row)
        return rows

    def _popular(self) -> list[PopularRow]:
        """The items visitors click and buy most, named in one search."""
        found = popularity.top_documents(self.index, SHOWN)
        named = titles(self.index, self.request, [item.document_id for item in found])
        search = self.host.url("search", self.index._meta.name)
        rows = []
        for item in found:
            title = named.get(item.document_id, "")
            rows.append(
                PopularRow(
                    title,
                    item.document_id,
                    item.clicks,
                    item.conversions,
                    round(item.score * 100),
                    f"{search}?{urlencode({'q': title})}" if title else "",
                )
            )
        return rows

    def _reformulations(self, current: Any, start: dt.date) -> list[dict[str, Any]]:
        """What people searched next in the period, most often first, with
        how often the first search found nothing: where it did, a synonym is
        the likely fix."""
        name = self.index._meta.name
        pairs = list(
            SearchReformulation.objects.filter(index_name=name, day__gte=start)
            .values("from_query", "to_query")
            .annotate(count=Sum("count"))
            .filter(count__gte=REFORMULATIONS_MIN)
            .order_by("-count", "from_query")[:SHOWN]
        )
        stats = {
            item["query"]: item
            for item in current.filter(query__in=[pair["from_query"] for pair in pairs])
            .values("query")
            .annotate(searches=Sum("searches"), zero=Sum("zero_results"))
        }
        relevance = (
            self.host.url("relevance", name)
            if access.has_perm(self.request, access.ADD_SYNONYM)
            else ""
        )
        found = []
        for pair in pairs:
            first = stats.get(pair["from_query"])
            rule = f"{pair['from_query']} => {pair['to_query']}"
            found.append(
                {
                    "pair": pair,
                    "zero_share": round(first["zero"] * 100 / first["searches"])
                    if first and first["searches"]
                    else None,
                    "synonym_url": f"{relevance}?{urlencode({'rule': rule})}"
                    if relevance
                    else "",
                }
            )
        return found

    def _suggested(self) -> dict[str, Any]:
        """What the autocomplete offers from searches people made, and the
        admin's own decisions."""
        name = self.index._meta.name
        decided = SuggestedSearch.objects.filter(index_name=name)
        hidden = [row for row in decided if row.hidden]
        return {
            "popular": list(
                recording.popular(name, hidden=[row.query for row in hidden])[:SHOWN]
            ),
            "added": [row for row in decided if not row.hidden],
            "hidden": hidden,
            "min_visitors": recording.suggest_min_visitors(),
        }

    def _rows(
        self, current: Any, previous: Any, order: str, limit: int
    ) -> list[QueryRow]:
        """The queries of ``current``, by ``order`` (``-total`` searches or
        ``-zero`` results), each with its searches in ``previous``."""
        grouped = (
            current.values("query")
            .annotate(
                total=Sum("searches"),
                zero=Sum("zero_results"),
                last=Max(
                    "day", filter=Q(zero_results__gt=0) if order == "-zero" else None
                ),
                clicked=Sum("clicks"),
                positions=Sum("click_positions"),
                audience=Sum("visitors"),
            )
            .order_by(order, "query")
        )
        if order == "-zero":
            grouped = grouped.filter(zero__gt=0)
        found = [
            QueryRow(
                item["query"],
                item["total"],
                item["zero"],
                item["last"],
                item["clicked"] or 0,
                item["positions"] or 0,
                visitors=item["audience"],
            )
            for item in grouped[:limit]
        ]
        before = dict(
            previous.filter(query__in=[row.query for row in found])
            .values("query")
            .annotate(total=Sum("searches"))
            .values_list("query", "total")
        )
        for row in found:
            row.previous = before.get(row.query, 0)
        return found

    def _check_fixes(self, rows: list[QueryRow], start: dt.date) -> None:
        """Search again for what found nothing: synonyms or new documents
        may have fixed it since."""
        for row in rows:
            explained = rewrites.explain(self.index._meta.name, row.query)
            if explained["synonyms"]:
                row.rules.append(_("synonyms"))
            if explained["curations"]:
                row.rules.append(_("curated"))
            try:
                search = (
                    console_search(self.index, self.request)
                    .query(row.query)
                    .page(1, size=1)
                    .cache(False)
                )
                chosen = first_match(search, spelling=True)
                if chosen.suggestion is None:
                    row.finds_now = chosen.results.total
                else:
                    row.finds_now = 0
                    row.did_you_mean = chosen.suggestion.text
                    row.did_you_mean_finds = chosen.results.total
            except (SiftError, ValueError, TypeError):
                row.finds_now = None
        nexts = (
            SearchReformulation.objects.filter(
                index_name=self.index._meta.name,
                from_query__in=[row.query for row in rows],
                day__gte=start,
            )
            .values("from_query", "to_query")
            .annotate(count=Sum("count"))
            .order_by("-count", "to_query")
        )
        then: dict[str, str] = {}
        for item in nexts:
            then.setdefault(item["from_query"], item["to_query"])
        for row in rows:
            row.then_searched = then.get(row.query, "")

    def _links(self, row: QueryRow) -> None:
        name = self.index._meta.name
        row.try_url = f"{self.host.url('search', name)}?{urlencode({'q': row.query})}"
        if access.has_perm(self.request, *access.VIEW_CURATIONS):
            existing = self._curations.get(tuple(words(row.query)))
            row.curate_url = (
                self.host.url("curation", name, existing)
                if existing is not None
                else f"{self.host.url('curation_new', name)}?{urlencode({'q': row.query})}"
            )
        if access.has_perm(self.request, access.ADD_SYNONYM):
            relevance = self.host.url("relevance", name)
            row.synonym_url = f"{relevance}?{urlencode({'rule': f'{row.query}, '})}"
            fix = row.did_you_mean if row.did_you_mean_finds else row.then_searched
            if fix:
                # One way: the misspelling or other word finds the right one.
                rule = f"{row.query} => {fix}"
                row.fix_url = f"{relevance}?{urlencode({'rule': rule})}"
