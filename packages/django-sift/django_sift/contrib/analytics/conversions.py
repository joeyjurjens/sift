"""What searches lead to: purchases, bookings, sign-ups.

A click on a search result is remembered in the visitor's session: the
search, the result and when (``remember_clicks``, on by default). When the
visitor later does what the site is for, the project says so::

    from django_sift.contrib.analytics import conversions


    def checkout_done(request, order):
        for line in order.lines.all():
            conversions.record(request, line.product, "purchase", value=line.total)

and the conversion counts for the latest search in which the visitor
clicked that object, within ``attribution_hours`` of the click (24 by
default), once per kind for each click. ``record()`` sends
``django_sift.signals.conversion_recorded``, which analytics counts and
other receivers can forward.
"""

import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

from django.http import HttpRequest

from django_sift.contrib.analytics.recording import config
from django_sift.indexes import ModelIndex
from django_sift.indexing import tracking
from django_sift.signals import conversion_recorded
from django_sift.suggestions.searches import MAX_LENGTH
from python_sift.registry import registry
from python_sift.schema.index import Index

SESSION_KEY = "sift_clicked"
REMEMBERED = 30
"""Clicks a session keeps, the latest ones."""
KIND = re.compile(r"^[a-z0-9_-]{1,40}$")


def attribution_seconds() -> int:
    return int(float(config().get("attribution_hours", 24)) * 3600)


def remembers_clicks() -> bool:
    return bool(config().get("remember_clicks", True))


def remember(request: HttpRequest, index_name: str, text: str, doc_id: str) -> None:
    """Keep a click on result ``doc_id`` of a search for ``text`` in the
    visitor's session, for a conversion to find later."""
    session = getattr(request, "session", None)
    text = text.strip()[:MAX_LENGTH]
    if session is None or not text or not doc_id or not remembers_clicks():
        return
    now = int(time.time())
    kept = [
        click
        for click in _clicks(session, now)
        if (click["i"], click["d"]) != (index_name, doc_id)
    ]
    kept.append({"i": index_name, "q": text, "d": doc_id, "t": now, "k": []})
    session[SESSION_KEY] = kept[-REMEMBERED:]


def record(
    request: HttpRequest,
    target: Any,
    kind: str,
    *,
    value: Any = None,
    index: type[ModelIndex] | str | None = None,
) -> bool:
    """Credit ``kind`` to the search that led the visitor to ``target``: a
    model instance (any index fed by its model, or ``index``: the class or
    its registered name), or a document id with ``index``. ``value`` (a
    number) adds up per search: an order line's total, say.

    Returns whether a search was credited: a visitor who didn't come from
    search, or came too long ago, credits none. ``kind`` is a name you
    choose: lowercase letters, digits, ``_`` and ``-``, up to 40
    characters."""
    if not KIND.match(kind):
        raise ValueError(
            f"Conversion kind {kind!r} isn't valid: use lowercase letters, "
            'digits, "_" and "-", up to 40 characters, e.g. "purchase".'
        )
    try:
        worth = None if value is None else Decimal(str(value))
    except InvalidOperation:
        raise ValueError(f"A conversion's value is a number, not {value!r}.") from None
    session = getattr(request, "session", None)
    if session is None:
        return False
    wanted = _documents(target, index)
    now = int(time.time())
    clicks = _clicks(session, now)
    found = next(
        (click for click in reversed(clicks) if (click["i"], click["d"]) in wanted),
        None,
    )
    if found is None or kind in found["k"] or found["i"] not in registry:
        return False
    found["k"].append(kind)
    session[SESSION_KEY] = clicks
    conversion_recorded.send(
        sender=registry.get(found["i"]),
        request=request,
        query=found["q"],
        document_id=found["d"],
        kind=kind,
        value=worth,
    )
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


def _documents(target: Any, index: type[Index] | str | None) -> set[tuple[str, str]]:
    """(index name, document id) pairs ``target`` may be clicked as."""
    if index is not None:
        found = registry.get(index) if isinstance(index, str) else index
        doc_id = (
            str(target)
            if isinstance(target, str | int)
            else found.get_document_id(target)
        )
        return {(found._meta.name, doc_id)}
    if isinstance(target, str | int):
        raise TypeError("A document id needs index=: the index it was found in.")
    return {
        (found._meta.name, found.get_document_id(target))
        for found in tracking.indexes_for(type(target))
    }
