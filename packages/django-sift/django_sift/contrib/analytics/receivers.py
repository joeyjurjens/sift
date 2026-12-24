"""Analytics as a receiver of django-sift's signals (``django_sift.signals``)."""

from decimal import Decimal
from typing import Any

from django.http import HttpRequest

from django_sift.contrib.analytics import conversions, popularity, recording
from django_sift.signals import conversion_recorded, result_clicked, search_performed
from python_sift.schema.index import Index


def searched(
    sender: type[Index],
    request: HttpRequest,
    query: str,
    total: int,
    previous: str = "",
    **kwargs: Any,
) -> None:
    name = sender._meta.name
    recording.record_search(request, name, query, total)
    if previous:
        recording.record_reformulation(request, name, previous, query)


def clicked(
    sender: type[Index],
    request: HttpRequest,
    query: str,
    document_id: str,
    position: int,
    **kwargs: Any,
) -> None:
    name = sender._meta.name
    if recording.record_click(request, name, query, position):
        conversions.remember(request, name, query, document_id)
        popularity.record_click(request, sender, document_id, position)


def converted(
    sender: type[Index],
    request: HttpRequest,
    query: str,
    document_id: str,
    kind: str,
    value: Decimal | None = None,
    reported: bool = False,
    **kwargs: Any,
) -> None:
    if recording.record_conversion(request, sender._meta.name, query, kind, value):
        popularity.record_conversion(
            request, sender, document_id, kind, reported=reported
        )


def connect() -> None:
    uid = "django_sift.contrib.analytics"
    search_performed.connect(searched, dispatch_uid=uid)
    result_clicked.connect(clicked, dispatch_uid=uid)
    conversion_recorded.connect(converted, dispatch_uid=uid)
