"""Query rewriting: transforms applied to every search before it runs.

Rewriters receive the index, the ``SearchSpec`` and the backend that will run
it, and return a (possibly) new spec; synonyms and curations are built on
this. Because rewriting happens before the backend sees the search, it works
the same on every backend (a rewriter may leave out what a backend does
natively, like synonyms on Meilisearch), and the result cache keys on the
rewritten search, so changing a rule changes which entries are used.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sift.backends.base.base import BaseBackend
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

type Rewriter = Callable[[type["Index"], "SearchSpec", "BaseBackend"], "SearchSpec"]

type Blocking = Callable[[Callable[[], "SearchSpec"]], Awaitable["SearchSpec"]]


async def _in_thread(work: Callable[[], "SearchSpec"]) -> "SearchSpec":
    return await asyncio.to_thread(work)


run_blocking: Blocking = _in_thread
"""How async searches run rewriters and resolvers, which may read a
database: in a worker thread here. A framework whose database connections
belong to a thread sets its own (django-sift: ``sync_to_async``)."""

rewriters: list[Rewriter] = []

resolvers: list[Rewriter] = []
"""Run on every search, ``without_rewrites()`` too: they make nodes the
backend can't take into ones it can (an integration's own filter, such as
django-sift's queryset, into document ids on a search engine). Unlike
rewriters (synonyms, curations), the search means the same afterwards."""


def register_rewriter(rewriter: Rewriter) -> Rewriter:
    if rewriter not in rewriters:
        rewriters.append(rewriter)
    return rewriter


def register_resolver(resolver: Rewriter) -> Rewriter:
    """Run ``resolver`` on every search before the backend sees it; see
    ``resolvers``."""
    if resolver not in resolvers:
        resolvers.append(resolver)
    return resolver


def rewrite(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    from sift.schema.translations import localize
    from sift.text.normalizers import normalize_spec

    # Always: translated fields are read in the search's language, and
    # normalized fields compared with normalized values.
    spec = normalize_spec(index, localize(index, _user_syntax(spec, backend)))
    for resolver in resolvers:
        spec = resolver(index, spec, backend)
    if not spec.rewrite:
        return spec
    for rewriter in rewriters:
        spec = rewriter(index, spec, backend)
    return spec


async def arewrite(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    """``rewrite`` from async code: off the event loop (``run_blocking``)
    when rewriters or resolvers are registered."""
    if rewriters or resolvers:
        return await run_blocking(lambda: rewrite(index, spec, backend))
    return rewrite(index, spec, backend)


def _user_syntax(spec: "SearchSpec", backend: "BaseBackend") -> "SearchSpec":
    """Parse ``UserQuery`` into a query tree, unless the engine reads it itself.

    Done before other rewriters, so synonyms and stopwords see the words.
    """
    from dataclasses import replace

    from sift.backends.base.features import Feature
    from sift.query import syntax
    from sift.query.nodes import Everything, Node, UserQuery, transform

    if backend.features.has(Feature.USER_SYNTAX) or spec.query is None:
        return spec

    def expand(node: Node) -> Node:
        if not isinstance(node, UserQuery):
            return node
        # Nothing searchable typed ("!!!"): it finds what no text would.
        return syntax.to_node(syntax.parse(node.text), node.fields) or Everything()

    query = transform(spec.query, expand)
    if isinstance(spec.query, UserQuery) and isinstance(query, Everything):
        return replace(spec, query=None)
    return replace(spec, query=query)
