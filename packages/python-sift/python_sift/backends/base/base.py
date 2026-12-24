import asyncio
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

from python_sift.backends.base import lifts
from python_sift.backends.base.cache import ResultCache
from python_sift.backends.base.facet_values import ValuePage, value_matches
from python_sift.backends.base.features import (
    Feature,
    Features,
    Support,
    WriteVisibility,
)
from python_sift.backends.base.health import Issue
from python_sift.backends.base.steps import Call, Offload, Steps, arun, run
from python_sift.backends.base.writes import (
    DirectRebuild,
    ManagedRebuild,
    Rebuild,
    WriteResult,
)
from python_sift.exceptions import (
    BackendError,
    InvalidCursor,
    InvalidSearch,
    RebuildRunning,
    UnsupportedFeature,
)
from python_sift.query import (
    cursor,
    embedding,
    hybrid,
    picking,
    pinned_neighbours,
    positions,
    range_selection,
    ranking,
    relax,
    similar,
    spelling,
    tiers,
)
from python_sift.query.facets import FACET_SCAN, TermsFacet
from python_sift.query.sorting import SCORE, by_score
from python_sift.results import Bucket
from python_sift.schema import embedders

if TYPE_CHECKING:
    from python_sift.query.nodes import Node
    from python_sift.query.search import SearchSpec
    from python_sift.query.spelling import Suggestion
    from python_sift.query.synonyms import Synonyms
    from python_sift.query.typos import Typos
    from python_sift.results import Results
    from python_sift.schema.index import Document, Index
    from python_sift.text.analysis import Analyzer, Stage


MAX_PREFIX = 100
MAX_FACET_VALUES = 100
"""The most values one facet_values() call returns, whatever size it asks for."""
REBUILD_CHECK_INTERVAL = 1.0
"""Seconds a process trusts its last look for a running rebuild."""


