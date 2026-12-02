"""Who is calling: the user (and HTTP request) a tool runs for.

Set once per call, by the endpoint after OAuth or by ``mcp_stdio --user``,
and read by tools through ``current_user()`` and ``current_request()``.
Context variables follow the call through ``sync_to_async`` and the SDK's
tasks, so sync and async tools see the same values.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from django.http import HttpRequest


@dataclass(frozen=True)
class Caller:
    user: Any
    request: HttpRequest | None = None
    scopes: tuple[str, ...] = ()
    """The OAuth token's scopes, empty for stdio."""


_caller: ContextVar[Caller | None] = ContextVar("django_mcp_tools_caller", default=None)


@contextmanager
def calling_as(caller: Caller) -> Any:
    token = _caller.set(caller)
    try:
        yield caller
    finally:
        _caller.reset(token)


def current_caller() -> Caller | None:
    return _caller.get()


def current_user() -> Any:
    """The user the tool runs for; anonymous outside a call."""
    from django.contrib.auth.models import AnonymousUser

    caller = _caller.get()
    return caller.user if caller is not None else AnonymousUser()


def current_request() -> HttpRequest | None:
    """The HTTP request carrying the call, e.g. for absolute URLs; ``None``
    over stdio."""
    caller = _caller.get()
    return caller.request if caller is not None else None
