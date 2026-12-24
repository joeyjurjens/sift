"""Rate limits for search endpoints, counted in Django's cache.

Search requests cost more than most pages, and autocomplete sends one on
every keystroke, so limit them per client::

    SEARCH_THROTTLE = {
        "search": "120/min",  # SearchView, SearchJsonView, settled beacons
        "autocomplete": "600/min",  # AutocompleteView, facet value searches
        "click": "120/min",  # click and conversion beacons
        "cache": "default",  # optional: an entry in CACHES all processes share
    }

Each rate is a number of requests per ``s``, ``min``, ``h`` or ``day``. A
scope without a rate isn't limited. Clients are told apart as
``django_sift.clients`` says: the user id when logged in, else the IP
address. Behind a proxy, set ``SEARCH_CLIENT``, or every visitor counts as
the proxy; that's why throttling is off until configured.

Over the limit, views answer 429 with ``Retry-After``. Set
``search_throttle_scope`` on a view to use another rate, or to ``None`` to
exempt it. Requests are counted in fixed windows (a minute starting on the
minute), so up to twice the rate can get through around the start of a
window. The counts are kept in ``"cache"``, by default the coordination
cache (``django_sift.coordination``). It must be shared by all processes:
a local-memory cache counts per process and a dummy cache counts nothing.
``manage.py check`` reports both.

DRF's ``SearchAPIView`` uses DRF's own throttling instead
(``throttle_scope`` and ``DEFAULT_THROTTLE_RATES``).
"""

import time
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.http import HttpRequest, HttpResponse, JsonResponse

from asgiref.sync import sync_to_async

from django_sift.clients import client_key
from django_sift.coordination import cache_alias

_UNITS = {
    "s": 1,
    "sec": 1,
    "m": 60,
    "min": 60,
    "h": 3600,
    "hour": 3600,
    "d": 86400,
    "day": 86400,
}


def parse_rate(rate: str) -> tuple[int, int]:
    """``"120/min"`` as (requests, seconds)."""
    count, _, unit = rate.partition("/")
    if not count.isdigit() or unit not in _UNITS:
        raise ValueError(f"Invalid rate {rate!r}; use e.g. '120/min'.")
    return int(count), _UNITS[unit]


def config() -> dict[str, Any]:
    return dict(getattr(settings, "SEARCH_THROTTLE", None) or {})


def throttle_cache_alias() -> str:
    return config().get("cache") or cache_alias()


@dataclass(frozen=True)
class _Counter:
    """Where one request is counted: the client's key for this window."""

    cache: BaseCache
    key: str
    limit: int
    period: int
    window: int

    def wait(self, count: int) -> int | None:
        if count <= self.limit:
            return None
        return max(1, (self.window + 1) * self.period - int(time.time()))


def _counter(scope: str | None, request: Any) -> _Counter | None:
    rate = config().get(scope) if scope else None
    if not rate:
        return None
    limit, period = parse_rate(rate)
    window = int(time.time() // period)
    return _Counter(
        cache=caches[throttle_cache_alias()],
        key=f"sift:throttle:{scope}:{client_key(request)}:{window}",
        limit=limit,
        period=period,
        window=window,
    )


def check(scope: str | None, request: Any) -> int | None:
    """Count this request; seconds to wait if it's over ``scope``'s rate, else None."""
    counter = _counter(scope, request)
    if counter is None:
        return None
    return counter.wait(_raised(counter.cache, counter.key, counter.period + 1))


def _raised(cache: BaseCache, key: str, timeout: int) -> int:
    if type(cache).incr is BaseCache.incr:
        # It would keep the raised count for the cache's default time, which
        # can be far shorter than the window (the database cache does).
        count = (cache.get(key) or 0) + 1
        cache.set(key, count, timeout)
        return count
    cache.add(key, 0, timeout)
    try:
        return cache.incr(key)
    except ValueError:  # evicted between add and incr
        cache.set(key, 1, timeout)
        return 1


async def acheck(scope: str | None, request: Any) -> int | None:
    """``check()`` for async views, off the event loop: both the cache and
    who's asking (the user, from the session) may be in the database."""
    if not (scope and config().get(scope)):
        return None
    return await sync_to_async(check)(scope, request)


def too_many(wait: int, *, json: bool) -> HttpResponse:
    if json:
        response: HttpResponse = JsonResponse(
            {"error": "Too many requests."}, status=429
        )
    else:
        response = HttpResponse(
            "Too many requests.", status=429, content_type="text/plain"
        )
    response["Retry-After"] = str(wait)
    return response


class ThrottleMixin:
    """For views: refuse requests over ``SEARCH_THROTTLE[throttle_scope]``.

    Combined with Django's ``View``, whose ``dispatch`` it calls: the
    ``ty: ignore``s below are for that, which a mixin can't declare."""

    search_throttle_scope: str | None = "search"
    throttle_json: bool = False
    view_is_async: bool

    def get_throttle_scope(self) -> str | None:
        """The rate key for this request; views asked for different things
        (a page, a facet's values) can count them apart."""
        return self.search_throttle_scope

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        if self.view_is_async:
            return self._adispatch(request, *args, **kwargs)
        wait = check(self.get_throttle_scope(), request)
        if wait is not None:
            return too_many(wait, json=self.throttle_json)
        return super().dispatch(request, *args, **kwargs)  # ty: ignore[missing-attribute]

    async def _adispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        wait = await acheck(self.get_throttle_scope(), request)
        if wait is not None:
            return too_many(wait, json=self.throttle_json)
        return await super().dispatch(request, *args, **kwargs)  # ty: ignore[missing-attribute]
