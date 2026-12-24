"""Counting searches, clicks, reformulations and conversions per day.

Only the search text is kept, normalised, with counts. Visitors are told
apart only to count how many different ones made a search each day: a
keyed hash of their client (``django_sift.clients``) and the search is
kept in the coordination cache until the day is over, never in the
database. What each document's clicks and conversions add up to is
``popularity``'s. Requests from obvious bots (by their User-Agent) aren't counted.
"""

import datetime as dt
import logging
import math
import re
import traceback
from collections.abc import Collection
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import IntegrityError, models, transaction
from django.db.models import F, QuerySet, Sum
from django.http import HttpRequest

from django_sift import clock
from django_sift.clients import client_digest
from django_sift.contrib.analytics.models import (
    SearchConversion,
    SearchQueryDay,
    SearchReformulation,
    SearchResultDay,
)
from django_sift.contrib.analytics.settings import (
    attribution_hours,
    retention_days,
    suggest_min_visitors,
)
from django_sift.coordination import coordination_cache
from django_sift.suggestions.searches import matching, normalise

logger = logging.getLogger(__name__)

MAX_POSITION = 1000
MAX_VALUE = Decimal("1e9")
BOTS = re.compile(
    r"bot\b|bot/|crawl|spider|slurp|archiver|scrapy|headless|lighthouse|"
    r"curl/|wget/|python-|python/|go-http|java/|okhttp|libwww|httpclient|"
    r"facebookexternalhit|preview|monitor|uptime",
    re.IGNORECASE,
)
"""User-Agents of crawlers, monitors and HTTP libraries: not visitors."""


def is_bot(request: HttpRequest) -> bool:
    agent = request.headers.get("User-Agent", "")
    return not agent or BOTS.search(agent) is not None


def first_today(request: HttpRequest, what: str, *parts: str) -> bool:
    """Whether this is the first time today that the visitor did ``what``
    with ``parts``."""
    day = clock.today().isoformat()
    key = f"sift:{what}:{client_digest(request, *parts, day)}"
    return coordination_cache().add(key, True, timeout=25 * 3600)


def log_failure(what: str, error: Exception) -> None:
    """Log where ``error`` came from, without its message: a database's can
    quote the row, and so what a visitor searched for."""
    where = "".join(traceback.format_tb(error.__traceback__))
    logger.warning("%s %s at:\n%s", what, type(error).__name__, where)


def record_search(request: HttpRequest, index_name: str, text: str, total: int) -> None:
    query = normalise(text)
    if not query or is_bot(request):
        return
    try:
        visitor = int(first_today(request, "visitor", index_name, query))
    except Exception as error:  # noqa: BLE001 - analytics must never break a search
        # A cache outage can't establish that two visitors are different.
        visitor = 0
        log_failure("Couldn't count a distinct search visitor.", error)
    amounts = {
        "searches": 1,
        "zero_results": 0 if total else 1,
        "visitors": visitor,
    }
    key = {"index_name": index_name, "query": query, "day": clock.today()}
    try:
        increment(SearchQueryDay, key, amounts)
    except Exception as error:  # noqa: BLE001 - analytics must never break a search
        log_failure("Couldn't record a search query.", error)


def record_reformulation(
    request: HttpRequest, index_name: str, previous: str, current: str
) -> None:
    """Count ``current`` searched after ``previous``. Refinements (one the
    start of the other: "lamp", "lamp shade") aren't reformulations."""
    before, after = normalise(previous), normalise(current)
    if not before or not after or after.startswith(before) or before.startswith(after):
        return
    if is_bot(request):
        return
    key = {
        "index_name": index_name,
        "from_query": before,
        "to_query": after,
        "day": clock.today(),
    }
    try:
        increment(SearchReformulation, key, {"count": 1})
    except Exception as error:  # noqa: BLE001 - analytics must never break a search
        log_failure("Couldn't record a reformulation.", error)


def searched_since(index_name: str, query: str, days: int) -> bool:
    """Whether ``query`` was recorded today or in the ``days`` before:
    clicks and conversions count only for searches that were, so made-up
    requests add no rows."""
    since = clock.today() - dt.timedelta(days=days)
    return SearchQueryDay.objects.filter(
        index_name=index_name, query=query, day__gte=since
    ).exists()


