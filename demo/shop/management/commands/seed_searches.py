"""Two months of made-up searches, so the console's Insights have something
to show: popular searches, rising ones, some that find nothing, and what
visitors clicked and bought after them."""

import datetime as dt
import random
from typing import Any

from django.core.management.base import BaseCommand
from django.utils import timezone

from django_sift.contrib.analytics.models import SearchConversion, SearchQueryDay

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
        for model in (SearchQueryDay, SearchConversion):
            model.objects.filter(index_name=INDEX).delete()
        today = timezone.localdate()
        days, bought, queries = [], [], set()
        for back in range(60):
            day = today - dt.timedelta(days=back)
            for query, per_day, empty_share, rising in QUERIES:
                scale = (1.6 if back < 30 else 0.6) if rising else 1.0
                searches = max(0, round(rng.gauss(per_day * scale, per_day / 3)))
                if not searches:
                    continue
                zero = round(searches * empty_share)
                clicks = (searches - zero) // 2
                days.append(
                    SearchQueryDay(
                        index_name=INDEX,
                        query=query,
                        day=day,
                        searches=searches,
                        zero_results=zero,
                        visitors=max(1, searches * 3 // 4),
                        clicks=clicks,
                        click_positions=clicks * 2,
                    )
                )
                if clicks >= 3:
                    bought.append(
                        SearchConversion(
                            index_name=INDEX,
                            query=query,
                            day=day,
                            kind="purchase",
                            count=clicks // 3,
                            value=clicks // 3 * 45,
                        )
                    )
                queries.add(query)
        SearchQueryDay.objects.bulk_create(days)
        SearchConversion.objects.bulk_create(bought)
        self.stdout.write(
            f"Seeded {len(days)} days of searches for {len(queries)} queries."
        )
