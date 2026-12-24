import datetime as dt
import sys
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from math import gcd
from typing import TYPE_CHECKING, Any, Self

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.steps import arun, run
from python_sift.display.highlight import Snippets
from python_sift.exceptions import FieldError, UnsupportedFeature
from python_sift.query import (
    corrections,
    localize,
    matching,
    picking,
    positions,
    profiles,
)
from python_sift.query import cursor as cursor_tokens
from python_sift.query.facets import Facet, one_per_field, selection_filters
from python_sift.query.hybrid import check_hybrid
from python_sift.query.lookups import Q
from python_sift.query.nodes import (
    And,
    Autocomplete,
    Everything,
    FieldBoost,
    FieldNode,
    Hybrid,
    Match,
    Nearest,
    NearestText,
    Node,
    Not,
    Operator,
    Pinned,
    SimilarTo,
    TextNode,
    UserQuery,
    ValueMatch,
    transform,
    typed_text,
)
from python_sift.query.profiles import MAIN, Profile
from python_sift.query.ranking import (
    AnyBoost,
    Boost,
    ConditionalBoost,
    DistanceBoost,
    ExactBoost,
    ProximityBoost,
    checked_factor,
    checked_weight,
)
from python_sift.query.rewrite import arewrite, rewrite
from python_sift.query.sorting import SCORE, Sort, by_score
from python_sift.results import Bucket, trimmed
from python_sift.schema.fields import Field, GeoPoint, GeoPointField, ListField
from python_sift.schema.objects import Object

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.interpret import Interpretation
    from python_sift.query.spelling import Suggestion
    from python_sift.results import Hit, Results
    from python_sift.schema.index import Index


def stored_names(index: type["Index"], names: Sequence[str]) -> tuple[str, ...]:
    """The stored fields behind ``names``: an object stands for its
    sub-fields; a nested field, or one of its sub-fields, for its elements
    and all their sub-fields (which are derived from the elements)."""
    from python_sift.schema.objects import NestedField

    found: dict[str, None] = {}
    for name in names:
        composite = index._objects.get(name)
        if composite is None:
            parent = index.get_field(name).parent
            composite = parent if isinstance(parent, NestedField) else None
            if composite is None:
                found[name] = None
                continue
        if isinstance(composite, NestedField):
            found[composite.name] = None
        found.update(dict.fromkeys(leaf.name for leaf in composite.leaves.values()))
    return tuple(found)


