"""``SEARCH_ANALYTICS``, read in one place. A value that makes no sense
counts as its default, so a typo never breaks a page; ``manage.py check``
says which (``check_settings``)."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core import checks

KIND = re.compile(r"^[a-z0-9_-]{1,40}$")
"""What a kind of conversion can be called."""
LONGEST = 36500


@dataclass(frozen=True)
class Number:
    default: float
    says: str
    """What it has to be, for the check."""
    least: float = 0
    most: float = LONGEST
    zero: bool = False
    whole: bool = False


NUMBERS = {
    "retention_days": Number(90, "a whole number of days, 1 or more", 1, whole=True),
    "suggest_min_visitors": Number(
        10, "a whole number, 0 or more", most=10**9, zero=True, whole=True
    ),
    "attribution_hours": Number(24, "a number of hours above 0", most=LONGEST * 24),
    "popularity_half_life": Number(30, "a number of days above 0"),
}


def config() -> dict[str, Any]:
    found = getattr(settings, "SEARCH_ANALYTICS", None)
    return dict(found) if isinstance(found, Mapping) else {}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _read(name: str) -> tuple[float, bool]:
    """The setting's value, or its default, and whether what's set is right."""
    rule, found = NUMBERS[name], config()
    if name not in found:
        return rule.default, True
    number = _number(found[name])
    if (
        number is None
        or not rule.least <= number <= rule.most
        or (not number and not rule.zero)
        or (rule.whole and number != int(number))
    ):
        return rule.default, False
    return number, True


def retention_days() -> int:
    return int(_read("retention_days")[0])


def suggest_min_visitors() -> int:
    return int(_read("suggest_min_visitors")[0])


def attribution_hours() -> float:
    return _read("attribution_hours")[0]


def half_life() -> float:
    """Days until a click or conversion counts for half."""
    return _read("popularity_half_life")[0]


def _weighs(kind: Any, weight: Any) -> bool:
    number = _number(weight)
    return (
        isinstance(kind, str)
        and KIND.match(kind) is not None
        and number is not None
        and 0 <= number <= 10**6
    )


def weights() -> dict[str, float]:
    """How many clicks each kind of conversion is worth, where it's set."""
    found = config().get("popularity_weights")
    if not isinstance(found, Mapping):
        return {}
    return {kind: float(w) for kind, w in found.items() if _weighs(kind, w)}


def check_settings(app_configs: Any = None, **kwargs: Any) -> list[checks.CheckMessage]:
    given = getattr(settings, "SEARCH_ANALYTICS", None)
    if given is not None and not isinstance(given, Mapping):
        return [_error("SEARCH_ANALYTICS", given, "a dictionary")]
    found = [
        _error(f"SEARCH_ANALYTICS['{name}']", config()[name], rule.says, rule.default)
        for name, rule in NUMBERS.items()
        if not _read(name)[1]
    ]
    weighed = config().get("popularity_weights")
    if weighed is not None and (
        not isinstance(weighed, Mapping)
        or not all(_weighs(kind, weight) for kind, weight in weighed.items())
    ):
        found.append(
            _error(
                "SEARCH_ANALYTICS['popularity_weights']",
                weighed,
                "a dictionary of conversion kinds and how many clicks each is "
                'worth, 0 or more: {"purchase": 10}',
            )
        )
    return found


def _error(
    name: str, value: Any, says: str, default: float | None = None
) -> checks.CheckMessage:
    instead = (
        f"Until then, {default:g} is used."
        if default is not None
        else "Until then, what's wrong with it is ignored."
    )
    return checks.Error(
        f"{name} is {value!r}; it has to be {says}.",
        hint=instead,
        id="django_sift.E040",
    )