class BaseBackend:
    """One configured search engine.

    Subclasses declare ``features`` and ``family`` and implement the
    underscore methods; the public methods add validation so unsupported
    features fail loudly before anything is sent.
    """

    family: ClassVar[str] = ""
    facet_offsets: ClassVar[bool] = False
    max_values_per_facet: int | None = None
    node_families: ClassVar[frozenset[str]] = frozenset()
    """Node families accepted besides ``family``, e.g. ones shared with a sibling engine."""
    features: Features = Features()
    approximate_typos: bool = False
    """Whether typo rules are approximated (words that look alike enough)
    rather than typos counted."""
    field_options: ClassVar[bool] = False
    """Whether a field's ``options[family]`` reach the engine, merged into
    its mapping or schema. Engines without settings per field ignore them."""
    feature_hints: ClassVar[Mapping[Feature, str]] = {}
    """What to do instead of a feature this engine lacks, for its refusal."""
    query_errors: ClassVar[tuple[type[Exception], ...]] = ()
    """What the engine's client raises for a request the engine refuses,
    besides ``BackendError``."""
    request_kind: ClassVar[str] = ""
    """What ``native()`` hooks are handed, when backends share it (the SQL
    backends' ``SqlRequest``); by default each family builds its own."""

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        self.alias = alias
        self.params = params
        self.options: Mapping[str, Any] = params.get("OPTIONS", {})
        self.cache: ResultCache | None = None
        self.like: BaseBackend | None = None
        """The engine this one behaves like (``OPTIONS["behave_like"]``), if any."""
        self._own_features = self.features
        """What this backend can do itself; ``behave_like`` takes it again,
        once a subclass's ``__init__`` has settled its features."""
        self._rebuild_checks: dict[str, tuple[float, str | None]] = {}
        self._set_up: set[str] = set()
        self.lift_memory = lifts.Memory()

    def behave_like(self, other: "BaseBackend") -> None:
        """Refuse what ``other`` can't do, as well as what this one can't:
        a development or test backend (memory, SQLite) standing in for
        production's engine, so code it can't run fails here first.
        ``other`` is never connected to; only its features, the queries it
        accepts and how it builds requests are used."""
        self.like = other
        self._own_features = self.features
        self.features = self.features.within(other.features)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.alias!r}>"

    def accepts(self, family: str) -> bool:
        own = family == self.family or family in self.node_families
        return own and (self.like is None or self.like.accepts(family))

    def require(self, feature: Feature, hint: str = "") -> None:
        if not self.features.has(feature):
            raise UnsupportedFeature(
                feature.value,
                backend=self.alias,
                hint=hint or (self.like or self).feature_hints.get(feature, ""),
                like=self._imitated(self._own_features.has(feature)),
            )

    def _imitated(self, own: bool) -> str:
        """The imitated engine's name when a refusal is only its doing:
        this backend could (``own``), the engine it behaves like can't."""
        return type(self.like).__name__ if own and self.like is not None else ""

    def _hook_requests(self) -> str:
        return self.request_kind or self.family

    def _require_hookable_like_engine(self) -> None:
        """A hook is written for the imitated engine's request: a stand-in
        that builds another kind would hand it something it can't edit."""
        like = self.like
        if like is not None and like._hook_requests() != self._hook_requests():
            raise UnsupportedFeature(
                Feature.REQUEST_HOOKS.value,
                backend=self.alias,
                hint=(
                    f"This search's native() hooks are written for {type(like).__name__}, "
                    f"whose requests {type(self).__name__} doesn't build."
                ),
            )

    def require_nodes(self, roots: Iterable["Node"]) -> None:
        """Refuse nodes of another engine, or needing a missing feature."""
        for root in roots:
            for node in root.walk():
                if node.family is not None and not self.accepts(node.family):
                    raise UnsupportedFeature(
                        type(node).__qualname__,
                        backend=self.alias,
                        hint=f"It only works on {node.family} backends.",
                        like=self._imitated(
                            node.family == self.family
                            or node.family in self.node_families
                        ),
                    )
                for feature in node.features():
                    self.require(feature)

    def validate(self, spec: "SearchSpec", index: type["Index"] | None = None) -> None:
        roots = [spec.query] if spec.query is not None else []
        self.require_nodes([*roots, *spec.filters, *ranking.conditions(spec.boosts)])
        for facet in spec.facets:
            self.require(facet.requires)
            if isinstance(facet, TermsFacet) and facet.multi:
                self.require(Feature.FACET_DISJUNCTIVE)
        if spec.highlight:
            self.require(Feature.RESULTS_HIGHLIGHT)
        if spec.native:
            self.require(Feature.REQUEST_HOOKS)
            self._require_hookable_like_engine()
        if any(sort.origin is not None for sort in spec.sort):
            self.require(Feature.SORT_GEO_DISTANCE)
        self.check_boosts(spec, index)
        if spec.collapse is not None:
            self.require(Feature.RESULTS_COLLAPSE)
            if spec.after is not None:
                raise UnsupportedFeature(
                    "cursors over collapsed results",
                    backend=self.alias,
                    hint="Page collapsed results by number.",
                )
        if spec.snapshot is not None:
            self.require(
                Feature.PAGINATION_SNAPSHOT,
                hint="Page with plain cursors; they may see writes made meanwhile.",
            )
        if spec.after is not None:
            self.require(Feature.PAGINATION_CURSOR)
            scored = by_score(spec)
            if (scored and not spec.sort) or any(
                item.field == SCORE for item in spec.sort
            ):
                self.require(
                    Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                    hint="Order by fields to page this backend with cursors.",
                )
            if index is not None:
                cursor.check_key(index, spec.sort, scored, spec.after)
            if spec.page != 1:
                raise InvalidSearch(
                    "A cursor replaces the page number: page with "
                    "page(1, size=...).after(cursor)."
                )
            expected = cursor.sort_fingerprint(spec.sort, scored)
            if spec.after_sort != expected:
                raise InvalidCursor("This cursor came from a search with another sort.")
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

    def check_boosts(
        self, spec: "SearchSpec", index: type["Index"] | None = None
    ) -> None:
        """Refuse the boosts of ``spec`` this backend can't rank by, however
        many documents match."""
        values = len(ranking.by_value(spec.boosts))
        if values:
            self.require(Feature.RANKING_BOOST)
        if len(spec.boosts) > values:
            self.require(Feature.RANKING_BOOST_IF)
        limits = self.features.limits
        conditions = len(set(ranking.conditions(spec.boosts)))
        most = limits.max_boost_conditions
        if most is not None and conditions > most:
            raise UnsupportedFeature(
                f"boosting by {conditions} conditions in one search",
                backend=self.alias,
                hint=f"The maximum is {most}. Join conditions that get the same "
                "factor with |.",
            )
        most = limits.max_boost_values
        if most is not None and values > most:
            raise UnsupportedFeature(
                f"boosting by {values} values in one search",
                backend=self.alias,
                hint=f"The maximum is {most}. Store one number that combines them.",
            )

    def can_boost(self, index: type["Index"], spec: "SearchSpec") -> bool:
        """Whether a search can have the boosts of ``spec``, for code that
        adds some by itself: it leaves out what would make the search fail."""
        try:
            self.require_nodes(ranking.conditions(spec.boosts))
            self.check_boosts(spec, index)
        except UnsupportedFeature:
            return False
        return True

    def _cache_for(self, spec: "SearchSpec") -> "ResultCache | None":
        # Native hooks are code, which can't be part of a cache key.
        # Snapshot searches see a point in time, not the index as cached.
        if not spec.cache or spec.native or spec.snapshot is not None:
            return None
        return self.cache

    def engine_embedded(self, index: type["Index"]) -> frozenset[str]:
        """The vector fields of ``index`` this backend's engine embeds itself.

        Documents reach it with their text, and ``nearest_text()`` queries
        with the query text; other vector fields use Python embedders.
        """
        return frozenset()

    def can_filter(self, index: type["Index"], node: "Node") -> bool:
        """Whether the engine can express ``node`` as a filter. Some refuse
        certain values, such as a blank one, which no document has either."""
        return True

    def keeping(
        self, index: type["Index"], nodes: "Sequence[Node]"
    ) -> "Callable[[Any], Any]":
        """A ``native()`` hook that adds ``nodes`` to the request's filter
        again, for searches that go wrong when an earlier hook drops them."""
        return lambda request: request

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        """Whether the engine runs this hybrid search itself; otherwise sift
        fuses a text and a vector search (``python_sift.query.hybrid``)."""
        return False

    def execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        return run(self._search_steps(index, spec))

    async def aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await arun(self._search_steps(index, spec))

    def _search_steps[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        """One search, from the spec to results: the logic both ``execute``
        and ``aexecute`` run."""
        spec = lifts.resumed(self, spec)
        if spec.lifts and spec.boosts:
            return (yield from lifts.search(self, index, spec))
        return (yield from self._whole_search(index, spec))

    def refused(self, error: Exception) -> bool:
        """Whether a search failed because of what it asks, not because the
        engine couldn't be reached or ran out of time."""
        kinds = (UnsupportedFeature, BackendError, *self.query_errors)
        return isinstance(error, kinds) and not isinstance(error, lifts.Unfinished)

    def _whole_search[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        """A search as it is, cheapest checks first."""
        if spec.snapshot is not None and hybrid.find_hybrid(spec) is not None:
            # Hybrid rankings have no cursor to carry a snapshot to the next page.
            raise UnsupportedFeature(
                "hybrid searches over a snapshot",
                backend=self.alias,
                hint="Page by number without snapshot().",
            )
        side = hybrid.single_side(spec)
        if side is not spec:
            self.require(Feature.VECTOR_HYBRID)
            found = yield from self._search_steps(index, side)
            return replace(found, spec=spec)
        if spec.after is not None and positions.position_of(spec.after) is not None:
            # A cursor holding a position: the pages that cover it.
            return (yield from positions.page(self, index, spec))
        if (
            similar.find(spec) is not None
            and self.features.support(Feature.TEXT_MORE_LIKE_THIS) is not Support.NATIVE
        ):
            # The extracted terms can exceed the engine's word limit and
            # require a combined ranking with position cursors.
            spec = yield self.blocking(lambda: similar.emulate(self, index, spec))
        if positions.needed(self, spec) or tiers.needed(self, spec):
            start = (spec.page - 1) * spec.page_size
            # Each hit's position becomes its cursor.
            found = yield from self._unnumbered_steps(index, spec)
            return positions.numbered(found, start)
        return (yield from self._unnumbered_steps(index, spec))

    def _unnumbered_steps[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        tiered = tiers.needed(self, spec)
        if hybrid.find_hybrid(spec) is not None and (
            tiered or not self.native_hybrid(index, spec)
        ):
            # Two searches fused here; each embeds and validates its own part.
            self.require(Feature.VECTOR_HYBRID)
            return (
                yield Call(
                    lambda: hybrid.execute(self, index, spec),
                    lambda: hybrid.aexecute(self, index, spec),
                )
            )
        if (
            not tiered
            and relax.relaxing(spec)
            and self.features.support(Feature.TEXT_RELAX) is not Support.NATIVE
        ):
            # Searched again with fewer words while nothing is found.
            return (
                yield Call(
                    lambda: relax.execute(self, index, spec),
                    lambda: relax.aexecute(self, index, spec),
                )
            )
        if pinned_neighbours.needed(self, spec):
            self.validate(spec, index)
            pinned_neighbours.check(self, spec)
            # Embedded once, for all the rankings the facets take.
            spec = yield from self._embedded(index, spec)
            return (yield from pinned_neighbours.search(self, index, spec))
        if tiered:
            self.validate(spec, index)
            return (yield from tiers.search(self, index, spec))
        # Embedding only turns nearest_text() into nearest(), which needs the
        # same features: validate first, so a refused search costs no model call.
        self.validate(spec, index)
        spec = yield from self._embedded(index, spec)
        searched = range_selection.search(self, index, spec)
        cache = self._cache_for(spec)
        if cache is None:
            return (yield from searched)
        generation = yield from cache.generation(self.alias, index)
        key = cache.key(self.alias, index, spec, generation)
        cached = yield cache.get(key)
        if cached is not None:
            searched.close()
            return replace(cached, from_cache=True)
        results = yield from searched
        yield cache.set(key, cache.entry(results), cache.timeout_for(spec))
        return results

    def _embedded(
        self, index: type["Index"], spec: "SearchSpec"
    ) -> Steps["SearchSpec"]:
        engine_embedded = self.engine_embedded(index)
        if not embedding.needs_embedding(spec, engine_embedded):
            return spec
        return (yield Offload(lambda: embedding.resolve(index, spec, engine_embedded)))

    def blocking[T](self, work: Callable[[], T]) -> Call[T]:
        """``work`` as a step: called directly, or through ``run_blocking``."""
        return Call(work, lambda: self.run_blocking(work))

    def _engine_steps[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        """The engine's part of a search. Backends that send several requests
        at once yield them as a ``Round``, to go with those of other searches."""
        return (
            yield Call(
                lambda: self._execute(index, spec), lambda: self._aexecute(index, spec)
            )
        )

    def invalidate(self, index: type["Index"]) -> None:
        """Drop cached results of ``index``; writes do this themselves."""
        run(self._invalidate(index))

    async def ainvalidate(self, index: type["Index"]) -> None:
        await arun(self._invalidate(index))

    def _invalidate(self, index: type["Index"]) -> Steps[None]:
        if self.cache is not None:
            yield from self.cache.invalidate(self.alias, index)

    def _written(self, index: type["Index"], result: WriteResult) -> Steps[WriteResult]:
        """Invalidate after a write, and again once it's visible to searches.

        On refresh-based engines a search between the write and the refresh
        would otherwise cache the old documents under the new generation.
        """
        yield from self._invalidate(index)
        if (
            self.cache is None
            or self.features.write_visibility is WriteVisibility.IMMEDIATE
        ):
            return result
        return result.then(
            lambda timeout: self.invalidate(index), lambda: self.ainvalidate(index)
        )

    def setup(self, index: type["Index"]) -> None:
        """Create whatever storage ``index`` needs (tables, mappings, settings).

        Must be idempotent: ``python_sift.indexing.setup()`` runs it whenever
        asked, and writes run it once per backend (``ensure_setup()``).
        """

    async def asetup(self, index: type["Index"]) -> None:
        await self.run_blocking(lambda: self.setup(index))

    def ensure_setup(self, index: type["Index"]) -> None:
        """``setup()`` once per index in this backend's lifetime, for writes
        that can arrive before anyone set the index up: an app's saves on a
        fresh database, before its first rebuild. Changed settings are
        applied by an explicit setup or a rebuild, not by writes."""
        run(self._ensure_setup(index))

    async def aensure_setup(self, index: type["Index"]) -> None:
        await arun(self._ensure_setup(index))

    def _ensure_setup(self, index: type["Index"]) -> Steps[None]:
        if index._meta.name not in self._set_up:
            yield Call(lambda: self.setup(index), lambda: self.asetup(index))
            self._set_up.add(index._meta.name)

    def prepare_writes(
        self, index: type["Index"], docs: Iterable["Document"]
    ) -> list["Document"]:
        """Documents as this backend stores them: vector text embedded in
        Python, except where the engine embeds it. Each is checked first, so
        a batch with a document the engine would refuse writes nothing."""
        docs = list(docs)
        for doc in docs:
            self.check_document(index, doc)
        return embedders.embed_documents(index, docs, skip=self.engine_embedded(index))

    def check_document(self, index: type["Index"], doc: "Document") -> None:
        """Raise ``DocumentError`` for a document the engine can't store,
        saying what to change. Engines with such limits override this."""

    def upsert(self, index: type["Index"], docs: Iterable["Document"]) -> WriteResult:
        return run(self._upsert_steps(index, docs))

    async def aupsert(
        self, index: type["Index"], docs: Iterable["Document"]
    ) -> WriteResult:
        return await arun(self._upsert_steps(index, docs))

    def _upsert_steps(
        self, index: type["Index"], docs: Iterable["Document"]
    ) -> Steps[WriteResult]:
        prepared = yield Offload(lambda: self.prepare_writes(index, docs))
        result = yield Call(
            lambda: self._upsert(index, prepared),
            lambda: self._aupsert(index, prepared),
        )
        staging = yield from self._rebuilding(index)
        if staging is not None:
            # A rebuild is filling another target; it must see this write too,
            # or the write is lost when the rebuild is swapped in.
            target = staging
            staged = yield Call(
                lambda: self._upsert_into(target, index, prepared),
                lambda: self._aupsert_into(target, index, prepared),
            )
            result = result.joined(staged)
        return (yield from self._written(index, result))

    def delete(self, index: type["Index"], ids: Sequence[str]) -> WriteResult:
        return run(self._delete_steps(index, list(ids)))

    async def adelete(self, index: type["Index"], ids: Sequence[str]) -> WriteResult:
        return await arun(self._delete_steps(index, list(ids)))

    def _delete_steps(self, index: type["Index"], ids: list[str]) -> Steps[WriteResult]:
        result = yield Call(
            lambda: self._delete(index, ids), lambda: self._adelete(index, ids)
        )
        staging = yield from self._rebuilding(index)
        if staging is not None:
            target = staging
            staged = yield Call(
                lambda: self._delete_from(target, index, ids),
                lambda: self._adelete_from(target, index, ids),
            )
            result = result.joined(staged)
        return (yield from self._written(index, result))

    def clear(self, index: type["Index"]) -> WriteResult:
        return run(self._clear_steps(index))

    async def aclear(self, index: type["Index"]) -> WriteResult:
        return await arun(self._clear_steps(index))

    def _clear_steps(self, index: type["Index"]) -> Steps[WriteResult]:
        result = yield Call(lambda: self._clear(index), lambda: self._aclear(index))
        return (yield from self._written(index, result))

    def rebuilding(self, index: type["Index"]) -> str | None:
        """Where a running rebuild of ``index`` writes, if one is running.

        Looked up in the backend's own storage, so rebuilds in other
        processes are seen too, at most ``REBUILD_CHECK_INTERVAL`` late.
        """
        return run(self._rebuilding(index))

    def _rebuilding(self, index: type["Index"]) -> Steps[str | None]:
        name = index._meta.name
        cached = self._rebuild_checks.get(name)
        now = time.monotonic()
        if cached is not None and now - cached[0] < REBUILD_CHECK_INTERVAL:
            return cached[1]
        target = yield Call(
            lambda: self._find_rebuild(index), lambda: self._afind_rebuild(index)
        )
        self._rebuild_checks[name] = (now, target)
        return target

    def note_rebuild(self, index: type["Index"], target: str | None) -> None:
        """Remember that a rebuild of ``index`` started (``target``) or ended
        (``None``), so this process's writes follow without looking it up."""
        self._rebuild_checks[index._meta.name] = (time.monotonic(), target)

    def forget_rebuild_checks(self) -> None:
        """Look for running rebuilds in the backend's storage on the next
        write, as another process would."""
        self._rebuild_checks.clear()

    @staticmethod
    def bucket_identity(value: Any) -> Any:
        """The identity used by the engine for facet counts and groups."""
        return value

    def facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Values of ``field`` with a word starting with ``prefix``, counted
        among the matches of ``spec``: a search box over a long facet.

        Like a multi-select facet, the field's own selection doesn't narrow
        its own values; selections on other facets do.
        """
        self.require(Feature.FACET_SEARCH)
        prefix = prefix.strip()[:MAX_PREFIX]
        if not prefix or size < 1:
            return []
        spec = hybrid.single_side(spec)
        grouped = picking.grouped_field(spec, field)
        if (
            not grouped
            and hybrid.find_hybrid(spec) is not None
            and (tiers.needed(self, spec) or not self.native_hybrid(index, spec))
        ):
            # Fusion adds vector-only hits but keeps the text search's facets.
            spec, _ = hybrid.split(spec, 1)
        spec = replace(spec, facets=tuple(f for f in spec.facets if f.field != field))
        narrowed = replace(
            spec,
            snapshot=None,
            filters=(*spec.filters, *picking.selection_filters(spec)),
            facets=(),
            highlight=(),
            snippets=None,
            sort=(),
            boosts=(),
            page=1,
            page_size=1,
            after=None,
            after_sort="",
        )
        self.validate(narrowed, index)
        size = min(size, MAX_FACET_VALUES)
        if grouped:
            return picking.facet_values(
                self, index, spec, narrowed, field, prefix, size
            )
        if pinned_neighbours.needed(self, narrowed):
            pinned_neighbours.check(self, narrowed)
            narrowed = run(self._embedded(index, narrowed))
            return pinned_neighbours.facet_values(
                self, index, narrowed, field, prefix, size
            )
        if tiers.needed(self, narrowed):
            return tiers.facet_values(self, index, narrowed, field, prefix, size)
        return self._facet_values(index, narrowed, field, prefix, size)

    async def afacet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        return await self.run_blocking(
            lambda: self.facet_values(index, spec, field, prefix, size)
        )

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Stop once the most frequent matching values have been found."""
        found: list[Bucket] = []
        offset = 0
        while True:
            batch = min(FACET_SCAN, self.max_values_per_facet or FACET_SCAN)
            page = ValuePage(
                field, size=batch, prefix=prefix, offset=offset, wanted=size
            )
            scan = replace(spec, facets=(page,))
            buckets = self.execute(index, scan).facets[field].buckets
            found.extend(b for b in buckets if value_matches(b.value, prefix))
            if len(found) >= size or len(buckets) < page.size:
                return found[:size]
            if not self.facet_offsets:
                raise UnsupportedFeature(
                    "searching beyond the available facet values",
                    backend=self.alias,
                    hint="Narrow the search with filters before looking up values.",
                )
            offset += len(buckets)

    def explain(
        self, analyzer: "Analyzer", text: str, *, searching: bool = False
    ) -> list["Stage"]:
        """The tokens ``analyzer`` makes of ``text`` after each of its steps
        (``searching``: as a search is analysed), without an index."""
        self.require(Feature.TEXT_ANALYZERS)
        return self._explain(analyzer, text, searching)

    def _explain(
        self, analyzer: "Analyzer", text: str, searching: bool
    ) -> list["Stage"]:
        if self.features.support(Feature.TEXT_ANALYZERS) is Support.EMULATED:
            from python_sift.text.pipeline import stages

            return list(stages(analyzer, text, searching))
        raise NotImplementedError

    def close_snapshot(self, snapshot: cursor.Snapshot) -> None:
        """Release a snapshot before it expires; ``scan()`` does this itself."""

    def release_snapshot(
        self, snapshot: cursor.Snapshot, error: BaseException | None = None
    ) -> Steps[None]:
        """Close a snapshot without masking the failure that ended the search."""

        def close() -> None:
            self.close_snapshot(snapshot)

        try:
            yield Call(close, lambda: asyncio.shield(self.run_blocking(close)))
        except Exception as failure:
            if error is None:
                raise
            error.add_note(f"Closing its snapshot failed too: {failure!r}")

    def analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        """The tokens ``field``'s text analysis makes of ``text`` (``Feature.TEXT_ANALYZE``).

        For checking why something matches or doesn't: stemming, stopwords,
        tokenizing. Not for production searches.
        """
        self.require(Feature.TEXT_ANALYZE)
        index.get_field(field)  # unknown fields fail like everywhere else
        return self._analyze(index, field, text)

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        raise NotImplementedError

    def suggest(
        self, index: type["Index"], text: str, fields: Sequence[str]
    ) -> "Suggestion | None":
        """A corrected ``text``, or None; see ``python_sift.query.spelling``."""
        self.require(Feature.TEXT_SUGGEST)
        typed = spelling.typed_words(text)
        if not typed:
            return None
        candidates = self._spelling_candidates(index, typed, list(fields))
        replacements = {}
        for word in typed:
            better = spelling.closest(word, candidates.get(word, {}))
            if better is not None:
                replacements[word] = better
        return spelling.correct(text, replacements)

    async def asuggest(
        self, index: type["Index"], text: str, fields: Sequence[str]
    ) -> "Suggestion | None":
        return await self.run_blocking(lambda: self.suggest(index, text, fields))

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Per typed word: indexed words that could be meant, with document counts.

        Include the word itself (with its count) when it is indexed, so it's
        kept as typed.
        """
        raise NotImplementedError

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        """Store ``index``'s stopwords in the engine (``Feature.TEXT_STOPWORDS``)."""
        raise NotImplementedError(f"{type(self).__name__} keeps no stopwords itself.")

    def set_synonyms(self, index: type["Index"], rules: "Synonyms") -> None:
        """Store ``index``'s synonym rules in the engine (``Feature.TEXT_SYNONYMS``)."""
        raise NotImplementedError(f"{type(self).__name__} applies no synonyms itself.")

    def set_typos(self, index: type["Index"], rules: "Typos | None") -> None:
        """Give the engine ``index``'s typo rules, where it keeps them per
        index; most read them with each search, so there's nothing to do."""

    def start_rebuild(
        self, index: type["Index"], *, force: bool = False
    ) -> Rebuild[Any]:
        """Begin replacing every document of ``index``; see ``Rebuild``.

        Creates whatever storage the rebuild needs, so callers don't run
        ``setup()`` first. Refuses while another rebuild of ``index`` runs;
        ``force`` discards that one instead, for one that was interrupted.
        """
        return run(self._start_rebuild_steps(index, force))

    async def astart_rebuild(
        self, index: type["Index"], *, force: bool = False
    ) -> Rebuild[Any]:
        return await arun(self._start_rebuild_steps(index, force))

    def _start_rebuild_steps(
        self, index: type["Index"], force: bool
    ) -> Steps[Rebuild[Any]]:
        if not self.features.has(Feature.INDEXING_ATOMIC_REBUILD):
            direct = yield self.blocking(lambda: DirectRebuild(self, index))
            return ManagedRebuild(direct)
        if not force:
            running = yield Call(
                lambda: self._find_rebuild(index), lambda: self._afind_rebuild(index)
            )
            if running is not None:
                raise RebuildRunning(
                    f"A rebuild of {index._meta.name} is already running on "
                    f"search backend {self.alias!r} (filling {running!r}). Wait "
                    "for it to finish; if it was interrupted, rebuild with "
                    "force=True (`manage.py sift rebuild --force`) to discard it."
                )
        rebuild = yield self.blocking(lambda: self._start_rebuild(index))
        self.note_rebuild(index, rebuild.target)
        return ManagedRebuild(rebuild)

    def check(self) -> list[Issue]:
        return []

    def close(self) -> None:
        pass

    async def aclose(self) -> None:
        """Close connections, including the running event loop's async ones."""
        self.close()

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        raise NotImplementedError

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await self.run_blocking(lambda: self._execute(index, spec))

    async def run_blocking[T](self, work: Callable[[], T]) -> T:
        """Run sync engine work from async code: in a worker thread here;
        backends whose connections belong to a thread or have an async
        driver run it there instead."""
        return await asyncio.to_thread(work)

    def _live_target(self, index: type["Index"]) -> str:
        """Where searches and writes of ``index`` go: the engine's name for
        it (an index name, an alias, a collection)."""
        raise NotImplementedError

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list["Document"]
    ) -> WriteResult:
        """Write ``docs`` to ``target``: the live index or a rebuild's storage."""
        raise NotImplementedError

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        raise NotImplementedError

    def _clear(self, index: type["Index"]) -> WriteResult:
        raise NotImplementedError

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        """The storage a running rebuild of ``index`` fills, found in the
        engine (its marker), so other processes' rebuilds are seen too."""
        return None

    def _start_rebuild(self, index: type["Index"]) -> Rebuild[Any]:
        raise NotImplementedError

    def _upsert(self, index: type["Index"], docs: list["Document"]) -> WriteResult:
        return self._upsert_into(self._live_target(index), index, docs)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        return self._delete_from(self._live_target(index), index, ids)

    async def _aupsert(
        self, index: type["Index"], docs: list["Document"]
    ) -> WriteResult:
        return await self._aupsert_into(self._live_target(index), index, docs)

    async def _adelete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        return await self._adelete_from(self._live_target(index), index, ids)

    async def _aupsert_into(
        self, target: str, index: type["Index"], docs: list["Document"]
    ) -> WriteResult:
        return await self.run_blocking(lambda: self._upsert_into(target, index, docs))

    async def _adelete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return await self.run_blocking(lambda: self._delete_from(target, index, ids))

    async def _aclear(self, index: type["Index"]) -> WriteResult:
        return await self.run_blocking(lambda: self._clear(index))

    async def _afind_rebuild(self, index: type["Index"]) -> str | None:
        return await self.run_blocking(lambda: self._find_rebuild(index))