def record_click(
    request: HttpRequest, index_name: str, text: str, position: int
) -> bool:
    """Count a click on the result at ``position`` (1 for the first) after a
    search for ``text``, made today or yesterday. Returns whether it was
    counted."""
    query = normalise(text)
    if not query or not 1 <= position <= MAX_POSITION or is_bot(request):
        return False
    try:
        if not searched_since(index_name, query, 1):
            return False
        key = {"index_name": index_name, "query": query, "day": clock.today()}
        increment(SearchQueryDay, key, {"clicks": 1, "click_positions": position})
    except Exception as error:  # noqa: BLE001 - analytics must never break a page
        log_failure("Couldn't record a click.", error)
        return False
    return True


def attribution_days() -> int:
    return max(1, math.ceil(attribution_hours() / 24))


def record_conversion(
    request: HttpRequest, index_name: str, text: str, kind: str, value: Any = None
) -> bool:
    """Add one ``kind`` to today's count for the search ``text``, if that
    search was recorded within the attribution window."""
    query = normalise(text)
    if not query or is_bot(request):
        return False
    key = {
        "index_name": index_name,
        "query": query,
        "day": clock.today(),
        "kind": kind,
    }
    try:
        if not searched_since(index_name, query, attribution_days()):
            return False
        increment(SearchConversion, key, {"count": 1, "value": _worth(value)})
    except Exception as error:  # noqa: BLE001 - analytics must never break a page
        log_failure("Couldn't record a conversion.", error)
        return False
    return True


def _worth(value: Any) -> Decimal:
    if value is None:
        return Decimal(0)
    try:
        worth = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    if not worth.is_finite() or abs(worth) >= MAX_VALUE:
        return Decimal(0)
    return worth.quantize(Decimal("0.01"))


def increment(
    model: type[models.Model], key: dict[str, Any], amounts: dict[str, Any]
) -> None:
    """Add ``amounts`` to ``model``'s row for ``key``, made with them if it's
    new. Concurrent requests may both find no row: the one whose insert
    fails adds to the other's."""
    added = {name: F(name) + amount for name, amount in amounts.items()}
    rows = model._default_manager.filter(**key)
    if rows.update(**added):
        return
    try:
        with transaction.atomic():
            model._default_manager.create(**key, **amounts)
    except IntegrityError:  # made meanwhile by another request
        rows.update(**added)


def window_start() -> dt.date:
    """The first day the retention period keeps."""
    return clock.today() - dt.timedelta(days=retention_days() - 1)


def popular(index_name: str, *, typed: str = "", hidden: Collection[str] = ()) -> Any:
    """The searches that may be suggested to other visitors, most searched
    first, over the retention period: made by at least
    ``suggest_min_visitors`` visitors, and finding something at least half
    of the time. Each row has ``query``, ``searches``, ``visitors`` and
    ``zero``."""
    rows: QuerySet[Any] = SearchQueryDay.objects.filter(
        index_name=index_name, day__gte=window_start()
    )
    if typed:
        rows = rows.filter(matching(typed))
    return (
        rows.exclude(query__in=hidden)
        .values("query")
        .annotate(
            searches=Sum("searches"),
            visitors=Sum("visitors"),
            zero=Sum("zero_results"),
        )
        .filter(visitors__gte=suggest_min_visitors(), zero__lte=F("searches") / 2)
        .order_by("-searches", "query")
    )


def popular_searches(
    index_name: str, typed: str, limit: int, hidden: Collection[str]
) -> list[str]:
    """``django_sift.suggestions.searches``'s source: the popular searches matching
    ``typed``."""
    return [
        row["query"] for row in popular(index_name, typed=typed, hidden=hidden)[:limit]
    ]


def prune() -> int:
    """Remove the counts of days older than the retention period; returns
    how many rows of searches went."""
    cutoff = window_start()
    deleted, _ = SearchQueryDay.objects.filter(day__lt=cutoff).delete()
    SearchConversion.objects.filter(day__lt=cutoff).delete()
    SearchReformulation.objects.filter(day__lt=cutoff).delete()
    SearchResultDay.objects.filter(day__lt=cutoff).delete()
    return deleted
