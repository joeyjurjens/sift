"""How popular each document is, from what visitors click and buy after a
search, for ``sift.PopularityField``::

    class ProductIndex(sift.ModelIndex):
        title = sift.TextField()
        popularity = sift.PopularityField()

A document's points are what its clicks and conversions are worth, each
day's halving every ``popularity_half_life`` days:

- a click is worth the square root of its position, at most 3: the first
  result is clicked for being first, one further down for being good. That
  also keeps what ranks high from staying there for no other reason;
- a conversion is worth ``popularity_weights``' number of clicks for its
  kind, 10 unless set, and a fifth of that when a browser reported it.

A visitor counts once a day per document and kind. The score is::

    ln(1 + points / 20) / ln(1 + top / 20), at most 1

so a few clicks say next to nothing, and every tenfold of points counts
about as much as the one before, in a small shop as in a large one. ``top``
is the most points a document has, but at most five times the median of the
ten most popular ones, so one document that goes viral doesn't make the
others look unpopular, and at least 200, so nothing is popular before
visitors have shown it is.

``refresh()`` works the scores out (``manage.py sift popularity``, and the
daily ``prune_search_analytics``) and writes the documents whose score
changed. It keeps each score, so indexing a document for another reason
takes one query per batch and never works out the whole index's.
"""

import datetime as dt
import logging
import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from heapq import nlargest
from itertools import batched
from statistics import median
from typing import Any

from django.core.exceptions import ValidationError
from django.db import DataError, connections, router, transaction
from django.db.models import Case, F, FloatField, QuerySet, Sum, Value, When
from django.http import HttpRequest

from django_sift import clock
from django_sift.contrib.analytics.models import DocumentPopularity, SearchResultDay
from django_sift.contrib.analytics.recording import (
    first_today,
    increment,
    is_bot,
    log_failure,
    window_start,
)
from django_sift.contrib.analytics.settings import half_life, retention_days, weights
from django_sift.indexes import ModelIndex
from python_sift import indexing
from python_sift.registry import registry
from python_sift.schema.index import Index
from python_sift.schema.popularity import fields_of

logger = logging.getLogger(__name__)

CONVERSION = 10.0
"""How many clicks a conversion is worth, for kinds without a weight."""
FROM_BROWSER = 0.2
"""The share a conversion counts for when a browser reported it: anyone can
send one."""
DEEPEST = 9
"""The position from which clicks no longer count for more: a made-up click
can claim any."""
CLICKS = ""
"""The kind clicks are counted under."""
DAMPING = 20.0
"""Points below this say little: about as many recent clicks."""
TOP_AT_LEAST = 200.0
LEADERS = 10
ABOVE_LEADERS = 5
MIN_CHANGE = 0.02
"""The smallest change of a score that's written to the index. It moves a
search's score by 1% at most, at a boost of 0.5."""
MAX_ID = 200
STEPS = 100
"""The most different ages a query tells apart."""


def _stored(index: type[Index]) -> type[Index]:
    """The index documents are counted for: a partition's is the whole
    index, as each partition holds the same documents."""
    return index._partition_of or index


def record_click(
    request: HttpRequest, index: type[Index], document_id: str, position: int
) -> bool:
    return _record(
        request, index, document_id, CLICKS, math.sqrt(min(position, DEEPEST))
    )


def record_conversion(
    request: HttpRequest,
    index: type[Index],
    document_id: str,
    kind: str,
    *,
    reported: bool,
) -> bool:
    """``reported``: by the project's own code, rather than a browser."""
    return _record(request, index, document_id, kind, 1.0 if reported else FROM_BROWSER)


def _record(
    request: HttpRequest, index: type[Index], document_id: str, kind: str, weight: float
) -> bool:
    """Count ``kind`` for the document, once a day per visitor. Only for
    documents that exist, so made-up requests add no rows."""
    if not document_id or len(document_id) > MAX_ID or is_bot(request):
        return False
    index = _stored(index)
    name = index._meta.name
    key = {
        "index_name": name,
        "document_id": document_id,
        "day": clock.today(),
        "kind": kind,
    }
    try:
        # Without the cache a visitor can't be told from a script clicking on.
        if not first_today(request, "result", name, document_id, kind):
            return False
        if not _exists(index, document_id):
            return False
        increment(SearchResultDay, key, {"count": 1, "weight": weight})
    except Exception as error:  # noqa: BLE001 - analytics must never break a page
        log_failure("Couldn't count a clicked result.", error)
        return False
    return True


def _exists(index: type[Index], document_id: str) -> bool:
    if SearchResultDay.objects.filter(
        index_name=index._meta.name, document_id=document_id
    ).exists():
        return True
    try:
        if not issubclass(index, ModelIndex):
            return bool(index.load_objects([document_id]))
        # An id the database refuses mustn't break the request's transaction.
        with transaction.atomic(using=index.get_queryset().db):
            return bool(index.load_objects([document_id]))
    except (
        ValueError,
        TypeError,
        OverflowError,
        ValidationError,
        DataError,
        NotImplementedError,
    ):
        return False  # not an id of this index


