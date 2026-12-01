"""Compilers turn query nodes into a backend's native form."""

from collections.abc import Callable
from typing import Any, ClassVar, cast

from django_sift.core.query.nodes import Node

_HANDLES = "_sift_handles"


def handles[F: Callable[..., Any]](*node_types: type[Node]) -> Callable[[F], F]:
    """Mark a compiler method as the handler for ``node_types``.

    Dispatch goes by node class rather than method name, so renaming a node
    can't silently orphan its handler, and the handler's ``node`` parameter
    stays precisely typed.
    """

    def decorator(method: F) -> F:
        setattr(method, _HANDLES, node_types)
        return method

    return decorator


class Compiler[R]:
    """Turns query nodes into a backend's native form ``R``.

    Handlers are methods marked with ``@handles(NodeType)``. Third parties
    can add support for their own nodes with ``SomeCompiler.register()``
    without subclassing. Lookup walks the node's MRO first (most specific
    node wins), then the compiler's MRO (most derived compiler wins).
    """

    _handlers: ClassVar[dict[type[Node], Callable[..., Any]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._handlers = {
            node_type: value
            for value in vars(cls).values()
            for node_type in getattr(value, _HANDLES, ())
        }

    @classmethod
    def register[N: Node](
        cls, node_type: type[N]
    ) -> Callable[[Callable[[Any, N], R]], Callable[[Any, N], R]]:
        def decorator(handler: Callable[[Any, N], R]) -> Callable[[Any, N], R]:
            cls._handlers[node_type] = handler
            return handler

        return decorator

    def compile(self, node: Node) -> R:
        for node_type in type(node).__mro__:
            for compiler in type(self).__mro__:
                handler = compiler.__dict__.get("_handlers", {}).get(node_type)
                if handler is not None:
                    return cast(R, handler(self, node))
        raise TypeError(
            f"{type(self).__qualname__} can't compile {type(node).__qualname__}."
        )
