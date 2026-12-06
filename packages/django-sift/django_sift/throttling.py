"""Rate limits for search endpoints, on Django's cache.

Search requests cost more than most pages, and autocomplete fires on every
keystroke, so limit them per client::

    SEARCH_THROTTLE = {
        "search": "120/min",        # SearchView, SearchJsonView, SearchAPIView
        "autocomplete": "600/min",  # AutocompleteView
        "cache": "default",         # an entry in CACHES shared by all processes
        "client": None,             # dotted path to a function(request) -> str
    }

Clients are told apart by user id when logged in, else by ``REMOTE_ADDR``.
Behind a proxy or load balancer, ``REMOTE_ADDR`` is the proxy's address for
every visitor; set ``client`` to a function reading the address your proxy
sets (and only trust headers your proxy controls). That is why throttling is
off until configured: on by default, it would throttle whole sites behind a
proxy as a single client.

Over the limit, views answer 429 with ``Retry-After``. Set
``search_throttle_scope`` on a view to use another rate key, or to ``None``
to exempt it. DRF views use ``SearchRateThrottle``, which ``SearchAPIView``
includes.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.cache import caches
from django.core.cache.backends.base import BaseCache
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils.module_loading import import_string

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


def client_key(request: Any) -> str:
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return f"user:{user.pk}"
    meta = getattr(request, "META", None) or getattr(
        getattr(request, "_request", None), "META", {}
    )
    return f"ip:{meta.get('REMOTE_ADDR', '')}"


def _config() -> dict[str, Any]:
    return dict(getattr(settings, "SEARCH_THROTTLE", None) or {})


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
    config = _config()
    rate = config.get(scope) if scope else None
    if not rate:
        return None
    limit, period = parse_rate(rate)
    client: Callable[[Any], str] = client_key
    if config.get("client"):
        client = (
            import_string(config["client"])
            if isinstance(config["client"], str)
            else config["client"]
        )
    window = int(time.time() // period)
    return _Counter(
        cache=caches[config.get("cache", "default")],
        key=f"sift:throttle:{scope}:{client(request)}:{window}",
        limit=limit,
        period=period,
        window=window,
    )


def check(scope: str | None, request: Any) -> int | None:
    """Count this request; seconds to wait if it's over ``scope``'s rate, else None."""
    counter = _counter(scope, request)
    if counter is None:
        return None
    cache, key, timeout = counter.cache, counter.key, counter.period + 1
    cache.add(key, 0, timeout)
    try:
        count = cache.incr(key)
    except ValueError:  # evicted between add and incr
        cache.set(key, 1, timeout)
        count = 1
    return counter.wait(count)


async def acheck(scope: str | None, request: Any) -> int | None:
    """``check()`` for async views, without blocking the event loop."""
    counter = _counter(scope, request)
    if counter is None:
        return None
    cache, key, timeout = counter.cache, counter.key, counter.period + 1
    await cache.aadd(key, 0, timeout)
    try:
        count = await cache.aincr(key)
    except ValueError:  # evicted between add and incr
        await cache.aset(key, 1, timeout)
        count = 1
    return counter.wait(count)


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


try:
    from rest_framework.throttling import BaseThrottle
except ImportError:  # DRF is optional
    pass
else:

    class SearchRateThrottle(BaseThrottle):
        """DRF throttle for ``SEARCH_THROTTLE[view.search_throttle_scope]``."""

        def __init__(self) -> None:
            self.wait_seconds: int | None = None

        def allow_request(self, request: Any, view: Any) -> bool:
            scope = getattr(view, "search_throttle_scope", "search")
            self.wait_seconds = check(scope, request)
            return self.wait_seconds is None

        def wait(self) -> float | None:
            return self.wait_seconds
