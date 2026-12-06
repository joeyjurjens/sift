import asyncio
import datetime as dt
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Self

from sift.backends.base.features import Feature
from sift.backends.base.highlight import Snippets
from sift.exceptions import FieldError
from sift.query import cursor as cursor_tokens
from sift.query import matching, picking
from sift.query.facets import Facet
from sift.query.hybrid import check_hybrid
from sift.query.lookups import Q
from sift.query.nodes import (
    And,
    Autocomplete,
    FieldBoost,
    FieldNode,
    Hybrid,
    Match,
    Nearest,
    NearestText,
    Node,
    Not,
    Pinned,
    SimilarTo,
    TextNode,
    transform,
)
from sift.query.profiles import MAIN, Profile
from sift.query.ranking import Boost
from sift.query.rewrite import resolvers, rewrite, rewriters
from sift.query.sorting import SCORE, Sort, by_score
from sift.results import Bucket
from sift.schema import translations
from sift.schema.fields import Field, ListField
from sift.schema.objects import Object

if TYPE_CHECKING:
    from sift.backends.base.base import BaseBackend
    from sift.query.spelling import Suggestion
    from sift.results import Hit, Results
    from sift.schema.index import Index


def stored_names(index: type["Index"], names: Sequence[str]) -> tuple[str, ...]:
    """The stored fields behind ``names``: an object stands for its
    sub-fields; a nested field, or one of its sub-fields, for its elements
    and all their sub-fields (which are derived from the elements)."""
    from sift.schema.objects import NestedField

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


