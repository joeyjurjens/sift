"""Rules that apply for a while: a campaign's pins, a sale's ranking."""

import datetime as dt
from dataclasses import dataclass


@dataclass(kw_only=True)
class Scheduled:
    active_from: dt.datetime | None = None
    active_until: dt.datetime | None = None

    def active(self, now: dt.datetime) -> bool:
        return (self.active_from is None or self.active_from <= now) and (
            self.active_until is None or now < self.active_until
        )
