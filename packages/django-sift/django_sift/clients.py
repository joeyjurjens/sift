"""Telling the clients of search endpoints apart, for rate limits
(``django_sift.throttling``) and for counting distinct visitors per search
(``django_sift.contrib.analytics``).

A logged-in user is their user id. Anyone else is their IP address, read
from ``REMOTE_ADDR``; IPv6 addresses are cut to their /64 network, since
one machine can easily use many addresses within it. Behind a proxy or a
load balancer, ``REMOTE_ADDR`` is the proxy's address for every visitor, so
point ``SEARCH_CLIENT`` at a function that reads the address your proxy
sets::

    SEARCH_CLIENT = "myproject.search.client"

    from django_sift.clients import masked_ip

    def client(request):
        return masked_ip(request.headers.get("X-Real-IP", ""))

Only trust a header that your own proxy sets.
"""

import hashlib
import ipaddress
from collections.abc import Callable
from typing import Any

from django.conf import settings
from django.utils.module_loading import import_string


def masked_ip(address: str) -> str:
    """``address`` as a client: IPv4 as it is, IPv6 as its /64 network."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.IPv6Network(f"{parsed}/64", strict=False))
    return str(parsed)


def default_client(request: Any) -> str:
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return f"user:{user.pk}"
    meta = getattr(request, "META", None) or getattr(
        getattr(request, "_request", None), "META", {}
    )
    return f"ip:{masked_ip(meta.get('REMOTE_ADDR', ''))}"


def client_key(request: Any) -> str:
    """Who ``request`` comes from: ``SEARCH_CLIENT``'s answer, else the
    user id or masked IP address (``default_client``)."""
    configured = getattr(settings, "SEARCH_CLIENT", None)
    if not configured:
        return default_client(request)
    client: Callable[[Any], str] = (
        import_string(configured) if isinstance(configured, str) else configured
    )
    return str(client(request))


def client_digest(request: Any, *parts: str) -> str:
    """A key for ``request``'s client and ``parts`` that doesn't reveal
    either: a keyed hash, so cache keys hold no addresses or search text."""
    digest = hashlib.blake2b(key=settings.SECRET_KEY.encode()[:64], digest_size=16)
    for part in (client_key(request), *parts):
        digest.update(part.encode())
        digest.update(b"\0")
    return digest.hexdigest()