def trimmed[I: "Index"](
    results: "Results[I]", fields: tuple[str, ...] | None
) -> "Results[I]":
    """``results`` with only ``fields`` left in each document."""
    if fields is None:
        return results
    hits = tuple(
        replace(
            hit,
            doc=type(hit.doc)(
                {name: hit.doc._data.get(name) for name in fields}, id=hit.id
            ),
        )
        for hit in results.hits
    )
    return replace(results, hits=hits)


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
    boosts: tuple[Boost, ...] = ()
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
    (``Search.pick_within``; see ``sift.query.picking``)."""
    dimension_keys: tuple[tuple[str, str], ...] = ()
    """Keys picked per dimension (``Search.for_keys``; see
    ``sift.schema.dimensions``): ``(("customer_group", "wholesale"),)``."""
    language: str | None = None
    """The language translated fields are read in (``sift.schema.translations``);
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

    def query(
        self,
        query: str | Node | None,
        *,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        profile: "Profile | str | None" = None,
    ) -> Self:
        """Search for ``query``: text, or a query node. Text is read as a
        profile says (``sift.query.profiles``): ``profile``, else the index's
        ``main`` one; ``fields`` instead searches just those fields."""
        if query is None or query == "":
            return self._with(query=None)
        if isinstance(query, str):
            if fields is not None and profile is not None:
                raise TypeError("Give fields= or profile=, not both.")
            chosen = self._profile(profile)
            if fields is not None or chosen is None:
                # No profile of its own: the backend searches the searchable fields.
                query = Match(query, fields=self._boosts(fields))
            else:
                query = chosen.node(query)
        elif fields is not None or profile is not None:
            raise TypeError(
                "fields= only applies to plain text; give query nodes their own "
                "fields, e.g. Phrase(text, fields=(Index.title.boosted(2),))."
            )
        query = self._resolve_autocomplete(query)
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
        own (Meilisearch, Typesense) run it natively; elsewhere sift fuses
        the two rankings with reciprocal rank fusion.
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
        by_field = {facet.field: facet for facet in self.spec.facets}
        for facet in facets:
            self._require_flag(facet.field, "facetable")
            by_field[facet.field] = facet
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
        ``sift.query.ranking``. Without text, boosts alone order the results.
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
        boost = Boost(
            field.name,
            weight,
            half_life.total_seconds() if half_life is not None else None,
        )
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

    def page(self, number: int, size: int | None = None) -> Self:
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

        Native on Elasticsearch and OpenSearch (a point in time). Its id
        travels in ``results.next_cursor``; each page keeps it open another
        ``keep_alive`` seconds, after which it expires and the cursor is
        refused (``InvalidCursor``).
        """
        return self._with(snapshot=cursor_tokens.Snapshot(keep_alive))

    def scan(self, *, size: int = 500) -> "Iterator[Hit[I]]":
        """Every hit, a page of ``size`` at a time, for exports and batch jobs.

        Pages with cursors (``Feature.CURSOR_PAGINATION``), over a snapshot
        where the backend has one, which is closed at the end. Facets and
        highlights are left out.
        """
        backend = self.get_backend()
        search = self._scanning(backend, size)
        snapshot = None
        try:
            while True:
                results = search.execute()
                snapshot = results.spec.snapshot
                yield from results.hits
                following = results.next_cursor
                if following is None:
                    return
                search = search.after(following)
        finally:
            if snapshot is not None:
                backend.close_snapshot(snapshot)

    async def ascan(self, *, size: int = 500) -> "AsyncIterator[Hit[I]]":
        backend = self.get_backend()
        search = self._scanning(backend, size)
        snapshot = None
        try:
            while True:
                results = await search.aexecute()
                snapshot = results.spec.snapshot
                for hit in results.hits:
                    yield hit
                following = results.next_cursor
                if following is None:
                    return
                search = search.after(following)
        finally:
            if snapshot is not None:
                await asyncio.to_thread(backend.close_snapshot, snapshot)

    def _scanning(self, backend: "BaseBackend", size: int) -> Self:
        backend.require(Feature.CURSOR_PAGINATION, hint="scan() pages with cursors.")
        # Ticked facet values narrow the hits; without the facets, they
        # become filters.
        search = self._with(
            filters=(*self.spec.filters, *picking.selection_filters(self.spec)),
            facets=(),
            pick_within=(),
            highlight=(),
            snippets=None,
            after=None,
        )
        search = search.page(1, size=size)
        if by_score(self.spec) and not self.spec.sort:
            backend.require(
                Feature.CURSOR_BY_RELEVANCE,
                hint="Order the search by fields to scan it on this backend.",
            )
        if backend.features.has(Feature.SNAPSHOT) and self.spec.snapshot is None:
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
        from sift.backends.base.handler import backends

        return backends[self.backend_alias]

    def similar_to(
        self,
        *ids: str,
        fields: Sequence[Field[Any] | FieldBoost] | None = None,
        terms: int = 12,
    ) -> Self:
        """Documents like the documents ``ids``, by their text ("more like this").

        Native on Elasticsearch and OpenSearch, emulated elsewhere; see
        ``sift.query.similar``. Combine with filters as usual.
        """
        if not ids:
            raise ValueError("Give at least one document id.")
        node = SimilarTo(tuple(str(i) for i in ids), self._boosts(fields), terms)
        return self._with(query=node)

    def suggest(
        self, text: str, *, fields: Sequence[Field[Any]] | None = None
    ) -> "Suggestion | None":
        """Spelling suggestion ("did you mean"): ``text`` corrected, or None.

        Each word not in the index becomes its closest indexed word (see
        ``sift.query.spelling``), looked up in ``fields`` (default: all
        searchable fields). Use it when a search finds little or nothing.
        """
        return self.get_backend().suggest(
            self.stored_index(), text, self._suggest_fields(fields)
        )

    async def asuggest(
        self, text: str, *, fields: Sequence[Field[Any]] | None = None
    ) -> "Suggestion | None":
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
        so values stay pickable. One request.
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
        spec = await self._arewritten()
        return await self.get_backend().afacet_values(
            self.stored_index(), spec, self._stored(field.name), prefix, size
        )

    def _stored(self, name: str) -> str:
        """The stored field a name reads: a translated field's, in this
        search's language."""
        found = translations.localized(
            self.index, self.spec.language, dict(self.spec.dimension_keys)
        )
        return found.names.get(name, name) if found is not None else name

    def partition(self, value: str) -> Self:
        """Read one partition of a partitioned index (``sift.schema.partitions``):
        a language, a customer's catalog."""
        return replace(self, index=self.index.in_partition(value))

    def stored_index(self) -> type[I]:
        """The index the backend reads: the search's partition, chosen if
        the search didn't pick one (``sift.schema.partitions``)."""
        partitions = self.index._meta.partitions
        if partitions is None or self.index.partition is not None:
            return self.index
        return self.index.in_partition(
            partitions.choose(self.index._meta.name, self.spec.language)
        )

    def for_keys(self, **keys: str) -> Self:
        """Read varying fields (``sift.schema.dimensions``) for these keys, e.g.
        ``for_keys(customer_group="wholesale")``: ``price`` reads
        ``price_wholesale``."""
        picked = {**dict(self.spec.dimension_keys), **keys}
        return self._with(dimension_keys=tuple(sorted(picked.items())))

    def language(self, code: str | None) -> Self:
        """Read translated fields (``sift.translated``) in ``code``, e.g.
        "nl" or "nl-BE", instead of the active language; one the field
        hasn't falls back to its default."""
        return self._with(language=code)

    def without_rewrites(self) -> Self:
        """Skip registered rewriters (synonyms, curations) for this search."""
        return self._with(rewrite=False)

    def rewritten(self) -> SearchSpec:
        """The spec as the backend will see it, after rewriters."""
        return rewrite(self.stored_index(), self.spec, self.get_backend())

    async def _arewritten(self) -> SearchSpec:
        # Rewriters and resolvers may read from a database; keep that off
        # the event loop.
        if rewriters or resolvers:
            return await asyncio.to_thread(self.rewritten)
        return self.rewritten()

    def pick_within(self, *fields: type[Object]) -> Self:
        """Facet selections on these nested fields' sub-fields hold within
        one element: "red" and "M" find a red M variant, not a red S next to
        a blue M; see ``sift.query.picking``."""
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
        split = picking.plan(self)
        if split is not None:
            main, counts = split
            return picking.merge(
                main.execute(),
                [(facet, others, count.execute()) for facet, count, others in counts],
            )
        backend = self.get_backend()
        results = backend.execute(self.stored_index(), self.rewritten())
        return self._annotate(results, backend.alias)

    async def aexecute(self) -> "Results[I]":
        split = picking.plan(self)
        if split is not None:
            main, counts = split
            found = await asyncio.gather(
                main.aexecute(), *(count.aexecute() for _f, count, _o in counts)
            )
            return picking.merge(
                found[0],
                [
                    (facet, others, result)
                    for (facet, _c, others), result in zip(
                        counts, found[1:], strict=True
                    )
                ],
            )
        spec = await self._arewritten()
        backend = self.get_backend()
        return self._annotate(
            await backend.aexecute(self.stored_index(), spec), backend.alias
        )

    def _annotate(self, results: "Results[I]", alias: str) -> "Results[I]":
        """Remember the backend and the typed text, for ``results.suggest()``;
        name translated fields as declared; keep only the fields ``only()``
        asked for."""
        results = translations.delocalize(self.index, self.spec, results)
        query = self.spec.query
        while isinstance(query, Pinned):
            query = query.query
        typed = query.text if isinstance(query, TextNode) else None
        results = replace(results, alias=alias, query_text=typed)
        results = matching.annotate(self.spec, results)
        return trimmed(results, self.spec.fields)

    def _profile(self, profile: "Profile | str | None") -> "Profile | None":
        if isinstance(profile, str):
            return self.index.get_profile(profile)
        if profile is not None:
            return profile
        # Not the default made from the searchable fields: without a
        # profile of its own, the backend searches those itself.
        return self.index._declared_profile(MAIN)

    def _resolve_autocomplete(self, node: Node) -> Node:
        """Give ``Autocomplete`` nodes without fields the index's autocomplete fields."""

        def resolved(found: Node) -> Node:
            if isinstance(found, Autocomplete) and not found.fields:
                return replace(found, fields=self.index.autocomplete_fields())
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
