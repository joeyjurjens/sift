import asyncio
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any, ClassVar, Self

from sift.backends.base.cache import ResultCache
from sift.backends.base.features import Feature, Features, WriteVisibility
from sift.exceptions import UnsupportedFeature
from sift.query import cursor, embedding, hybrid, range_selection, similar, spelling
from sift.query.facets import Bucket, RangeFacet, TermsFacet, value_matches
from sift.query.nodes import AnyOf
from sift.query.sorting import SCORE

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.query.spelling import Suggestion
    from sift.results import Results
    from sift.schema.index import Document, Index
    from sift.text.analysis import Analyzer, Stage


FACET_SCAN = 1000
"""How many values emulated facet_values() looks through."""
MAX_PREFIX = 100
REBUILD_CHECK_INTERVAL = 1.0
"""Seconds a process trusts its last look for a running rebuild."""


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


class Rebuild:
    """Documents staged to replace all of an index's contents.

    With ``Feature.ATOMIC_REBUILD`` searches keep seeing the old documents
    until ``promote()`` swaps the new set in at once. Writes to the live
    index while a rebuild runs also go to the staged documents (see
    ``BaseBackend.rebuilding``), so they survive the swap.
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


class InvalidatingRebuild(Rebuild):
    """Wraps a rebuild: documents are prepared for the backend (vector text
    embedded where the engine doesn't), and cached results are dropped once
    the new documents are live."""

    def __init__(
        self,
        rebuild: Rebuild,
        invalidate: Callable[[], None],
        prepare: Callable[[Iterable["Document"]], list["Document"]],
    ) -> None:
        self.rebuild = rebuild
        self.invalidate = invalidate
        self.prepare = prepare

    def upsert(self, docs: Iterable["Document"]) -> WriteResult:
        return self.rebuild.upsert(self.prepare(docs))

    def promote(self) -> None:
        self.rebuild.promote()
        self.invalidate()

    def abort(self) -> None:
        self.rebuild.abort()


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
        self.cache: ResultCache | None = None
        self.like: BaseBackend | None = None
        """The engine this one behaves like (``OPTIONS["behave_like"]``), if any."""
        self._rebuild_checks: dict[str, tuple[float, str | None]] = {}

    def behave_like(self, other: "BaseBackend") -> None:
        """Refuse what ``other`` can't do, as well as what this one can't:
        a development or test backend (memory, SQLite) standing in for
        production's engine, so code it can't run fails here first.
        ``other`` is never connected to; only its features, the queries it
        accepts and how it builds requests are used."""
        self.like = other
        self.features = self.features.within(other.features)

    def __repr__(self) -> str:
        return f"<{type(self).__name__} {self.alias!r}>"

    def accepts(self, family: str) -> bool:
        own = family == self.family or family in self.node_families
        return own and (self.like is None or self.like.accepts(family))

    def require(self, feature: Feature, hint: str = "") -> None:
        if not self.features.has(feature):
            raise UnsupportedFeature(feature.value, backend=self.alias, hint=hint)

    def validate(self, spec: "SearchSpec", index: type["Index"] | None = None) -> None:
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
        if any(sort.origin is not None for sort in spec.sort):
            self.require(Feature.SORT_GEO)
        if spec.boosts:
            self.require(Feature.RANKING_BOOST)
        if spec.collapse is not None:
            self.require(Feature.COLLAPSE)
            if spec.after is not None:
                raise UnsupportedFeature(
                    "cursors over collapsed results",
                    backend=self.alias,
                    hint="Page collapsed results by number.",
                )
        if spec.snapshot is not None:
            self.require(
                Feature.SNAPSHOT,
                hint="Page with plain cursors; they may see writes made meanwhile.",
            )
        if spec.after is not None:
            self.require(Feature.CURSOR_PAGINATION)
            if spec.query is not None and (
                not spec.sort or any(item.field == SCORE for item in spec.sort)
            ):
                self.require(
                    Feature.CURSOR_BY_RELEVANCE,
                    hint="Order by fields to page this backend with cursors.",
                )
            if index is not None:
                cursor.check_key(index, spec.sort, spec.query is not None, spec.after)
            if spec.page != 1:
                raise ValueError(
                    "A cursor replaces the page number; use page(1, size=...)."
                )
            expected = cursor.sort_fingerprint(spec.sort, spec.query is not None)
            if spec.after_sort != expected:
                raise cursor.InvalidCursor(
                    "This cursor came from a search with another sort."
                )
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

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        """Whether the engine runs this hybrid search itself; otherwise sift
        fuses a text and a vector search (``sift.query.hybrid``)."""
        return False

    def execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        spec = embedding.resolve(index, spec, self.engine_embedded(index))
        if similar.find(spec) is not None and not self.features.has(
            Feature.MORE_LIKE_THIS
        ):
            spec = similar.emulate(self, index, spec)
        if hybrid.find_hybrid(spec) is not None and not self.native_hybrid(index, spec):
            self.require(Feature.HYBRID_SEARCH)
            return hybrid.execute(self, index, spec)
        self.validate(spec, index)
        cache = self._cache_for(spec)
        if cache is None:
            return self._run(index, spec)
        key = cache.key(self.alias, index, spec, cache.generation(self.alias, index))
        cached = cache.store.get(key)
        if cached is not None:
            return replace(cached, from_cache=True)
        results = self._run(index, spec)
        cache.store.set(key, cache.entry(results), cache.timeout_for(spec))
        return results

    async def aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        engine_embedded = self.engine_embedded(index)
        if embedding.needs_embedding(spec, engine_embedded):
            # Embedders may call a model or an API; keep that off the loop.
            spec = await asyncio.to_thread(
                embedding.resolve, index, spec, engine_embedded
            )
        if similar.find(spec) is not None and not self.features.has(
            Feature.MORE_LIKE_THIS
        ):
            spec = await self.run_blocking(lambda: similar.emulate(self, index, spec))
        if hybrid.find_hybrid(spec) is not None and not self.native_hybrid(index, spec):
            self.require(Feature.HYBRID_SEARCH)
            return await hybrid.aexecute(self, index, spec)
        self.validate(spec, index)
        cache = self._cache_for(spec)
        if cache is None:
            return await self._arun(index, spec)
        generation = await cache.ageneration(self.alias, index)
        key = cache.key(self.alias, index, spec, generation)
        cached = await cache.store.aget(key)
        if cached is not None:
            return replace(cached, from_cache=True)
        results = await self._arun(index, spec)
        await cache.store.aset(key, cache.entry(results), cache.timeout_for(spec))
        return results

    def _run[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        return range_selection.execute(lambda one: self._execute(index, one), spec)

    async def _arun[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await range_selection.aexecute(
            lambda one: self._aexecute(index, one), spec
        )

    def invalidate(self, index: type["Index"]) -> None:
        """Drop cached results of ``index``; writes do this themselves."""
        if self.cache is not None:
            self.cache.invalidate(self.alias, index)

    def _written(self, index: type["Index"], result: WriteResult) -> WriteResult:
        """Invalidate after a write, and again once it's visible to searches.

        On refresh-based engines a search between the write and the refresh
        would otherwise cache the old documents under the new generation.
        """
        self.invalidate(index)
        if (
            self.cache is None
            or self.features.write_visibility is WriteVisibility.IMMEDIATE
        ):
            return result
        waiter = result.waiter

        def wait(timeout: float | None) -> None:
            if waiter is not None:
                waiter(timeout)
            self.invalidate(index)

        return replace(result, waiter=wait)

    def setup(self, index: type["Index"]) -> None:
        """Create whatever storage ``index`` needs (tables, mappings, settings).

        Must be idempotent: it runs before every indexing pass.
        """

    def prepare_writes(
        self, index: type["Index"], docs: Iterable["Document"]
    ) -> list["Document"]:
        """Documents as this backend stores them: vector text embedded in
        Python, except where the engine embeds it."""
        return index.embed_documents(list(docs), skip=self.engine_embedded(index))

    def upsert(self, index: type["Index"], docs: Iterable["Document"]) -> WriteResult:
        docs = self.prepare_writes(index, docs)
        result = self._written(index, self._upsert(index, docs))
        target = self.rebuilding(index)
        if target is not None:
            # A rebuild is filling another target; it must see this write too,
            # or the write is lost when the rebuild is swapped in.
            self._upsert_into(target, index, docs).wait()
        return result

    def delete(self, index: type["Index"], ids: Sequence[str]) -> WriteResult:
        ids = list(ids)
        result = self._written(index, self._delete(index, ids))
        target = self.rebuilding(index)
        if target is not None:
            self._delete_from(target, index, ids).wait()
        return result

    def rebuilding(self, index: type["Index"]) -> str | None:
        """Where a running rebuild of ``index`` writes, if one is running.

        Looked up in the backend's own storage, so rebuilds in other
        processes are seen too, at most ``REBUILD_CHECK_INTERVAL`` late.
        """
        name = index._meta.name
        cached = self._rebuild_checks.get(name)
        now = time.monotonic()
        if cached is not None and now - cached[0] < REBUILD_CHECK_INTERVAL:
            return cached[1]
        target = self._find_rebuild(index)
        self._rebuild_checks[name] = (now, target)
        return target

    def note_rebuild(self, index: type["Index"], target: str | None) -> None:
        """Called by rebuilds when they start (``target``) and end (``None``)."""
        self._rebuild_checks[index._meta.name] = (time.monotonic(), target)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        return None

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list["Document"]
    ) -> WriteResult:
        raise NotImplementedError

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        raise NotImplementedError

    def clear(self, index: type["Index"]) -> WriteResult:
        return self._written(index, self._clear(index))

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
        selected = tuple(
            AnyOf(f.field, f.selected)
            for f in spec.facets
            if isinstance(f, TermsFacet) and f.selected and f.field != field
        ) + tuple(
            selection
            for f in spec.facets
            if isinstance(f, RangeFacet) and (selection := f.selection()) is not None
        )
        narrowed = replace(
            spec,
            filters=(*spec.filters, *selected),
            facets=(),
            highlight=(),
            snippets=None,
            sort=(),
            page=1,
            page_size=1,
            after=None,
            after_sort="",
        )
        self.validate(narrowed, index)
        return self._facet_values(index, narrowed, field, prefix, min(size, 100))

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
        """Emulated: the field's ``FACET_SCAN`` most common values among the
        matches, filtered here. Exact unless the field has more values than
        that among the matches; backends override it with a native search."""
        scan = replace(spec, facets=(TermsFacet(field, size=FACET_SCAN),))
        buckets = self.execute(index, scan).facets[field].buckets
        return [b for b in buckets if value_matches(b.value, prefix)][:size]

    def explain(
        self, analyzer: "Analyzer", text: str, *, searching: bool = False
    ) -> list["Stage"]:
        """The tokens ``analyzer`` makes of ``text`` after each of its steps
        (``searching``: as a search is analysed), without an index."""
        self.require(Feature.ANALYZERS)
        return self._explain(analyzer, text, searching)

    def _explain(
        self, analyzer: "Analyzer", text: str, searching: bool
    ) -> list["Stage"]:
        raise NotImplementedError

    def close_snapshot(self, snapshot: cursor.Snapshot) -> None:
        """Release a snapshot before it expires; ``scan()`` does this itself."""

    def analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        """The tokens ``field``'s text analysis makes of ``text`` (``Feature.ANALYZE``).

        For checking why something matches or doesn't: stemming, stopwords,
        tokenizing. Not for production searches.
        """
        self.require(Feature.ANALYZE)
        index.get_field(field)  # unknown fields fail like everywhere else
        return self._analyze(index, field, text)

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        raise NotImplementedError

    def suggest(
        self, index: type["Index"], text: str, fields: Sequence[str]
    ) -> "Suggestion | None":
        """A corrected ``text``, or None; see ``sift.query.spelling``."""
        self.require(Feature.SUGGEST)
        typed = spelling.words(text)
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
        """Store ``index``'s stopwords in the engine (``Feature.STOPWORDS``)."""
        raise NotImplementedError(f"{type(self).__name__} keeps no stopwords itself.")

    def set_synonyms(self, index: type["Index"], rules: Any) -> None:
        """Store ``index``'s synonym rules in the engine (``Feature.SYNONYMS``)."""
        raise NotImplementedError(f"{type(self).__name__} applies no synonyms itself.")

    def start_rebuild(self, index: type["Index"]) -> Rebuild:
        """Begin replacing every document of ``index``; see ``Rebuild``.

        Creates whatever storage the rebuild needs, so callers don't run
        ``setup()`` first.
        """
        rebuild = (
            self._start_rebuild(index)
            if self.features.has(Feature.ATOMIC_REBUILD)
            else DirectRebuild(self, index)
        )
        return InvalidatingRebuild(
            rebuild,
            lambda: self.invalidate(index),
            lambda docs: self.prepare_writes(index, docs),
        )

    def check(self) -> list[Issue]:
        return []

    def close(self) -> None:
        pass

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

    def _upsert(self, index: type["Index"], docs: list["Document"]) -> WriteResult:
        raise NotImplementedError

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        raise NotImplementedError

    def _clear(self, index: type["Index"]) -> WriteResult:
        raise NotImplementedError

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        raise NotImplementedError
