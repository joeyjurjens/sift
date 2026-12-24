"""Days as the site counts them, with ``USE_TZ`` on or off."""

import datetime as dt

from django.conf import settings
from django.utils import timezone


def today() -> dt.date:
    # localdate() refuses the naive times a site without time zones has.
    return timezone.localdate() if settings.USE_TZ else timezone.now().date()


def start_of(day: dt.date) -> dt.datetime:
    """Midnight, as the site's own moments are: aware, or naive without
    ``USE_TZ``."""
    start = dt.datetime.combine(day, dt.time.min)
    return timezone.make_aware(start) if settings.USE_TZ else start
