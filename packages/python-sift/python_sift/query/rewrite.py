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
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature, Support
from python_sift.exceptions import UnsupportedFeature
from python_sift.query.nodes import Match, transform

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

type Rewriter = Callable[[type["Index"], "SearchSpec", "BaseBackend"], "SearchSpec"]

type Blocking = Callable[[Callable[[], "SearchSpec"]], Awaitable["SearchSpec"]]


async def _in_thread(work: Callable[[], "SearchSpec"]) -> "SearchSpec":
    return await asyncio.to_thread(work)


run_blocking: Blocking = _in_thread
"""How async searches run rewriters and resolvers, which may read a
database: in a worker thread here. A framework whose database connections
belong to a thread sets its own (django-sift: ``sync_to_async``)."""

rewriters: list[Rewriter] = []
"""In the order they run: registered rewriters as registered, then sift's
rules in their ``RuleSource.order``, however they were registered."""

resolvers: list[Rewriter] = []
"""Run on every search, ``without_rewrites()`` too: they make nodes the
backend can't take into ones it can (an integration's own filter, such as
django-sift's queryset, into document ids on a search engine). Unlike
rewriters (synonyms, curations), the search means the same afterwards."""

checking: ContextVar[bool] = ContextVar("checking", default=False)
"""True while ``python_sift.checks`` resolves a search it only builds and
never runs: a resolver makes the nodes it would, without reading anything
(django-sift's queryset becomes document ids, none of them read), since a
check may run before there's anything to read."""


def register_rewriter(rewriter: Rewriter) -> Rewriter:
    """Run ``rewriter`` on every search, after the rewriters registered
    before it and before sift's own rules (curations, stopwords, synonyms)."""
    if rewriter not in rewriters:
        rewriters.append(rewriter)
        rewriters.sort(key=_order)  # stable: equal orders keep registration order
    return rewriter


def _order(rewriter: Rewriter) -> int:
    return rewriter.order if isinstance(rewriter, RuleSource) else 0


def register_resolver(resolver: Rewriter) -> Rewriter:
    """Run ``resolver`` on every search before the backend sees it; see
    ``resolvers``."""
    if resolver not in resolvers:
        resolvers.append(resolver)
    return resolver


class RuleSource[R]:
    """Where one kind of rule (synonyms, stopwords, curations) comes from,
    and the rewriter applying them: a ``Rewriter`` itself.

    ``source(index, language)`` gives an index's rules for searches in
    ``language`` (``localize.search_language``): rules can differ per
    language. ``language`` is ``None`` for an index without languages, and
    for engines given one index's rules for all of its languages at once.
    django-sift points it at the admin's.
    ``use()`` sets it and registers the rewriter once, so using it again
    replaces the rules instead of applying two sets. ``order`` places it
    among the other kinds, whichever is used first: curations match the
    words as typed, so they come before stopwords and synonyms change them. Backends that do this
    kind of rule themselves (``native``) are left to it: they get the rules
    through ``for_index()`` when they set an index up. ``apply_native`` is
    what sift still does to searches on those engines.
    """

    def __init__(
        self,
        empty: R,
        apply: Callable[[type["Index"], "SearchSpec", R], "SearchSpec"],
        *,
        order: int,
        native: Feature | None = None,
        apply_native: Callable[[type["Index"], "SearchSpec", R], "SearchSpec"]
        | None = None,
    ) -> None:
        self.empty = empty
        self.apply = apply
        self.order = order
        self.native = native
        self.apply_native = apply_native
        self.source: Callable[[type["Index"], str | None], R] | None = None

    def for_index(self, index: type["Index"]) -> R:
        """The rules an engine holding ``index`` is given: a language
        partition's in its language, else every language's."""
        from python_sift.query.localize import search_language

        if self.source is None:
            return self.empty
        return self.source(index, search_language(index, None))

    def use(self, source: Callable[[type["Index"], str | None], R]) -> None:
        """Apply ``source(index, language)``'s rules to every search,
        without Django."""
        self.source = source
        register_rewriter(self)

    def __call__(
        self, index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
    ) -> "SearchSpec":
        if self.source is None:
            return spec
        native = (
            self.native is not None
            and backend.features.support(self.native) is Support.NATIVE
        )
        apply = self.apply_native if native else self.apply
        if apply is None:
            return spec
        from python_sift.query.localize import search_language

        found = self.source(index, search_language(index, spec))
        return apply(index, spec, found) if found else spec


def rewrite(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    from python_sift.query import composed, keywords, localize, ranking, relax, spacing

    if any(
        isinstance(b, ranking.ExactBoost | ranking.ProximityBoost) for b in spec.boosts
    ):
        spec = replace(spec, boosts=ranking.resolve_input(spec.boosts, spec.query))

    # Always: translated fields are read in the search's language, and
    # normalized fields compared with normalized values.
    spec = localize.normalize(
        index, localize.localize(index, _user_syntax(spec, backend))
    )
    spec = resolve(index, spec, backend)
    if spec.rewrite:
        for rewriter in rewriters:
            spec = rewriter(index, spec, backend)
    # Last, so rules (synonyms, curations) still see the text as typed.
    if spec.query is not None:
        expanded = composed.expand_syntax(backend, spec.query)
        if expanded is not spec.query:
            spec = replace(spec, query=expanded)
    spec = keywords.whole_values(index, spec, backend)
    if (
        spec.query is not None
        and backend.features.support(Feature.TEXT_SPLIT_JOIN) is Support.EMULATED
        and any(isinstance(n, Match) and n.split_join for n in spec.query.walk())
        and not relax.relaxing(spec)
    ):
        spec = replace(spec, query=transform(spec.query, spacing.expand))
    if ranking.proximity(spec.boosts):
        from python_sift.query import hybrid
        from python_sift.query.sorting import SCORE

        if spec.sort and all(item.field != SCORE for item in spec.sort):
            spec = replace(
                spec,
                boosts=tuple(
                    b for b in spec.boosts if not isinstance(b, ranking.ProximityBoost)
                ),
            )
        elif hybrid.find_hybrid(spec) or spec.snapshot is not None:
            raise UnsupportedFeature(
                "boost_proximity() with hybrid search or snapshots",
                backend=backend.alias,
                hint="Use a text search with page numbers or position cursors.",
            )
    return spec


def resolve(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    """``spec`` with the ``resolvers`` applied, for ``backend``."""
    for resolver in resolvers:
        spec = resolver(index, spec, backend)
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

    from python_sift.backends.base.features import Feature
    from python_sift.query import syntax
    from python_sift.query.nodes import Everything, Node, UserQuery, transform

    if (
        backend.features.support(Feature.TEXT_USER_SYNTAX) is Support.NATIVE
        or spec.query is None
    ):
        return spec

    def expand(node: Node) -> Node:
        if not isinstance(node, UserQuery):
            return node
        # Nothing searchable typed ("!!!"): it finds what no text would.
        parsed = syntax.parse(node.text)
        found = syntax.to_node(parsed, node.fields, prefix_last=node.prefix_last)
        return found or Everything()

    query = transform(spec.query, expand)
    if isinstance(spec.query, UserQuery) and isinstance(query, Everything):
        return replace(spec, query=None)
    return replace(spec, query=query)