@dataclass(frozen=True)
class SearchSpec:
    """Everything a backend needs to run a search, as plain data.

    This is the contract between ``Search`` (the user-facing builder) and
    backends, and the part that serializes for URLs and other tools. ``native``
    hooks are code and never serialize.
    """

    query: Node | None = None
    filters: tuple[Node, ...] = ()
    facets: tuple[Facet, ...] = ()
    sort: tuple[Sort, ...] = ()
    highlight: tuple[str, ...] = ()
    boosts: tuple[AnyBoost, ...] = ()
    collapse: str | None = None
    snippets: Snippets | None = None
    page: int = 1
    page_size: int = 20
    after: tuple[Any, ...] | None = None
    """The sort key to continue after (from a cursor), instead of an offset."""
    after_sort: str = ""
    fields: tuple[str, ...] | None = None
    """The document fields to return (``Search.only()``); ``None`` is all."""
    pick_within: tuple[str, ...] = ()
    """Nested fields whose facets' selections hold within one element
    (``Search.pick_within``; see ``python_sift.query.picking``)."""
    dimension_keys: tuple[tuple[str, str], ...] = ()
    """Keys picked per dimension (``Search.for_keys``; see
    ``python_sift.schema.dimensions``): ``(("customer_group", "wholesale"),)``."""
    language: str | None = None
    """The language translated fields are read in (``python_sift.schema.translations``);
    ``None`` is the active one."""
    snapshot: cursor_tokens.Snapshot | None = None
    """Page over a point-in-time view (``Search.snapshot()``)."""
    native: tuple[Callable[[Any], Any], ...] = field(
        default=(), compare=False, repr=False
    )
    cache: bool = field(default=True, compare=False, repr=False)
    rewrite: bool = field(default=True, compare=False, repr=False)
    cache_timeout: float | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class Search[I: "Index"]:
    """An immutable, engine-neutral search over one index.

    Every method returns a new Search; nothing hits a backend until
    ``execute()``. Field references are validated as they are added, so
    mistakes fail where they are written rather than inside a backend.
    """

    index: type[I]
    spec: SearchSpec = SearchSpec()
    alias: str | None = None
    _interpretation: "Interpretation | None" = field(
        default=None, repr=False, compare=False
    )
    """How the typed input became this query and its filters, so that
    ``results.suggest()`` can correct the whole input."""

    def __getstate__(self) -> dict[str, Any]:
        # It refers to every rule of the project's phrase dictionary.
        return {**self.__dict__, "_interpretation": None}

    def query(
        self,
        query: str | Node | None,
        *,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        profile: "Profile | str | None" = None,
        prefix_last: bool = False,
        min_prefix_length: int = 1,
    ) -> Self:
        """Search for ``query``: text, or a query node. Text is read as a
        profile says (``python_sift.query.profiles``): ``profile``, else the index's
        ``main`` one; ``fields`` instead searches just those fields.

        ``prefix_last=True`` matches the last word as the start of a word
        too, for text that is still being typed (``Match.prefix_last``).
        Shorter words than ``min_prefix_length`` still match whole.
        """
        if type(min_prefix_length) is not int or min_prefix_length < 1:
            raise ValueError("min_prefix_length must be a positive integer.")
        if query is None or query == "":
            return self._with(query=None)
        if isinstance(query, str):
            if fields is not None and profile is not None:
                raise TypeError("Give fields= or profile=, not both.")
            chosen = self._profile(profile)
            if fields is not None or chosen is None:
                # No profile of its own: the backend searches the searchable fields.
                query = Match(
                    query, fields=self._boosts(fields), prefix_last=prefix_last
                )
            else:
                query = chosen.node(query, prefix_last=prefix_last)
        elif fields is not None or profile is not None or prefix_last:
            raise TypeError(
                "fields=, profile= and prefix_last= only apply to plain text; give "
                "query nodes their own, e.g. "
                "Match(text, fields=(Index.title.boosted(2),), prefix_last=True)."
            )
        query = self._resolve_autocomplete(query, min_prefix_length)
        self._check_nodes((query,))
        return self._checked(query=query)

    def hybrid(
        self,
        text: str | Node,
        vector: Nearest | NearestText,
        *,
        semantic_ratio: float = 0.5,
    ) -> Self:
        """Rank by text relevance and vector nearness together.

        ``semantic_ratio`` weighs the vector side (0 is text only, 1 vector
        only). Filters apply to both. Engines with hybrid search of their
        own (OpenSearch, Meilisearch, Typesense) run it natively, apart from
        the searches theirs can't take (see "Native hybrid search" in the
        backends reference); elsewhere sift fuses the two rankings with
        reciprocal rank fusion.
        """
        if not 0 <= semantic_ratio <= 1:
            raise ValueError("semantic_ratio is between 0 and 1.")
        text_node = self.query(text).spec.query
        if text_node is None:
            return self.query(vector)
        query = Hybrid(text_node, vector, semantic_ratio)
        self._check_nodes((query,))
        return self._checked(query=query)

    def filter(self, *nodes: Node, **lookups: Any) -> Self:
        new = self._as_nodes(nodes, lookups, "filter")
        return self._with(filters=self.spec.filters + new)

    def exclude(self, *nodes: Node, **lookups: Any) -> Self:
        new = self._as_nodes(nodes, lookups, "exclude")
        node = new[0] if len(new) == 1 else And(new)
        return self._with(filters=self.spec.filters + (Not(node),))

    def facet(self, *facets: Facet) -> Self:
        """Count ``facets`` alongside the hits, one per field: asking again
        for a field's kind of facet replaces it, ranges and stats on one
        field join (``ranges(..., stats=True)``), and other kinds on one
        field raise ``InvalidSearch``."""
        by_field = {facet.field: facet for facet in self.spec.facets}
        for facet in facets:
            self._require_flag(facet.field, "facetable")
            by_field[facet.field] = one_per_field(by_field.get(facet.field), facet)
        return self._with(facets=tuple(by_field.values()))

    def order_by(self, *sorts: Sort) -> Self:
        for sort in sorts:
            if sort.origin is not None:
                if self.index.get_field(sort.field).type_name != "geo_point":
                    raise FieldError(
                        f"{sort.field!r} isn't a geo field to sort by distance."
                    )
                self._require_flag(sort.field, "filterable")
            elif sort.field != SCORE:
                self._require_flag(sort.field, "sortable")
        return self._checked(sort=sorts)

    def collapse(self, field: Field[Any] | None) -> Self:
        """One hit per value of ``field`` (e.g. per product family): the best
        one by the search's order. ``total`` then counts groups; facets still
        count documents. Documents without a value are groups of their own.
        ``None`` turns collapsing off.
        """
        if field is None:
            return self._with(collapse=None)
        self._require_flag(field.name, "facetable")
        if isinstance(field, ListField):
            raise FieldError(f"Collapse by a single-valued field, not {field.name!r}.")
        return self._with(collapse=field.name)

    def boost(
        self,
        field: Field[Any],
        *,
        weight: float = 1.0,
        half_life: dt.timedelta | None = None,
    ) -> Self:
        """Let a number (popularity, sales) or a date (recency) lift the score.

        The score is multiplied by ``1 + weight * ln(1 + value)`` for numbers,
        or ``1 + weight * 0.5 ** (age / half_life)`` for dates; see
        ``python_sift.query.ranking``. Without text, boosts alone order the results.
        """
        kind = field.type_name
        if kind not in ("integer", "float", "decimal", "date", "datetime"):
            raise FieldError(f"Boost by a number or a date, not {field.name!r}.")
        self._require_flag_any(field.name, ("filterable", "sortable"))
        dated = kind in ("date", "datetime")
        if dated != (half_life is not None):
            raise ValueError(
                "Date boosts need half_life=; number boosts don't take one."
            )
        if half_life is not None and half_life <= dt.timedelta(0):
            raise ValueError("half_life must be positive.")
        boost = Boost(
            field.name,
            checked_weight(weight),
            half_life.total_seconds() if half_life is not None else None,
        )
        return self._with(boosts=(*self.spec.boosts, boost))

    def boost_distance(
        self,
        field: GeoPointField[Any],
        origin: GeoPoint,
        *,
        half_life_km: float,
        weight: float = 1.0,
    ) -> Self:
        """Lift nearby matches without excluding distant ones.

        The lift is ``weight`` at ``origin`` and halves every ``half_life_km``
        kilometres. It adds to the lifts from ``boost()``.
        """
        if not isinstance(self.index.get_field(field.name), GeoPointField):
            raise FieldError(
                f"boost_distance() needs a single geo point, not {field.name!r}."
            )
        self._require_flag(field.name, "filterable")
        if not isinstance(origin, GeoPoint):
            raise TypeError("boost_distance() needs a GeoPoint as its origin.")
        if any(
            type(value) not in (int, float, Decimal)
            or (isinstance(value, Decimal) and not value.is_finite())
            or not -bound <= value <= bound
            for value, bound in zip(origin, (90, 180), strict=True)
        ):
            raise ValueError("Give a valid latitude and longitude for the origin.")
        origin = GeoPoint(float(origin.lat), float(origin.lon))
        if (
            type(half_life_km) not in (int, float)
            or not 0 < half_life_km <= sys.float_info.max
        ):
            raise ValueError("half_life_km must be positive and finite.")
        boost = DistanceBoost(
            field.name, origin, float(half_life_km), checked_weight(weight)
        )
        return self._with(boosts=(*self.spec.boosts, boost))

    def boost_if(self, condition: Node, *, factor: float) -> Self:
        """Multiply the score of documents matching ``condition``, a filter,
        by ``factor``: above 1 promotes them, below 1 demotes them. No
        document is left out.

        Factors of several matching conditions multiply, together with
        ``boost()``. Without text every document scores 1 before that. See
        ``python_sift.query.ranking``.
        """
        (node,) = self._as_nodes((condition,), {}, "boost_if")
        if any(
            isinstance(
                n, TextNode | ValueMatch | SimilarTo | Hybrid | Pinned | Everything
            )
            for n in node.walk()
        ):
            raise TypeError("boost_if() takes a filter; put text in query().")
        boost = ConditionalBoost(node, checked_factor(factor))
        return self._with(boosts=(*self.spec.boosts, boost))

    def boost_exact(self, field: Field[Any], *, factor: float = 2.0) -> Self:
        """Multiply scores where a whole keyword equals the typed query.

        Uses the field's normalizer. Without a single input text there's
        nothing to compare and the order stays the same.
        """
        self._require_flag(field.name, "filterable")
        if self.index.get_field(field.name).element.type_name != "keyword":
            raise FieldError(
                f"boost_exact() needs a keyword field, not {field.name!r}."
            )
        boost = ExactBoost(field.name, checked_factor(factor))
        return self._with(boosts=(*self.spec.boosts, boost))

    def boost_proximity(self, field: Field[Any], *, weight: float = 1.0) -> Self:
        """Reward query words occurring close together in their typed order.

        Adjacent words earn the full lift. With n words in between the lift
        is weight / (1 + n). List items are considered separately.
        """
        self._require_flag(field.name, "searchable")
        if self.index.get_field(field.name).element.type_name != "text":
            raise FieldError(
                f"boost_proximity() needs a text field, not {field.name!r}."
            )
        boost = ProximityBoost(field.name, checked_weight(weight))
        return self._with(boosts=(*self.spec.boosts, boost))

    def only(self, *fields: Field[Any] | type[Object] | str) -> Self:
        """Return only these fields of each document, e.g. to leave a long
        ``body`` out of a result list. The others are ``None`` on the hits.

        Takes fields (``ArticleIndex.title``), object and nested fields
        (``ProductIndex.author``) and their sub-fields, or their names.
        Engines that can are asked for less; the others are trimmed after
        the search.
        """
        if not fields:
            raise ValueError("Name at least one field.")
        names = [self._path(item, "only") for item in fields]
        return self._with(fields=stored_names(self.index, names))

    def highlight(
        self,
        *fields: Field[Any],
        snippets: bool | Snippets = False,
    ) -> Self:
        """Mark matches in ``fields``; results carry them in ``hit.highlights``.

        By default each field comes back whole. ``snippets=True`` (or a
        ``Snippets(size=, count=)``) cuts long text to fragments around the
        matches, as search result pages show them.
        """
        names = tuple(field.name for field in fields)
        for name in names:
            self._require_flag(name, "searchable")
        options = Snippets() if snippets is True else snippets or None
        return self._with(highlight=names, snippets=options)

    def page(self, number: int, *, size: int | None = None) -> Self:
        if number < 1:
            raise ValueError("Page numbers start at 1.")
        return self._with(page=number, page_size=size or self.spec.page_size)

    def cache(self, enabled: bool = True, *, timeout: float | None = None) -> Self:
        """Opt this search out of the backend's result cache, or change its timeout."""
        return self._with(cache=enabled, cache_timeout=timeout)

    def after(self, cursor: str | None) -> Self:
        """Continue after the hit a cursor (``results.next_cursor``) points at.

        Keyset pagination: unlike deep page numbers it costs the same at any
        depth. Combine with ``page(1, size=...)``; the sort must be the one
        the cursor came from.
        """
        if not cursor:
            return self._with(after=None, after_sort="")
        key, fingerprint, snapshot = cursor_tokens.decode(cursor)
        if fingerprint == cursor_tokens.sort_fingerprint(
            self.spec.sort, by_score(self.spec)
        ):
            # Checked here too, so callers handling InvalidCursor from
            # after() see bad values at once; execute() checks again.
            cursor_tokens.check_key(
                self.index, self.spec.sort, by_score(self.spec), key
            )
        if snapshot is not None:
            # The cursor came from a snapshot search: keep paging over it.
            return self._checked(after=key, after_sort=fingerprint, snapshot=snapshot)
        return self._checked(after=key, after_sort=fingerprint)

    def snapshot(self, *, keep_alive: int = 60) -> Self:
        """Page over a point-in-time view of the index, so a walk through
        the results isn't disturbed by writes made meanwhile.

        Native on Elasticsearch and OpenSearch (a point in time). Other
        backends retain up to 10,000 hits in the backend instance. Its id
        travels in ``results.next_cursor``; each page keeps it open another
        ``keep_alive`` seconds, after which it expires and the cursor is
        refused (``InvalidCursor``).
        """
        return self._with(snapshot=cursor_tokens.Snapshot(keep_alive))

    def scan(self, *, size: int = 500) -> "Iterator[Hit[I]]":
        """Every hit, a page of ``size`` at a time, for exports and batch jobs.

        Uses cursors where possible, and numbered pages for collapsed and
        vector rankings. Automatically opened snapshots close at the end.
        """
        backend = self.get_backend()
        search = self._scanning(backend, size)
        seen: set[str] = set()
        total = None
        snapshot = None
        failure = None
        try:
            while True:
                results = search.execute()
                snapshot = results.spec.snapshot
                following = search._scan_next(results, seen, total)
                total = results.total
                yield from results.hits
                if following is None:
                    return
                search = following
        except BaseException as error:
            failure = error
            raise
        finally:
            if snapshot is not None:
                run(backend.release_snapshot(snapshot, failure))

    async def ascan(self, *, size: int = 500) -> "AsyncIterator[Hit[I]]":
        backend = self.get_backend()
        search = self._scanning(backend, size)
        seen: set[str] = set()
        total = None
        snapshot = None
        failure = None
        try:
            while True:
                results = await search.aexecute()
                snapshot = results.spec.snapshot
                following = search._scan_next(results, seen, total)
                total = results.total
                for hit in results.hits:
                    yield hit
                if following is None:
                    return
                search = following
        except BaseException as error:
            failure = error
            raise
        finally:
            if snapshot is not None:
                await arun(backend.release_snapshot(snapshot, failure))

    def _numbered_scan(self) -> bool:
        query = self.spec.query
        return self.spec.collapse is not None or (
            query is not None
            and any(
                isinstance(node, Hybrid | Nearest | NearestText)
                for node in query.walk()
            )
        )

    def _scan_next(
        self, results: "Results[I]", seen: set[str], total: int | None
    ) -> Self | None:
        if not self._numbered_scan():
            if results.total_is_exact and results.hits:
                last = positions.position_of(results.hits[-1].sort_key)
                if last is not None and last + 1 == results.total:
                    return None
            return self.after(token) if (token := results.next_cursor) else None
        received = len(seen) + len(results.hits)
        seen.update(hit.id for hit in results)
        if len(seen) != received or (
            results.total_is_exact
            and (
                (total is not None and total != results.total)
                or received > results.total
                or (received < results.total and len(results) < results.page_size)
            )
        ):
            raise UnsupportedFeature(
                "scanning an incomplete or changing ranking",
                backend=results.alias,
                hint="Narrow the search or restart the scan.",
            )
        if results.total_is_exact and received == results.total:
            return None
        if len(results) < results.page_size:
            if self.spec.collapse is not None and self.get_backend().family in {
                "elasticsearch",
                "opensearch",
                "typesense",
            }:
                # The engine estimates group counts; a short page ends the groups.
                return None
            raise UnsupportedFeature(
                "scanning a ranking with an uncertain end", backend=results.alias
            )
        size = self.spec.page_size
        if (
            limit := self.get_backend().features.limits.max_total_hits
        ) and received + size > limit:
            if received >= limit:
                raise UnsupportedFeature(
                    f"scanning beyond {limit} results", backend=results.alias
                )
            # Only the tail needs a smaller batch aligned with both ends.
            size = gcd(received, limit)
        return self._with(
            page=received // size + 1, page_size=size, snapshot=results.spec.snapshot
        )

    def _scanning(self, backend: "BaseBackend", size: int) -> Self:
        if size < 1:
            raise ValueError("scan() size must be positive.")
        plan = picking.plan(self)
        spec = plan.main.spec if plan else self.spec
        # Selections can apply after the nearest k candidates are picked, or
        # after separate word rankings are combined. Keep them at that stage.
        facets = (
            spec.facets
            if spec.native
            else tuple(facet for facet in spec.facets if selection_filters((facet,)))
        )
        search = self._with(
            filters=spec.filters,
            facets=facets,
            pick_within=(),
            highlight=(),
            snippets=None,
            after=None,
            after_sort="",
        )
        limits = backend.features.limits
        size = limits.page_size(min(size, limits.max_total_hits or size))
        search = search.page(1, size=size)
        if search._numbered_scan():
            if limit := limits.max_total_hits:
                search = search.page(1, size=positions.batch_size(size, limit))
            if spec.snapshot and isinstance(spec.query, Hybrid):
                raise UnsupportedFeature(
                    "scanning a hybrid snapshot", backend=backend.alias
                )
            return search
        backend.require(Feature.PAGINATION_CURSOR, hint="scan() pages with cursors.")
        if by_score(self.spec) and not self.spec.sort:
            backend.require(
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                hint="Order the search by fields to scan it on this backend.",
            )
        if (
            backend.features.support(Feature.PAGINATION_SNAPSHOT) is Support.NATIVE
            and self.spec.snapshot is None
            and not any(isinstance(b, ProximityBoost) for b in self.spec.boosts)
        ):
            search = search.snapshot()
        return search

    def using(self, alias: str) -> Self:
        return replace(self, alias=alias)

    def native(self, hook: Callable[[Any], Any]) -> Self:
        """Adjust the backend's compiled request after all common state is applied.

        ``hook`` receives the native request object (whatever the backend
        compiles to) and may mutate it or return a replacement.
        """
        return self._with(native=self.spec.native + (hook,))

    @property
    def backend_alias(self) -> str:
        return self.alias or self.index._meta.backends[0]

    def get_backend(self) -> "BaseBackend":
        from python_sift.backends.base.handler import backends

        return backends[self.backend_alias]

    def similar_to(
        self,
        *ids: str,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        terms: int = 12,
    ) -> Self:
        """Documents like the documents ``ids``, by their text ("more like this").

        Native on Elasticsearch and OpenSearch, emulated elsewhere; see
        ``python_sift.query.similar``. Combine with filters as usual.
        """
        if not ids:
            raise ValueError("Give at least one document id.")
        node = SimilarTo(tuple(str(i) for i in ids), self._boosts(fields), terms)
        return self._with(query=node)

    def suggest(
        self,
        text: str,
        *,
        fields: Sequence[Field[Any]] | None = None,
        verify: bool = False,
    ) -> "Suggestion | None":
        """Spelling suggestion ("did you mean"): ``text`` corrected, or None.

        Each word not in the index becomes its closest indexed word (see
        ``python_sift.query.spelling``), looked up in ``fields`` (default: all
        searchable fields). Use it when a search finds little or nothing.

        ``verify=True`` only gives a correction this search finds something
        for, as ``query(text, fields=fields)`` with its filters and other
        options; words are then looked up in the fields that query reads.
        """
        if verify:
            return run(corrections.verified(self.query(text, fields=fields), text))
        return self.get_backend().suggest(
            self.stored_index(), text, self._suggest_fields(fields)
        )

    async def asuggest(
        self,
        text: str,
        *,
        fields: Sequence[Field[Any]] | None = None,
        verify: bool = False,
    ) -> "Suggestion | None":
        if verify:
            search = self.query(text, fields=fields)
            return await arun(corrections.verified(search, text))
        return await self.get_backend().asuggest(
            self.stored_index(), text, self._suggest_fields(fields)
        )

    def _suggest_fields(self, fields: Sequence[Field[Any]] | None) -> list[str]:
        if fields is None:
            return [boost.field for boost in self.index.searchable_fields()]
        names = [declared.name for declared in fields]
        for name in names:
            self._require_flag(name, "searchable")
        return names

    def facet_values(
        self, field: Field[Any], prefix: str, *, size: int = 10
    ) -> list["Bucket"]:
        """Values of a facetable field with a word starting with ``prefix``,
        counted among this search's matches: for a search box over a long
        facet (brands, tags, authors). The field's own selection is ignored,
        so values stay pickable. May read several pages of value counts.
        """
        self._require_flag(field.name, "facetable")
        return self.get_backend().facet_values(
            self.stored_index(),
            self.rewritten(),
            self._stored(field.name),
            prefix,
            size,
        )

    async def afacet_values(
        self, field: Field[Any], prefix: str, *, size: int = 10
    ) -> list["Bucket"]:
        self._require_flag(field.name, "facetable")
        spec = await self.arewritten()
        return await self.get_backend().afacet_values(
            self.stored_index(), spec, self._stored(field.name), prefix, size
        )

    def _stored(self, name: str) -> str:
        """The stored field a name reads: a translated field's, in this
        search's language."""
        found = localize.localized(
            self.index, self.spec.language, dict(self.spec.dimension_keys)
        )
        return found.names.get(name, name) if found is not None else name

    def partition(self, value: str) -> Self:
        """Read one partition of a partitioned index (``python_sift.schema.partitions``):
        a language, a customer's catalog."""
        return replace(self, index=self.index.in_partition(value))

    def stored_index(self) -> type[I]:
        """The index the backend reads: the search's partition, chosen if
        the search didn't pick one (``python_sift.schema.partitions``)."""
        partitions = self.index._meta.partitions
        if partitions is None or self.index.partition is not None:
            return self.index
        return self.index.in_partition(
            partitions.choose(self.index._meta.name, self.spec.language)
        )

    def for_keys(self, **keys: str) -> Self:
        """Read varying fields (``python_sift.schema.dimensions``) for these keys, e.g.
        ``for_keys(customer_group="wholesale")``: ``price`` reads
        ``price_wholesale``."""
        picked = {**dict(self.spec.dimension_keys), **keys}
        return self._with(dimension_keys=tuple(sorted(picked.items())))

    def language(self, code: str | None) -> Self:
        """Read translated fields (``python_sift.schema.translations``) in ``code``, e.g.
        "nl" or "nl-BE", instead of the active language; one the field
        hasn't falls back to its default."""
        return self._with(language=code)

    def without_rewrites(self) -> Self:
        """Skip registered rewriters (synonyms, curations) for this search."""
        return self._with(rewrite=False)

    def rewritten(self) -> SearchSpec:
        """The spec as the backend will see it, after rewriters."""
        return rewrite(self.stored_index(), self.spec, self.get_backend())

    async def arewritten(self) -> SearchSpec:
        return await arewrite(self.stored_index(), self.spec, self.get_backend())

    def pick_within(self, *fields: type[Object]) -> Self:
        """Facet selections on these nested fields' sub-fields hold within
        one element: "red" and "M" find a red M variant, not a red S next to
        a blue M; see ``python_sift.query.picking``."""
        paths = []
        for nested in fields:
            path = self._path(nested, "pick_within")
            if not (isinstance(nested, type) and nested._nested):
                raise FieldError(
                    f"pick_within() takes nested fields; {path} isn't one."
                )
            paths.append(path)
        return self._with(
            pick_within=tuple(dict.fromkeys((*self.spec.pick_within, *paths)))
        )

    def execute(self) -> "Results[I]":
        plan = picking.plan(self)
        if plan is not None:
            return plan.execute()
        backend = self.get_backend()
        results = backend.execute(self.stored_index(), self.rewritten())
        return self._annotate(results, backend.alias)

    async def aexecute(self) -> "Results[I]":
        plan = picking.plan(self)
        if plan is not None:
            return await plan.aexecute()
        backend = self.get_backend()
        spec = await self.arewritten()
        return self._annotate(
            await backend.aexecute(self.stored_index(), spec), backend.alias
        )

    def _annotate(self, results: "Results[I]", alias: str) -> "Results[I]":
        """Remember the backend, the typed text and the search it was typed
        in, for ``results.suggest()``; name translated fields as declared;
        keep only the fields ``only()`` asked for."""
        results = localize.delocalize(self.index, self.spec, results)
        query = self.spec.query
        while isinstance(query, Pinned):
            query = query.query
        text = typed_text(query)
        # Kept here, on what the caller gets: cached results never hold it.
        search = corrections.remembered(self, results.index, alias) if text else None
        typed = self._interpretation
        if search is not None and typed is not None and typed.text != text:
            # The query was replaced after the input was read.
            search = replace(search, _interpretation=None)
        results = replace(results, alias=alias, query_text=text, _search=search)
        results = matching.annotate(self.spec, results)
        return trimmed(results, self.spec.fields)

    def _profile(self, profile: "Profile | str | None") -> "Profile | None":
        if isinstance(profile, str):
            return self.index.get_profile(profile)
        if profile is not None:
            return profile
        # Not the default made from the searchable fields: without a
        # profile of its own, the backend searches those itself.
        return profiles.declared(self.index, MAIN)

    def _resolve_autocomplete(self, node: Node, minimum: int) -> Node:
        from unicodedata import normalize

        from python_sift.text.words import WORD

        def resolved(found: Node) -> Node:
            if isinstance(found, Autocomplete) and not found.fields:
                found = replace(found, fields=self.index.autocomplete_fields())
            if minimum > 1 and isinstance(found, Autocomplete | Match | UserQuery):
                words = WORD.findall(normalize("NFC", found.text))
                if not words or len(words[-1]) < minimum:
                    if isinstance(found, Autocomplete):
                        return Match(
                            found.text, fields=found.fields, operator=Operator.AND
                        )
                    return replace(found, prefix_last=False)
            return found

        return transform(node, resolved)

    def _path(self, item: object, method: str) -> str:
        """The path an argument names: a field's name, an object or nested
        field's (``ProductIndex.variants``), or a name as given."""
        if isinstance(item, str):
            return item
        if isinstance(item, Field):
            return item.name
        if isinstance(item, type) and issubclass(item, Object) and item._path:
            return item._path
        raise TypeError(
            f"{method}() takes fields of {self.index.__name__} or their names, "
            f"not {item!r}."
        )

    def _with(self, **changes: Any) -> Self:
        return replace(self, spec=replace(self.spec, **changes))

    def _checked(self, **changes: Any) -> Self:
        """``_with(**changes)``, refusing combinations that can't run."""
        search = self._with(**changes)
        check_hybrid(search.spec)
        return search

    def _boosts(
        self, fields: Sequence[Field[Any] | FieldBoost] | None
    ) -> tuple[FieldBoost, ...]:
        boosts = tuple(
            item if isinstance(item, FieldBoost) else FieldBoost(item.name)
            for item in fields or ()
        )
        for boost in boosts:
            self._require_flag(boost.field, "searchable")
        return boosts

    def _as_nodes(
        self, nodes: tuple[Node, ...], lookups: dict[str, Any], method: str
    ) -> tuple[Node, ...]:
        for node in nodes:
            if not isinstance(node, Node):
                raise TypeError(
                    f"{method}() takes query expressions such as `Index.field == value`, "
                    f"got {node!r}. Text fields can't be compared; put text in "
                    "query() or use a KeywordField."
                )
        result = nodes + ((Q(**lookups),) if lookups else ())
        if any(
            isinstance(n, Nearest | NearestText) for root in result for n in root.walk()
        ):
            raise TypeError(
                f"nearest() is a query; pass it to query(), not {method}()."
            )
        self._check_nodes(result)
        return result

    def _check_nodes(self, nodes: tuple[Node, ...]) -> None:
        for root in nodes:
            for node in root.walk():
                if isinstance(node, Nearest | NearestText):
                    if self.index.get_field(node.field).type_name != "vector":
                        raise FieldError(
                            f"{node.field!r} on {self.index._meta.name} isn't a "
                            "VectorField, so it can't be searched by nearness."
                        )
                elif isinstance(node, FieldNode):
                    self._require_flag(node.field, "filterable")
                elif isinstance(node, TextNode):
                    for boost in node.fields:
                        self._require_flag(boost.field, "searchable")

    def _require_flag_any(self, name: str, flags: tuple[str, ...]) -> None:
        declared = self.index.get_field(name)
        if not any(getattr(declared, flag) for flag in flags):
            raise FieldError(
                f"{name!r} on {self.index._meta.name} must be declared "
                f"{' or '.join(f'{flag}=True' for flag in flags)}."
            )

    def _require_flag(self, name: str, flag: str) -> None:
        if not getattr(self.index.get_field(name), flag):
            raise FieldError(
                f"{name!r} is not {flag} on {self.index._meta.name}; "
                f"declare it with {flag}=True."
            )
