"""Signals about what visitors do with search, for recording it or
forwarding it to an analytics service. ``django_sift.contrib.analytics``
is one receiver; a project can connect its own::

    from django.dispatch import receiver

    from django_sift.signals import search_performed


    @receiver(search_performed)
    def send_to_posthog(sender, request, query, total, **kwargs):
        posthog.capture(
            request.session.session_key,
            "search",
            {"index": sender._meta.name, "query": query, "results": total},
        )

Each is sent with ``sender``, the index class searched, and ``request``,
Django's ``HttpRequest`` (also from DRF views). A view with
``send_search_signals = False`` sends none of them. Receivers run during the
request, so keep them quick, or hand the work to a task queue.
"""

from django.dispatch import Signal

search_performed = Signal()
"""A visitor searched. Sent once per search with text: for its first page,
not for the pages after it, by ``SearchView``, ``SearchJsonView``, their
async variants and DRF's ``SearchAPIView``. Searches made while typing in a
live search box (sift.js) aren't sent; sift.js reports the one the visitor
stopped at, and that one is sent.

Arguments: ``query``, the text as typed; ``total``, how many results it
found; ``previous``, the visitor's search just before this one when
sift.js sent it, else ``""``."""

result_clicked = Signal()
"""A visitor clicked a search result: sift.js reports clicks on results
marked ``data-sift-hit`` to the search view.

Arguments: ``query``, the search whose result was clicked; ``document_id``,
the result's id; ``position``, where it was in the results, 1 for the
first. These come from the browser, so anyone can send made-up ones."""

conversion_recorded = Signal()
"""A search led to a conversion: a purchase, a booking, a sign-up. Sent
for a button marked ``data-sift-convert`` in a search result (only for the
kinds the view's ``conversion_kinds`` allow), and by
``django_sift.contrib.analytics.conversions.record()``, which finds the
search that led to the visitor's conversion.

Arguments: ``query``, the search; ``document_id``, the result it led to;
``kind``, what happened (``"purchase"``, ``"add_to_cart"``); ``value``,
what it was worth as a ``Decimal``, or None; ``reported``, True when the
project's own code recorded it, False when it came from the browser, where
anyone can send made-up ones."""
