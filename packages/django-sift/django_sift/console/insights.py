"""Insights: what visitors search for, and where search lets them down.

Built from the per-day counts ``SEARCH_ANALYTICS`` records
(``models.SearchQueryDay``), over a chosen period and against the one
before it. Searches that found nothing come first, each searched again now
so the page says whether a synonym or a new product fixed it since, with
what the admin's rules already do to it and a way to act: try it in the
search preview (to pin results there) or add synonyms.
"""

import datetime as dt
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from django.db.models import Max, Sum
from django.http import HttpRequest, HttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _

from django_sift import analytics, rewrites
from django_sift.console import access, charts
from django_sift.console.base import IndexPage, console_search
from django_sift.models import Curation, SearchQueryDay
from sift.exceptions import SiftError
from sift.query.synonyms import words

PERIODS = (7, 30, 90)
"""The periods to choose from, in days."""
FIXES_CHECKED = 15
"""How many searches that found nothing are searched again on each visit."""
SHOWN = 20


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
    finds_now: int | None = None
    """For searches that found nothing: how many results they find today."""
    rules: list[str] = field(default_factory=list)
    """What the admin's rules already do to it: “synonyms”, “curated”."""
    try_url: str = ""
    synonym_url: str = ""
    curate_url: str = ""
    """Its curation's page, or a new curation for it."""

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


class Insights(IndexPage):
    tab = "insights"
    template_name = "sift/console/insights.html"

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        context["title"] = _("Insights · %(index)s") % {"index": name}
        if not access.has_perm(request, "django_sift.view_searchquery"):
            # What people type can be personal: a permission of its own.
            context["not_allowed"] = True
            return self.respond(request, context)
        days = int(request.GET.get("days", 30))
        if days not in PERIODS:
            days = 30
        today = timezone.localdate()
        start = today - dt.timedelta(days=days - 1)
        before = start - dt.timedelta(days=days)
        rows = SearchQueryDay.objects.filter(index_name=name)
        current = rows.filter(day__gte=start, day__lte=today)
        previous = rows.filter(day__gte=before, day__lt=start)
        totals, earlier = _totals(current), _totals(previous)
        daily = _days(current, start, days)
        top = self._rows(current, previous, "-total", SHOWN)
        empty = self._rows(current.filter(zero_results__gt=0), previous, "-zero", SHOWN)
        self._check_fixes(empty[:FIXES_CHECKED])
        self._curations = {
            tuple(words(query)): pk
            for pk, query in Curation.objects.filter(
                index_name=name, match_type=Curation.MatchType.EXACT
            ).values_list("pk", "query")
        }
        for row in [*top, *empty]:
            self._links(row)
        context.update(
            enabled=analytics.enabled(),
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
            empty=empty,
            recorded=rows.exists(),
        )
        return self.respond(request, context)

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
                last=Max("day"),
                clicked=Sum("clicks"),
                positions=Sum("click_positions"),
            )
            .order_by(order, "query")[:limit]
        )
        found = [
            QueryRow(
                item["query"],
                item["total"],
                item["zero"],
                item["last"],
                item["clicked"] or 0,
                item["positions"] or 0,
            )
            for item in grouped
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

    def _check_fixes(self, rows: list[QueryRow]) -> None:
        """Search again for what found nothing: synonyms or new documents
        may have fixed it since."""
        for row in rows:
            explained = rewrites.explain(self.index._meta.name, row.query)
            if explained["synonyms"]:
                row.rules.append(_("synonyms"))
            if explained["curations"]:
                row.rules.append(_("curated"))
            try:
                row.finds_now = (
                    console_search(self.index, self.request)
                    .query(row.query)
                    .page(1, size=1)
                    .cache(False)
                    .execute()
                    .total
                )
            except (SiftError, ValueError, TypeError):
                row.finds_now = None

    def _links(self, row: QueryRow) -> None:
        name = self.index._meta.name
        row.try_url = f"{self.host.url('search', name)}?{urlencode({'q': row.query})}"
        if access.has_perm(self.request, "django_sift.view_curation"):
            existing = self._curations.get(tuple(words(row.query)))
            row.curate_url = (
                self.host.url("curation", name, existing)
                if existing is not None
                else f"{self.host.url('curation_new', name)}?{urlencode({'q': row.query})}"
            )
        if access.has_perm(self.request, "django_sift.add_synonymrule"):
            relevance = self.host.url("relevance", name)
            row.synonym_url = f"{relevance}?{urlencode({'rule': f'{row.query}, '})}"
