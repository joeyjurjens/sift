"""Spans of dates: when a cottage is free, an event runs, an offer holds.

    class ListingIndex(sift.Index):
        title = sift.TextField()
        available = sift.NestedField(sift.Period)

    stay = ListingIndex.available.covers(dt.date(2027, 7, 1), dt.date(2027, 7, 14))
    ListingIndex.search("sea view").filter(stay)

A ``Period`` is a ``sift.Object`` with a ``start`` and an ``end`` date, both
inclusive. As a ``NestedField`` a document has any number of them, and each
question is asked of one period (a stay needs one free span, not the end of
one and the start of the next); ``hit.matched["available"]`` names it. As an
``ObjectField`` it is one span, an event's run.

Subclass it for more per period, a price per night or a minimum stay, or
for times (``start = sift.DateTimeField(filterable=True, sortable=True)``):
the questions read ``start`` and ``end`` as declared. Being sortable, a
nested period's ``start.min()`` sorts by the earliest one.
"""

import datetime as dt

from python_sift.query.nodes import Node
from python_sift.schema.fields import DateField
from python_sift.schema.objects import Object


class Period(Object):
    """From ``start`` through ``end``, both days included."""

    start = DateField(filterable=True, sortable=True)
    end = DateField(filterable=True, sortable=True)

    @classmethod
    def covers(cls, start: dt.date, end: dt.date | None = None) -> Node:
        """A period holding every day from ``start`` through ``end`` (or the
        one day ``start``): a cottage free for the whole stay. For nights,
        pass the last night, the day before departure."""
        return cls._one((cls.start <= start) & (cls.end >= (end or start)))

    @classmethod
    def overlaps(cls, start: dt.date, end: dt.date | None = None) -> Node:
        """A period with a day from ``start`` through ``end``: an exhibition
        open some day of a visit."""
        return cls._one((cls.start <= (end or start)) & (cls.end >= start))

    @classmethod
    def within(cls, start: dt.date, end: dt.date) -> Node:
        """A period inside ``start`` through ``end``: a course that begins
        and ends this summer."""
        return cls._one((cls.start >= start) & (cls.end <= end))

    @classmethod
    def _one(cls, condition: Node) -> Node:
        return cls.match(condition) if cls._nested else condition
