from typing import Any

from django.core.management.base import BaseCommand, CommandError

from django_sift.contrib.analytics.popularity import refresh_all
from django_sift.contrib.analytics.recording import prune


class Command(BaseCommand):
    help = (
        "Remove recorded searches, clicks, conversions and reformulations older "
        "than SEARCH_ANALYTICS['retention_days'] (90 by default), and refresh the "
        "popularity of documents in indexes with a PopularityField. Run it daily."
    )

    def handle(self, *args: Any, **options: Any) -> None:
        self.stdout.write(f"Removed {prune()} rows of recorded searches.")
        report = refresh_all()
        for name, count in report.written.items():
            self.stdout.write(f"Updated the popularity of {count} {name} documents.")
        for name, error in report.errors.items():
            self.stdout.write(self.style.ERROR(f"{name}: {error}"))
        if report.errors:
            raise CommandError("Couldn't refresh the popularity in every index.")
