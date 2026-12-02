"""Ranking boosts: let a number or a date raise the relevance score.

A boost multiplies the score by ``1 + weight * f(value)``:

- numbers: ``f = ln(1 + value)`` (negative values count as 0), so
  popularity, sales or ratings lift matches with diminishing returns;
- dates: ``f = 0.5 ** (age / half_life)``, so newer documents rank higher
  and the lift halves every ``half_life``.

Documents without a value aren't lifted. Several boosts add up. Without
text, the boosts alone order the results.
"""

import datetime as dt
import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Boost:
    field: str
    weight: float = 1.0
    half_life: float | None = None
    """Seconds, for date fields."""

    def factor(self, value: Any, now: dt.datetime | None = None) -> float:
        """``weight * f(value)`` (see the module docs); 0 without a value."""
        if value is None:
            return 0.0
        if self.half_life is None:
            return self.weight * math.log1p(max(float(value), 0.0))
        moment = (
            value
            if isinstance(value, dt.datetime)
            else dt.datetime(value.year, value.month, value.day, tzinfo=dt.UTC)
        )
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)
        age = ((now or dt.datetime.now(dt.UTC)) - moment).total_seconds()
        return self.weight * 0.5 ** (max(age, 0.0) / self.half_life)


def multiplier(
    boosts: tuple[Boost, ...], data: Any, now: dt.datetime | None = None
) -> float:
    return 1.0 + sum(boost.factor(data.get(boost.field), now) for boost in boosts)
