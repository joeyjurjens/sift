from typing import Any

from django.core.management.base import BaseCommand

from django_sift.contrib.analytics.recording import prune


class Command(BaseCommand):
    help = (
        "Remove recorded searches, clicks, conversions and reformulations older "
        "than SEARCH_ANALYTICS['retention_days'] (90 by default). Run it daily."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"Removed {prune()} rows of recorded searches.")
