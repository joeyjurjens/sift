"""Tools that apps register, and the MCP server each caller gets.

Apps register tools in an ``mcp_tools`` module (found at startup, like
``admin``) with ``@tool``. Each tool can name the Django permissions it
needs; a caller's server lists only the tools their user may use, so an
assistant never sees what it can't call. Sync tools run through
``sync_to_async``, so they can use the ORM as in any view; async tools run
as they are.
"""

import functools
import inspect
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, overload

from django.core.exceptions import (
    ImproperlyConfigured,
    ObjectDoesNotExist,
    PermissionDenied,
    ValidationError,
)

from asgiref.sync import sync_to_async
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.types import ToolAnnotations

from django_mcp_tools.context import current_user


@dataclass
class Registration:
    fn: Callable[..., Any]
    name: str
    permissions: tuple[str, ...]
    title: str | None = None
    description: str | None = None
    annotations: ToolAnnotations | None = None
    structured_output: bool | None = None
    _tool: Tool | None = field(default=None, repr=False)

    def allowed(self, user: Any) -> bool:
        return all(user.has_perm(permission) for permission in self.permissions)

    @property
    def tool(self) -> Tool:
        """The SDK's tool, built once: its schema comes from the signature."""
        if self._tool is None:
            self._tool = Tool.from_function(
                _guarded(self),
                name=self.name,
                title=self.title,
                description=self.description,
                annotations=self.annotations,
                structured_output=self.structured_output,
            )
        return self._tool


def _guarded(registration: Registration) -> Callable[..., Any]:
    """The tool as the server calls it: permission-checked again (the
    listing is a convenience, not the gate), sync code moved off the event
    loop, and Django's expected failures turned into messages the assistant
    can act on."""
    fn = registration.fn
    call = fn if inspect.iscoroutinefunction(fn) else sync_to_async(fn)

    @functools.wraps(fn)
    async def run(*args: Any, **kwargs: Any) -> Any:
        user = current_user()
        if not await sync_to_async(registration.allowed)(user):
            raise ToolError(
                f"Permission denied: {registration.name} needs "
                f"{', '.join(registration.permissions)}."
            )
        try:
            return await call(*args, **kwargs)
        except PermissionDenied as exc:
            raise ToolError(f"Permission denied: {exc}") from exc
        except ValidationError as exc:
            raise ToolError("; ".join(exc.messages)) from exc
        except ObjectDoesNotExist as exc:
            raise ToolError(f"Not found: {exc}") from exc

    return run


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Registration] = {}
        self._instructions: list[str] = []

    def add(self, registration: Registration) -> None:
        existing = self._tools.get(registration.name)
        if existing is not None and existing.fn is not registration.fn:
            raise ImproperlyConfigured(
                f"Two MCP tools are named {registration.name!r}: "
                f"{_where(existing.fn)} and {_where(registration.fn)}."
            )
        self._tools[registration.name] = registration

    def remove(self, name: str) -> None:
        self._tools.pop(name, None)

    def add_instructions(self, text: str) -> None:
        if text not in self._instructions:
            self._instructions.append(text)

    @property
    def instructions(self) -> list[str]:
        return list(self._instructions)

    def __iter__(self) -> Any:
        return iter(self._tools.values())

    def for_user(self, user: Any) -> list[Registration]:
        return [registration for registration in self if registration.allowed(user)]

    def server(self, user: Any | None = None) -> MCPServer:
        """An MCP server with the tools ``user`` may use. Cheap to build: the
        tools themselves are built once and shared."""
        from django.contrib.auth.models import AnonymousUser

        from django_mcp_tools.conf import settings

        user = user if user is not None else AnonymousUser()
        instructions = "\n\n".join(
            text for text in (settings.INSTRUCTIONS, *self._instructions) if text
        )
        return MCPServer(
            settings.NAME,
            instructions=instructions or None,
            version=settings.VERSION,
            tools=[registration.tool for registration in self.for_user(user)],
        )


def _where(fn: Callable[..., Any]) -> str:
    return f"{fn.__module__}.{getattr(fn, '__qualname__', repr(fn))}"


registry = Registry()


@overload
def tool[F: Callable[..., Any]](fn: F, /) -> F: ...


@overload
def tool[F: Callable[..., Any]](
    *,
    name: str | None = None,
    permissions: Sequence[str] = (),
    title: str | None = None,
    description: str | None = None,
    read_only: bool = False,
    destructive: bool | None = None,
    idempotent: bool | None = None,
    structured_output: bool | None = None,
) -> Callable[[F], F]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    permissions: Sequence[str] = (),
    title: str | None = None,
    description: str | None = None,
    read_only: bool = False,
    destructive: bool | None = None,
    idempotent: bool | None = None,
    structured_output: bool | None = None,
) -> Any:
    """Register a function as an MCP tool.

    Its name, docstring and type hints become the tool's name, description
    and argument schema. ``permissions`` are Django permissions the caller
    needs (all of them); without them the tool isn't listed or callable.
    ``read_only``, ``destructive`` and ``idempotent`` are hints for clients,
    e.g. to ask the user before a destructive call. The function is
    returned unchanged, so it can still be called directly.
    """

    def register(function: Callable[..., Any]) -> Callable[..., Any]:
        hints = (
            ToolAnnotations(read_only_hint=True)
            if read_only
            else ToolAnnotations(
                read_only_hint=False,
                destructive_hint=destructive,
                idempotent_hint=idempotent,
            )
        )
        registry.add(
            Registration(
                function,
                name or getattr(function, "__name__", "") or repr(function),
                tuple(permissions),
                title=title,
                description=description,
                annotations=hints,
                structured_output=structured_output,
            )
        )
        return function

    return register(fn) if fn is not None else register


def add_instructions(text: str) -> None:
    """Add to what the server tells assistants about itself, e.g. how an
    app's tools fit together. Each app's text is kept once, in load order."""
    registry.add_instructions(text.strip())
