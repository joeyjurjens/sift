"""Two months of made-up searches, so the console's Insights have something
to show: popular searches, rising ones, and some that find nothing."""

import datetime as dt
import random
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from django_sift.models import SearchQuery, SearchQueryDay

INDEX = "shop.product"
# (query, searches per day, share that found nothing, rising)
QUERIES = [
    ("lamp", 14, 0.0, False),
    ("kettle", 9, 0.0, False),
    ("garden chair", 6, 0.0, True),
    ("speaker", 8, 0.0, False),
    ("headphones", 5, 1.0, True),
    ("couch", 4, 1.0, False),
    ("bbq", 3, 1.0, True),
    ("vintage lamp", 3, 0.0, False),
    ("linen", 2, 0.0, False),
    ("wireless", 3, 0.6, False),
    ("tent", 2, 1.0, False),
    ("candle", 2, 0.0, True),
]


class Command(BaseCommand):
    help = "Seed made-up searches for the last 60 days (replaces the shop's recorded ones)."

    def handle(self, *args: Any, **options: Any) -> None:
        rng = random.Random(7)
        SearchQueryDay.objects.filter(index_name=INDEX).delete()
        SearchQuery.objects.filter(index_name=INDEX).delete()
        today = timezone.localdate()
        days, totals = [], {}
        for back in range(60):
            day = today - dt.timedelta(days=back)
            for query, per_day, empty_share, rising in QUERIES:
                scale = (1.6 if back < 30 else 0.6) if rising else 1.0
                searches = max(0, round(rng.gauss(per_day * scale, per_day / 3)))
                if not searches:
                    continue
                zero = round(searches * empty_share)
                days.append(
                    SearchQueryDay(
                        index_name=INDEX,
                        query=query,
                        day=day,
                        searches=searches,
                        zero_results=zero,
                    )
                )
                total = totals.setdefault(query, [0, 0])
                total[0] += searches
                total[1] += zero
        SearchQueryDay.objects.bulk_create(days)
        SearchQuery.objects.bulk_create(
            SearchQuery(index_name=INDEX, query=query, searches=s, zero_results=z)
            for query, (s, z) in totals.items()
        )
        self.stdout.write(
            f"Seeded {len(days)} days of searches for {len(totals)} queries."
        )
