"""What searches lead to: purchases, bookings, sign-ups (``SEARCH_ANALYTICS``).

A click on a search result is remembered in the visitor's session: the
search, the result and when. When the visitor later does what the site is
for, the project says so::

    from django_sift.analytics import conversions

    def checkout_done(request, order):
        for line in order.lines.all():
            conversions.record(request, line.product, "purchase", value=line.total)

and the conversion counts for the search that led to that product (the
latest, within ``attribution_hours`` of the click, 24 by default), once
per kind for each click. A button on the result itself, an "add to cart"
in the result card marked ``data-sift-convert="add_to_cart"``, counts at
once through sift.js; the kinds it may send are ``beacon_kinds``
(``["add_to_cart"]`` by default), so a forged beacon can't make up others.

    SEARCH_ANALYTICS = {
        "enabled": True,
        "attribution_hours": 24,
        "beacon_kinds": ["add_to_cart", "save"],
    }

The counts (``models.SearchConversion``) are per search, kind and day, with
nothing about the visitor; the session holds the visitor's own recent
searches and clicks, and only while it lasts. Without analytics enabled, or
without Django's sessions, nothing is remembered or counted.
"""

import logging
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import HttpRequest
from django.utils import timezone

from django_sift import analytics
from django_sift.indexing import tracking

logger = logging.getLogger(__name__)

SESSION_KEY = "sift_clicked"
REMEMBERED = 30
"""Clicks a session keeps, the latest ones."""
KIND = re.compile(r"^[a-z0-9_-]{1,40}$")
MAX_VALUE = Decimal("1e9")


def attribution_seconds() -> int:
    return int(float(analytics._config().get("attribution_hours", 24)) * 3600)


def beacon_kinds() -> frozenset[str]:
    return frozenset(analytics._config().get("beacon_kinds", ["add_to_cart"]))


def remember(request: HttpRequest, index_name: str, text: str, doc_id: str) -> None:
    """Keep a click on result ``doc_id`` of a search for ``text`` in the
    visitor's session, for a conversion to find later."""
    session = getattr(request, "session", None)
    query = analytics.normalise(text)
    if session is None or not query or not doc_id or len(doc_id) > 200:
        return
    now = int(time.time())
    kept = [
        click
        for click in _clicks(session, now)
        if (click["i"], click["d"]) != (index_name, doc_id)
    ]
    kept.append({"i": index_name, "q": query, "d": doc_id, "t": now, "k": []})
    session[SESSION_KEY] = kept[-REMEMBERED:]


def record(
    request: HttpRequest,
    target: Any,
    kind: str = "purchase",
    *,
    value: Any = None,
    index: Any = None,
) -> bool:
    """Count ``kind`` for the search that led the visitor to ``target``: a
    model instance (any index fed by its model), or a document id with
    ``index``. ``value`` (a number) adds up per search: an order line's
    total. Returns whether a search was credited; a visitor who didn't come
    from search, or came too long ago, credits none."""
    if not analytics.enabled():
        return False
    session = getattr(request, "session", None)
    if session is None or not KIND.match(kind):
        return False
    wanted = _documents(target, index)
    now = int(time.time())
    clicks = _clicks(session, now)
    found = next(
        (click for click in reversed(clicks) if (click["i"], click["d"]) in wanted),
        None,
    )
    if found is None or kind in found["k"]:
        return False
    if not count(found["i"], found["q"], kind, value):
        return False
    found["k"].append(kind)
    session[SESSION_KEY] = clicks
    return True


def count(index_name: str, query: str, kind: str, value: Any = None) -> bool:
    """Add one ``kind`` to the search ``query``'s row for today, if that
    search was counted (so made-up requests add no rows)."""
    from django_sift.models import SearchConversion, SearchQuery

    if not KIND.match(kind):
        return False
    worth = _value(value)
    key = {
        "index_name": index_name,
        "query": query,
        "day": timezone.localdate(),
        "kind": kind,
    }
    try:
        if not SearchQuery.objects.filter(index_name=index_name, query=query).exists():
            return False
        counted = {"count": F("count") + 1, "value": F("value") + worth}
        if SearchConversion.objects.filter(**key).update(**counted):
            return True
        try:
            with transaction.atomic():
                SearchConversion.objects.create(**key, count=1, value=worth)
        except IntegrityError:  # made meanwhile by another request
            SearchConversion.objects.filter(**key).update(**counted)
    except Exception:  # noqa: BLE001 - analytics must never break a page
        logger.warning("Couldn't record a conversion.", exc_info=True)
        return False
    return True


def _clicks(session: Any, now: int) -> list[dict[str, Any]]:
    """The session's clicks still within the attribution window."""
    stored = session.get(SESSION_KEY) or []
    oldest = now - attribution_seconds()
    return [
        click
        for click in stored
        if isinstance(click, dict)
        and isinstance(click.get("t"), int)
        and click["t"] >= oldest
    ]


def _documents(target: Any, index: Any) -> set[tuple[str, str]]:
    """(index name, document id) pairs ``target`` may be clicked as."""
    if index is not None:
        found = index if isinstance(index, type) else None
        name = found._meta.name if found is not None else str(index)
        doc_id = (
            found.get_document_id(target)
            if found is not None and not isinstance(target, str | int)
            else str(target)
        )
        return {(name, doc_id)}
    if isinstance(target, str | int):
        raise TypeError("A document id needs index=: the index it was found in.")
    return {
        (found._meta.name, found.get_document_id(target))
        for found in tracking.indexes_for(type(target))
    }


def _value(value: Any) -> Decimal:
    if value is None:
        return Decimal(0)
    try:
        worth = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    if not worth.is_finite() or abs(worth) >= MAX_VALUE:
        return Decimal(0)
    return worth.quantize(Decimal("0.01"))
