"""Recording what visitors search for (``SEARCH_ANALYTICS``).

    SEARCH_ANALYTICS = {
        "enabled": True,
        "retention_days": 90,  # rows not searched for this long are pruned
    }

Off until enabled: it writes to the database on each search, and search text
can be personal, so it's the site's choice. Only first pages of text searches
are counted (paging through results is one search), autocomplete isn't, and
nothing about the visitor is stored. ``manage.py sift prune`` (or the
``prune_search_queries`` task) removes rows older than the retention period.

Clicks: results marked ``data-sift-hit="<id>" data-sift-position="<n>"``
in a page that sift.js runs (``searchForm``) send a beacon to the search
view when clicked, counted on the query's rows (``record_click``).
"""

import datetime as dt
import logging
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from sift.query.spelling import words

logger = logging.getLogger(__name__)


def _config() -> dict[str, Any]:
    return dict(getattr(settings, "SEARCH_ANALYTICS", None) or {})


def enabled() -> bool:
    return bool(_config().get("enabled"))


def normalise(text: str) -> str:
    return " ".join(words(text))[:200]


def record(results: Any) -> None:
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
        _count(SearchQuery, key, empty, last_seen=timezone.now())
        _count(SearchQueryDay, {**key, "day": timezone.localdate()}, empty)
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


def _count(model: Any, key: dict[str, Any], empty: int, **also: Any) -> None:
    """Add one search to ``model``'s row for ``key``, made if it's new."""
    counted = {"searches": F("searches") + 1, "zero_results": F("zero_results") + empty}
    if model.objects.filter(**key).update(**counted, **also):
        return
    try:
        with transaction.atomic():
            model.objects.create(**key, searches=1, zero_results=empty)
    except IntegrityError:  # made meanwhile by another request
        model.objects.filter(**key).update(**counted)


def prune() -> int:
    """Remove queries not searched within the retention period; returns how many."""
    from django_sift.models import SearchQuery, SearchQueryDay

    days = int(_config().get("retention_days", 90))
    cutoff = timezone.now() - dt.timedelta(days=days)
    deleted, _ = SearchQuery.objects.filter(last_seen__lt=cutoff).delete()
    SearchQueryDay.objects.filter(day__lt=cutoff.date()).delete()
    return deleted
