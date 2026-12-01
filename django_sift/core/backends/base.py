import asyncio
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Self, cast

from ..exceptions import UnsupportedFeature
from ..facets import TermsFacet
from ..features import Feature, Features
from ..query import Node

if TYPE_CHECKING:
    from ..index import Document, Index
    from ..results import Results
    from ..search import SearchSpec


class Level(StrEnum):
    WARNING = "warning"
    ERROR = "error"


@dataclass(frozen=True)
class Issue:
    """A framework-neutral health finding; integrations map it to their own checks."""

    level: Level
    message: str
    hint: str = ""
    id: str = ""


@dataclass(frozen=True)
class WriteResult:
    """Outcome of a write. ``wait()`` blocks until the write is searchable."""

    backend: str
    count: int
    waiter: Callable[[float | None], None] | None = None

    def wait(self, timeout: float | None = None) -> Self:
        if self.waiter is not None:
            self.waiter(timeout)
        return self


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


class Rebuild:
    """Documents staged to replace all of an index's contents.

    With ``Feature.ATOMIC_REBUILD`` searches keep seeing the old documents
    until ``promote()`` swaps the new set in at once. Changes made to the
    live index while a rebuild runs are lost on promote, as with alias swaps
    in search engines; re-sync them afterwards if that matters.
    """

    def upsert(self, docs: Iterable["Document"]) -> WriteResult:
        raise NotImplementedError

    def promote(self) -> None:
        raise NotImplementedError

    def abort(self) -> None:
        raise NotImplementedError


class DirectRebuild(Rebuild):
    """Fallback for backends without atomic rebuilds: clear, then write live."""

    def __init__(self, backend: "BaseBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        backend.setup(index)
        backend.clear(index).wait()

    def upsert(self, docs: Iterable["Document"]) -> WriteResult:
        return self.backend.upsert(self.index, docs)

    def promote(self) -> None:
        pass

    def abort(self) -> None:
        pass


class BaseBackend:
    """One configured search engine.

    Subclasses declare ``features`` and ``family`` and implement the
    underscore methods; the public methods add validation so unsupported
    features fail loudly before anything is sent.
    """

    family: ClassVar[str] = ""
    node_families: ClassVar[frozenset[str]] = frozenset()
    """Node families accepted besides ``family``, e.g. ones shared with a sibling engine."""
    features: Features = Features()

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        self.alias = alias
        self.params = params
        self.options: Mapping[str, Any] = params.get("OPTIONS", {})

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.alias!r}>"

    def accepts(self, family: str) -> bool:
        return family == self.family or family in self.node_families

    def require(self, feature: Feature, hint: str = "") -> None:
        if not self.features.has(feature):
            raise UnsupportedFeature(feature.value, backend=self.alias, hint=hint)

    def validate(self, spec: "SearchSpec") -> None:
        roots = [spec.query] if spec.query is not None else []
        for root in [*roots, *spec.filters]:
            for node in root.walk():
                if node.family is not None and not self.accepts(node.family):
                    raise UnsupportedFeature(
                        type(node).__qualname__,
                        backend=self.alias,
                        hint=f"It only works on {node.family} backends.",
                    )
                if node.requires is not None:
                    self.require(node.requires)
        for facet in spec.facets:
            self.require(facet.requires)
            if isinstance(facet, TermsFacet) and facet.multi:
                self.require(Feature.FACET_DISJUNCTIVE)
        if spec.highlight:
            self.require(Feature.HIGHLIGHT)
        limits = self.features.limits
        depth = spec.page * spec.page_size
        if limits.max_total_hits is not None and depth > limits.max_total_hits:
            raise UnsupportedFeature(
                f"results beyond {limits.max_total_hits}",
                backend=self.alias,
                hint="Narrow the search instead of paging this deep.",
            )
        if limits.max_page_size is not None and spec.page_size > limits.max_page_size:
            raise UnsupportedFeature(
                f"page size {spec.page_size}",
                backend=self.alias,
                hint=f"The maximum is {limits.max_page_size}.",
            )

    def execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        self.validate(spec)
        return self._execute(index, spec)

    async def aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        self.validate(spec)
        return await self._aexecute(index, spec)

    def setup(self, index: type["Index"]) -> None:
        """Create whatever storage ``index`` needs (tables, mappings, settings).

        Must be idempotent: it runs before every indexing pass.
        """

    def upsert(self, index: type["Index"], docs: Iterable["Document"]) -> WriteResult:
        return self._upsert(index, list(docs))

    def delete(self, index: type["Index"], ids: Sequence[str]) -> WriteResult:
        return self._delete(index, list(ids))

    def clear(self, index: type["Index"]) -> WriteResult:
        return self._clear(index)

    def start_rebuild(self, index: type["Index"]) -> Rebuild:
        """Begin replacing every document of ``index``; see ``Rebuild``.

        Creates whatever storage the rebuild needs, so callers don't run
        ``setup()`` first.
        """
        if self.features.has(Feature.ATOMIC_REBUILD):
            return self._start_rebuild(index)
        return DirectRebuild(self, index)

    def check(self) -> list[Issue]:
        return []

    def close(self) -> None:
        pass

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        raise NotImplementedError

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await asyncio.to_thread(self._execute, index, spec)

    def _upsert(self, index: type["Index"], docs: list["Document"]) -> WriteResult:
        raise NotImplementedError

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        raise NotImplementedError

    def _clear(self, index: type["Index"]) -> WriteResult:
        raise NotImplementedError

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        raise NotImplementedError