def _with_points(name: str) -> QuerySet[Any, Any]:
    """Each document of index ``name`` that visitors clicked in the
    retention period, with its ``points``."""
    today, halving = clock.today(), half_life()
    days = retention_days()
    step = -(-days // STEPS)
    ages = [
        When(
            day__gt=today - dt.timedelta(days=age + step),
            then=Value(0.5 ** (age / halving)),
        )
        for age in range(0, days, step)
    ]
    worth = [
        When(kind=kind, then=Value(float(weight)))
        for kind, weight in {CLICKS: 1.0, **weights()}.items()
    ]
    return (
        SearchResultDay.objects.filter(index_name=name, day__gte=window_start())
        .order_by()
        .values("document_id")
        .annotate(
            points=Sum(
                F("weight")
                * Case(*ages, default=Value(0.0), output_field=FloatField())
                * Case(*worth, default=Value(CONVERSION), output_field=FloatField()),
                output_field=FloatField(),
            )
        )
        .filter(points__gt=0)
    )


@dataclass(frozen=True)
class Scale:
    """What an index's points are measured against; see the module docs."""

    top: float

    @classmethod
    def of(cls, points: Iterable[float]) -> "Scale":
        leaders = nlargest(LEADERS, points)
        if not leaders:
            return cls(TOP_AT_LEAST)
        return cls(max(TOP_AT_LEAST, min(leaders[0], ABOVE_LEADERS * median(leaders))))

    def score(self, points: float) -> float:
        score = math.log1p(points / DAMPING) / math.log1p(self.top / DAMPING)
        return round(min(score, 1.0), 4)


def scores(index: type[Index], ids: Sequence[str]) -> Mapping[str, float]:
    """The scores the index holds of the documents ``ids``, for
    ``PopularityField``."""
    return dict(
        DocumentPopularity.objects.filter(
            index_name=_stored(index)._meta.name, document_id__in=ids
        ).values_list("document_id", "score")
    )


@dataclass(frozen=True)
class PopularDocument:
    document_id: str
    clicks: int
    conversions: dict[str, int]
    """How often it led to each kind."""
    score: float
    """Its popularity now, which the index gets at the next refresh."""


def top_documents(index: type[Index], limit: int = 20) -> list[PopularDocument]:
    """The most popular documents of ``index`` over the retention period,
    whether or not it has a ``PopularityField``."""
    name = _stored(index)._meta.name
    ranked = list(
        _with_points(name)
        .order_by("-points", "document_id")
        .values_list("document_id", "points")[: max(limit, LEADERS)]
    )
    scale = Scale.of(points for _, points in ranked)
    ranked = ranked[:limit]
    counts: dict[str, dict[str, int]] = {}
    for row in (
        SearchResultDay.objects.filter(
            index_name=name,
            day__gte=window_start(),
            document_id__in=[document_id for document_id, _ in ranked],
        )
        .order_by("kind")
        .values("document_id", "kind")
        .annotate(total=Sum("count"))
    ):
        counts.setdefault(row["document_id"], {})[row["kind"]] = row["total"]
    return [
        PopularDocument(
            document_id,
            clicks=counts[document_id].pop(CLICKS, 0),
            conversions=counts[document_id],
            score=scale.score(points),
        )
        for document_id, points in ranked
    ]


def refresh(index: type[Index], *, batch_size: int = 500) -> int:
    """Work out the popularity of ``index``'s documents, and index those
    again whose score changed by ``MIN_CHANGE`` or more. Returns how many.

    Documents are written whole, as after a save, but texts that didn't
    change keep their vectors where ``indexing.refresh()`` can tell
    (``embed_from``), so nothing is embedded for a new score. What a failed run didn't write stays ``pending`` for the next.
    """
    index = _stored(index)
    name = index._meta.name
    points: dict[str, float] = dict(
        _with_points(name).values_list("document_id", "points").iterator()
    )
    scale = Scale.of(points.values())
    held = {
        row.document_id: row
        for row in DocumentPopularity.objects.filter(index_name=name).iterator()
    }
    changed: list[DocumentPopularity] = []
    for document_id in dict.fromkeys([*points, *held]):
        score = scale.score(points.get(document_id, 0.0))
        row = held.get(document_id)
        before = row.score if row is not None else 0.0
        if (
            abs(score - before) >= MIN_CHANGE
            or (row is not None and row.pending)
            or (not score and before)
        ):
            changed.append(
                DocumentPopularity(
                    index_name=name, document_id=document_id, score=score
                )
            )
    for rows in batched(changed, batch_size):
        _hold(rows)
        ids = [row.document_id for row in rows]
        for write in indexing.refresh(
            index, ids, batch_size=batch_size, unchanged=True
        ):
            # Some engines only say afterwards whether a write worked.
            write.wait()
        written = DocumentPopularity.objects.filter(
            index_name=name, document_id__in=ids
        )
        written.filter(score=0).delete()
        written.update(pending=False)
    return len(changed)


def _hold(rows: Iterable[DocumentPopularity]) -> None:
    using = router.db_for_write(DocumentPopularity)
    targeted = connections[using].features.supports_update_conflicts_with_target
    DocumentPopularity.objects.using(using).bulk_create(
        rows,
        update_conflicts=True,
        # MySQL finds the conflicting key itself and refuses to be told.
        unique_fields=["index_name", "document_id"] if targeted else None,
        update_fields=["score", "pending"],
    )


def indexes() -> list[type[Index]]:
    """The registered indexes with a ``PopularityField``."""
    return sorted(
        (index for index in registry if fields_of(index)),
        key=lambda index: index._meta.name,
    )


@dataclass
class RefreshReport:
    written: dict[str, int] = field(default_factory=dict)
    """Documents written, per index."""
    errors: dict[str, str] = field(default_factory=dict)


def refresh_all(chosen: Iterable[type[Index]] | None = None) -> RefreshReport:
    """``refresh()`` for the ``chosen`` indexes, or every one with a
    ``PopularityField``. One that fails doesn't keep the others waiting."""
    report = RefreshReport()
    for index in indexes() if chosen is None else chosen:
        name = index._meta.name
        try:
            report.written[name] = refresh(index)
        except Exception as exc:
            logger.exception("Couldn't refresh the popularity in %s", name)
            report.errors[name] = f"{type(exc).__name__}: {exc}"
    return report
