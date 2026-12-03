"""Small charts for the console, drawn on the server as inline SVG: no
chart library, and they follow the admin's light and dark mode through
the console's colour tokens (``--sift-series-1``, ``--sift-series-2``).

Columns are thin and grow from one baseline, segments of a stack are
separated by a 2px gap in the surface colour, and only the top of a
column is rounded. Every column has a hover title, and pages pair a
chart with a table of the same numbers.
"""

import datetime as dt
import math
from dataclasses import dataclass

WIDTH = 720
HEIGHT = 180
LEFT = 44
"""Room for the y-axis labels."""
BOTTOM = 22
"""Room for the date labels."""
TOP = 8
MAX_BAR = 24
GAP = 2
RADIUS = 4


@dataclass(frozen=True)
class Day:
    day: dt.date
    searches: int
    zero_results: int
    clicks: int = 0

    @property
    def found(self) -> int:
        return self.searches - self.zero_results


@dataclass(frozen=True)
class Segment:
    path: str
    series: int
    """1: found something, 2: found nothing."""


@dataclass(frozen=True)
class Column:
    day: Day
    x: float
    width: float
    segments: tuple[Segment, ...]
    title: str


@dataclass(frozen=True)
class Tick:
    value: int
    y: float
    label: str


@dataclass(frozen=True)
class DateLabel:
    x: float
    label: str
    anchor: str


@dataclass(frozen=True)
class Chart:
    width: int
    height: int
    columns: tuple[Column, ...]
    ticks: tuple[Tick, ...]
    dates: tuple[DateLabel, ...]
    baseline: float
    left: int

    @property
    def empty(self) -> bool:
        return not any(column.day.searches for column in self.columns)


def _date(day: dt.date) -> str:
    return f"{day.day} {day:%b}"


def nice_max(value: int) -> int:
    """A round axis top at or above ``value``: 1, 2 or 5 times a power of ten."""
    if value <= 0:
        return 1
    power = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 5, 10):
        if value <= step * power:
            return step * power
    return 10 * power


def _column(x: float, width: float, top: float, bottom: float, rounded: bool) -> str:
    """A column from ``bottom`` up to ``top``; its top corners rounded when
    it's the end of the stack, square at the baseline."""
    height = bottom - top
    radius = min(RADIUS, width / 2, height) if rounded else 0
    right = x + width
    if radius <= 0:
        return f"M{x:.1f},{bottom:.1f}V{top:.1f}H{right:.1f}V{bottom:.1f}Z"
    return (
        f"M{x:.1f},{bottom:.1f}V{top + radius:.1f}"
        f"Q{x:.1f},{top:.1f} {x + radius:.1f},{top:.1f}"
        f"H{right - radius:.1f}"
        f"Q{right:.1f},{top:.1f} {right:.1f},{top + radius:.1f}"
        f"V{bottom:.1f}Z"
    )


def searches_per_day(days: list[Day], titles: dict[str, str]) -> Chart:
    """Searches per day as stacked columns: found something below, found
    nothing on top, so a column's height is the day's searches.
    ``titles`` holds the translated words for the hover titles: ``searches``
    and ``nothing``."""
    plot_width = WIDTH - LEFT
    baseline = HEIGHT - BOTTOM
    plot_height = baseline - TOP
    top_value = nice_max(max((day.searches for day in days), default=0))
    band = plot_width / max(len(days), 1)
    width = max(min(MAX_BAR, band - GAP), 1.0)
    scale = plot_height / top_value
    columns = []
    for number, day in enumerate(days):
        x = LEFT + number * band + (band - width) / 2
        segments = []
        found_top = baseline - day.found * scale
        if day.found:
            segments.append(
                Segment(
                    _column(x, width, found_top, baseline, not day.zero_results),
                    1,
                )
            )
        if day.zero_results:
            # The gap comes out of the upper segment, so totals stay true.
            bottom = found_top - GAP if day.found else baseline
            top = baseline - day.searches * scale
            if bottom - top > 0.5:
                segments.append(Segment(_column(x, width, top, bottom, True), 2))
        title = (
            f"{_date(day.day)}: {day.searches} {titles['searches']}, "
            f"{day.zero_results} {titles['nothing']}"
        )
        columns.append(Column(day, x, width, tuple(segments), title))
    ticks = tuple(
        Tick(value, baseline - value * scale, f"{value:,}")
        for value in dict.fromkeys((0, top_value // 2, top_value))
    )
    dates: list[DateLabel] = []
    if days:
        picks = {0: "start", len(days) - 1: "end"}
        if len(days) > 2:
            picks[len(days) // 2] = "middle"
        for number, anchor in sorted(picks.items()):
            center = LEFT + number * band + band / 2
            x = {"start": LEFT, "end": WIDTH, "middle": center}[anchor]
            dates.append(DateLabel(x, _date(days[number].day), anchor))
    return Chart(
        WIDTH,
        HEIGHT,
        tuple(columns),
        ticks,
        tuple(dates),
        baseline,
        LEFT,
    )
