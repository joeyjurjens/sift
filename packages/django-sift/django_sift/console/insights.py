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
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from django_sift import analytics, rewrites
from django_sift.console import access
from django_sift.console.base import IndexPage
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


def _totals(rows: Any) -> dict[str, int]:
    found = rows.aggregate(searches=Sum("searches"), zero=Sum("zero_results"))
    return {
        "searches": found["searches"] or 0,
        "zero": found["zero"] or 0,
        "queries": rows.values("query").distinct().count(),
    }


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
            .annotate(total=Sum("searches"), zero=Sum("zero_results"), last=Max("day"))
            .order_by(order, "query")[:limit]
        )
        found = [
            QueryRow(item["query"], item["total"], item["zero"], item["last"])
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
                    self.index.search()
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
        try:
            add = reverse("admin:django_sift_synonymrule_add")
        except NoReverseMatch:
            return
        if access.has_perm(self.request, "django_sift.add_synonymrule"):
            row.synonym_url = (
                f"{add}?{urlencode({'rule': f'{row.query}, ', 'index_name': name})}"
            )
