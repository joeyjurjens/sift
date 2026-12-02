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
    from django_sift.models import SearchQuery

    empty = 1 if not results.total else 0
    key = {"index_name": results.index._meta.name, "query": query}
    try:
        updated = SearchQuery.objects.filter(**key).update(
            searches=F("searches") + 1,
            zero_results=F("zero_results") + empty,
            last_seen=timezone.now(),
        )
        if not updated:
            try:
                with transaction.atomic():
                    SearchQuery.objects.create(**key, searches=1, zero_results=empty)
            except IntegrityError:  # created meanwhile by another request
                SearchQuery.objects.filter(**key).update(
                    searches=F("searches") + 1, zero_results=F("zero_results") + empty
                )
    except Exception:  # noqa: BLE001 - analytics must never break a search
        logger.warning("Couldn't record a search query.", exc_info=True)


def prune() -> int:
    """Remove queries not searched within the retention period; returns how many."""
    from django_sift.models import SearchQuery

    days = int(_config().get("retention_days", 90))
    cutoff = timezone.now() - dt.timedelta(days=days)
    deleted, _ = SearchQuery.objects.filter(last_seen__lt=cutoff).delete()
    return deleted
