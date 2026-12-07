"""Recording what visitors search for (``SEARCH_ANALYTICS``).

    SEARCH_ANALYTICS = {
        "enabled": True,
        "retention_days": 90,  # rows not searched for this long are pruned
        "suggest_min_searches": 5,  # how often a search is made before it's suggested
    }

Off until enabled: it writes to the database on each search, and search text
can be personal, so it's the site's choice. Only first pages of text searches
are counted (paging through results is one search), autocomplete isn't, and
nothing about the visitor is stored. ``manage.py sift prune`` (or the
``prune_search_queries`` task) removes rows older than the retention period.

Suggestions: the autocomplete offers searches people made, as they type
(``popular_searches``): only ones made at least ``suggest_min_searches``
times that mostly found something, since search text can be personal and
a search made once shouldn't reach other visitors. Admins hide or add
suggestions (``models.SuggestedSearch``). Reformulations: a search followed
soon by another from the same visitor (sift.js sends the previous one
along) is counted per pair (``record_reformulation``), for Insights to
offer as synonyms; nothing about the visitor is kept.

Clicks: results marked ``data-sift-hit="<id>" data-sift-position="<n>"``
in a page that sift.js runs (``searchForm``) send a beacon to the search
view when clicked, counted on the query's rows (``record_click``), and
remembered in the visitor's session for what they do next: purchases,
bookings, sign-ups (``django_sift.analytics.conversions``).
"""

import datetime as dt
import logging
from typing import Any

from django.conf import settings
from django.db import IntegrityError, models, transaction
from django.db.models import F
from django.utils import timezone

from python_sift.query.spelling import typed_words
from python_sift.results import Results

logger = logging.getLogger(__name__)


def _config() -> dict[str, Any]:
    return dict(getattr(settings, "SEARCH_ANALYTICS", None) or {})


def enabled() -> bool:
    return bool(_config().get("enabled"))


def normalise(text: str) -> str:
    return " ".join(typed_words(text))[:200]


def record(results: Results[Any]) -> None:
    """Count a search, if analytics are on and it was a first page of text."""
    if (
        not enabled()
        or not results.query_text
        or results.page != 1
        or results.spec.after
    ):
        return
    query = normalise(results.query_text)
    if not query:
        return
    from django_sift.models import SearchQuery, SearchQueryDay

    empty = 1 if not results.total else 0
    key = {"index_name": results.index._meta.name, "query": query}
    try:
        _count_search(SearchQuery, key, empty, last_seen=timezone.now())
        _count_search(SearchQueryDay, {**key, "day": timezone.localdate()}, empty)
    except Exception:  # noqa: BLE001 - analytics must never break a search
        logger.warning("Couldn't record a search query.", exc_info=True)


MAX_POSITION = 1000


def record_click(index_name: str, text: str, position: int) -> bool:
    """Count a click on the result at ``position`` (1 for the first) after a
    search for ``text``. Only queries already counted get clicks, so made-up
    requests can't add rows; returns whether one was counted."""
    if not enabled() or not 1 <= position <= MAX_POSITION:
        return False
    query = normalise(text)
    if not query:
        return False
    from django_sift.models import SearchQuery, SearchQueryDay

    key = {"index_name": index_name, "query": query}
    counted = {
        "clicks": F("clicks") + 1,
        "click_positions": F("click_positions") + position,
    }
    try:
        if not SearchQuery.objects.filter(**key).update(**counted):
            return False
        SearchQueryDay.objects.filter(**key, day=timezone.localdate()).update(**counted)
    except Exception:  # noqa: BLE001 - analytics must never break a page
        logger.warning("Couldn't record a click.", exc_info=True)
        return False
    return True


MIN_SEARCHES = 5


def suggest_min_searches() -> int:
    return int(_config().get("suggest_min_searches", MIN_SEARCHES))


def popular_searches(index_name: str, text: str, limit: int) -> list[str]:
    """Searches to suggest to someone typing ``text``: the admin's own first,
    then searches made at least ``suggest_min_searches`` times that found
    something at least half of the time, most made first. A search matches
    when it, or one of its words, starts with what's typed."""
    typed = normalise(text)
    if not typed or limit <= 0:
        return []
    from django.db.models import Q

    from django_sift.models import SearchQuery, SuggestedSearch

    matches = Q(query__startswith=typed) | Q(query__contains=f" {typed}")
    decided = SuggestedSearch.objects.filter(matches, index_name=index_name)
    hidden = set(decided.filter(hidden=True).values_list("query", flat=True))
    found = list(decided.filter(hidden=False).values_list("query", flat=True))
    if enabled():
        popular = (
            SearchQuery.objects.filter(
                matches,
                index_name=index_name,
                searches__gte=suggest_min_searches(),
                zero_results__lte=F("searches") / 2,
            )
            .exclude(query__in=hidden)
            .order_by("-searches", "query")
            .values_list("query", flat=True)[: limit * 2]
        )
        found += list(popular)
    return [query for query in dict.fromkeys(found) if query != typed][:limit]


def record_reformulation(index_name: str, previous: str, current: str) -> None:
    """Count ``current`` searched after ``previous``. Refinements (one the
    start of the other: "couch", "couch cover") aren't reformulations."""
    if not enabled():
        return
    before, after = normalise(previous), normalise(current)
    if not before or not after or after.startswith(before) or before.startswith(after):
        return
    from django_sift.models import SearchReformulation

    key = {"index_name": index_name, "from_query": before, "to_query": after}
    try:
        # last_seen is auto_now, which update() doesn't touch: set it, or
        # prune() takes pairs still being made.
        increment(
            SearchReformulation,
            key,
            {"count": 1},
            also={"last_seen": timezone.now()},
        )
    except Exception:  # noqa: BLE001 - analytics must never break a search
        logger.warning("Couldn't record a reformulation.", exc_info=True)


def _count_search(
    model: type[models.Model], key: dict[str, Any], empty: int, **also: Any
) -> None:
    """Add one search to ``model``'s row for ``key``, made if it's new."""
    increment(model, key, {"searches": 1, "zero_results": empty}, also=also)


def increment(
    model: type[models.Model],
    key: dict[str, Any],
    amounts: dict[str, Any],
    *,
    also: dict[str, Any] | None = None,
) -> None:
    """Add ``amounts`` to ``model``'s row for ``key``, made with them if it's
    new; ``also`` sets other columns. Concurrent requests may both find no
    row: the one whose insert fails adds to the other's."""
    added = {name: F(name) + amount for name, amount in amounts.items()}
    rows = model._default_manager.filter(**key)
    if rows.update(**added, **(also or {})):
        return
    try:
        with transaction.atomic():
            model._default_manager.create(**key, **amounts, **(also or {}))
    except IntegrityError:  # made meanwhile by another request
        rows.update(**added, **(also or {}))


def prune() -> int:
    """Remove queries not searched within the retention period; returns how many."""
    from django_sift.models import (
        SearchConversion,
        SearchQuery,
        SearchQueryDay,
        SearchReformulation,
    )

    days = int(_config().get("retention_days", 90))
    cutoff = timezone.now() - dt.timedelta(days=days)
    deleted, _ = SearchQuery.objects.filter(last_seen__lt=cutoff).delete()
    SearchQueryDay.objects.filter(day__lt=cutoff.date()).delete()
    SearchConversion.objects.filter(day__lt=cutoff.date()).delete()
    SearchReformulation.objects.filter(last_seen__lt=cutoff).delete()
    return deleted
