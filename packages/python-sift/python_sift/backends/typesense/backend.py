import asyncio
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from itertools import batched
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import quote, urlsplit

import typesense
from typesense.exceptions import (
    ObjectNotFound,
    ObjectUnprocessable,
    RequestMalformed,
)

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.facet_values import TEXT_TYPES, value_matches
from python_sift.backends.base.features import Feature, Features, Limits
from python_sift.backends.base.health import Issue, unreachable
from python_sift.backends.base.loops import PerLoop
from python_sift.backends.base.steps import (
    Exchange,
    Round,
    Steps,
    aconverse,
    converse,
)
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.backends.hosted import apply_hooks, boosts
from python_sift.backends.hosted.facets import NumericFacets
from python_sift.backends.hosted.numbers import facet_value
from python_sift.backends.hosted.text import matched_words
from python_sift.backends.typesense import elements
from python_sift.backends.typesense.compiler import VECTOR_EF, FilterCompiler
from python_sift.backends.typesense.planning import (
    Plan,
    RangeCounting,
    plan,
    sort_by,
    valued,
)
from python_sift.backends.typesense.results import (
    checked,
    matched_tokens,
    parse_results,
)
from python_sift.backends.typesense.schema import (
    engine_embedded,
    schema_fields,
    to_typesense,
)
from python_sift.backends.typesense.values import Json, filterable_id, joined
from python_sift.exceptions import BackendError, ConfigurationError, UnsupportedFeature
from python_sift.query import stopwords, synonyms
from python_sift.query.facets import TermsFacet
from python_sift.query.nodes import (
    Compare,
    Comparison,
    DocumentIds,
    Hybrid,
    NearestText,
    Node,
    Pinned,
    TextNode,
)
from python_sift.query.synonyms import Synonyms
from python_sift.results import Bucket, Results
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

MAX_PAGE_SIZE = 250
MAX_SEARCHES = 50
"""Searches per multi-search request, Typesense's default limit."""
NO_STOPWORDS = "siftnostopwordsplaceholder"
_INVALID_NAME = re.compile(r"[^A-Za-z0-9_.-]")


class TypesenseRebuild(Rebuild):
    """Fill a fresh collection, then point the alias at it.

    A second alias, ``<alias>__rebuilding``, marks the new collection while
    the rebuild runs, so every process's writes reach it too.
    """

    def __init__(self, backend: "TypesenseBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.alias = backend.alias_name(index)
        self.marker = rebuild_marker(self.alias)
        stale = backend.alias_target(self.marker)
        if stale is not None:  # left by an interrupted rebuild
            backend.drop_collection(stale)
        self.target = backend.create_collection(index)
        backend.client.aliases.upsert(self.marker, {"collection_name": self.target})

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.import_documents(self.target, self.index, list(docs))

    def promote(self) -> None:
        backend = self.backend
        previous = backend.alias_target(self.alias)
        backend.client.aliases.upsert(self.alias, {"collection_name": self.target})
        backend.client.aliases[self.marker].delete()
        if previous is not None and previous != self.target:
            backend.drop_collection(previous)

    def abort(self) -> None:
        self.backend.client.aliases[self.marker].delete()
        self.backend.drop_collection(self.target)


def rebuild_marker(alias: str) -> str:
    return f"{alias}__rebuilding"


class TypesenseBackend(BaseBackend):
    family = "typesense"
    query_errors = (RequestMalformed, ObjectUnprocessable)
    field_options = True
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_RELAX,
                Feature.TEXT_SPLIT_JOIN,
                Feature.TEXT_PHRASE,
                Feature.TEXT_FUZZY,
                Feature.TEXT_TYPO_RULES,
                Feature.TEXT_TYPO_PER_SEARCH,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_LANGUAGE,
                Feature.TEXT_STEMMING,
                Feature.RANKING_BOOST,
                Feature.RANKING_BOOST_IF,
                Feature.RANKING_PINNED,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO_DISTANCE,
                Feature.FACET_TERMS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.VECTOR_NEAREST,
                Feature.VECTOR_HYBRID,
                Feature.TEXT_SYNONYMS,
                Feature.TEXT_STOPWORDS,
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_USER_SYNTAX,
            }
        ),
        emulated=frozenset(
            {
                Feature.TEXT_KEYWORD_VALUES,
                Feature.TEXT_ANALYZERS,
                Feature.PAGINATION_CURSOR,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_SEARCH,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.TEXT_SUGGEST,
            }
        ),
        limits=Limits(
            max_page_size=MAX_PAGE_SIZE,
            max_boost_conditions=boosts.MAX_CONDITIONS,
            max_boost_values=1,
        ),
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        nodes = self.options.get("nodes", ["http://localhost:8108"])
        self.nodes: list[str] = [nodes] if isinstance(nodes, str) else list(nodes)
        self.api_key: str = self.options.get("api_key", "")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.collection_settings: Json = dict(
            self.options.get("collection_settings", {})
        )
        self.client_options: Json = dict(self.options.get("client", {}))
        self.model_timeout: float = float(self.options.get("model_timeout", 600))
        self.vector_ef: int = int(self.options.get("vector_ef", VECTOR_EF))
        self._client: typesense.Client | None = None
        self._model_client: typesense.Client | None = None
        self._async_clients: PerLoop[typesense.AsyncClient] = PerLoop(
            lambda: typesense.AsyncClient(
                cast(Any, {**self._client_config(), **self.client_options})
            )
        )

    @property
    def client(self) -> typesense.Client:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = self._new_client()
        return self._client

    @property
    def async_client(self) -> typesense.AsyncClient:
        """The native async client for the running event loop."""
        return self._async_clients.get()

    def client_for(self, index: type["Index"]) -> typesense.Client:
        """The client for writes: a patient one where Typesense embeds, as
        creating the collection downloads the model and imports run it."""
        if not engine_embedded(index):
            return self.client
        if self._model_client is None:
            self._model_client = self._new_client(
                connection_timeout_seconds=self.model_timeout, num_retries=0
            )
        return self._model_client

    def _new_client(self, **overrides: Any) -> typesense.Client:
        config = {**self._client_config(), **self.client_options, **overrides}
        return typesense.Client(cast(Any, config))

    def _client_config(self) -> Json:
        nodes = []
        for url in self.nodes:
            parts = urlsplit(url)
            nodes.append(
                {
                    "host": parts.hostname or "localhost",
                    "port": str(
                        parts.port or (443 if parts.scheme == "https" else 8108)
                    ),
                    "protocol": parts.scheme or "http",
                }
            )
        return {"api_key": self.api_key, "nodes": nodes}

    def alias_name(self, index: type["Index"]) -> str:
        return _INVALID_NAME.sub("_", self.index_prefix + index._meta.name)

    def alias_target(self, alias: str) -> str | None:
        try:
            return self.client.aliases[alias].retrieve()["collection_name"]
        except ObjectNotFound:
            return None

    def synonym_set(self, index: type["Index"]) -> str:
        return f"{self.alias_name(index)}-synonyms"

    def stopword_set(self, index: type["Index"]) -> str:
        return f"{self.alias_name(index)}-stopwords"

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        # Typesense refuses empty sets, and every search names this one, so
        # "no stopwords" is a placeholder no text contains.
        listed = sorted(words) or [NO_STOPWORDS]
        self.client.stopwords.upsert(
            self.stopword_set(index), cast(Any, {"stopwords": listed})
        )

    def set_synonyms(self, index: type["Index"], rules: Synonyms) -> None:
        items = [
            {"id": str(n), "root": term, "synonyms": alternatives}
            for n, (term, alternatives) in enumerate(synonyms.pairs(rules).items())
        ]
        self.client.synonym_sets[self.synonym_set(index)].upsert(
            cast(Any, {"items": items})
        )

    def create_collection(self, index: type["Index"]) -> str:
        name = f"{self.alias_name(index)}__{uuid.uuid4().hex[:8]}"
        self.set_synonyms(index, synonyms.rules.for_index(index))
        self.set_stopwords(index, stopwords.rules.for_index(index))
        schema = {
            "name": name,
            "fields": schema_fields(index),
            "enable_nested_fields": bool(index.nested_fields()),
            "synonym_sets": [self.synonym_set(index)],
            **self.collection_settings,
        }
        self.client_for(index).collections.create(cast(Any, schema))
        return name

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        target = self.alias_target(alias)
        if target is None:
            self.client.aliases.upsert(
                alias, {"collection_name": self.create_collection(index)}
            )
            return
        current = self.client.collections[target].retrieve()
        if index.nested_fields() and not current.get("enable_nested_fields"):
            raise ConfigurationError(
                f"{alias} was created without nested fields; rebuild it "
                "(sift rebuild) to add a NestedField."
            )
        existing = {spec["name"]: spec for spec in current["fields"]}
        updates: list[Json] = []
        for spec in schema_fields(index):
            have = existing.get(spec["name"])
            if (
                have is None
                and spec["name"].startswith(elements.PREFIX)
                and current.get("num_documents")
            ):
                raise ConfigurationError(
                    f"{alias} holds documents stored without what match() needs; "
                    "rebuild it (sift rebuild)."
                )
            if have is None:
                updates.append(spec)
            elif any(have.get(key, False) != value for key, value in spec.items()):
                # Typesense redefines a field in place: drop it, add it anew.
                updates += [{"name": spec["name"], "drop": True}, spec]
        changes: dict[str, Any] = {}
        if updates:
            changes["fields"] = updates
        self.set_synonyms(index, synonyms.rules.for_index(index))
        self.set_stopwords(index, stopwords.rules.for_index(index))
        if self.synonym_set(index) not in (current.get("synonym_sets") or []):
            changes["synonym_sets"] = [self.synonym_set(index)]
        if changes:
            self.client.collections[target].update(cast(Any, changes))

    def import_documents(
        self, collection: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        if not docs:
            return WriteResult(self.alias, 0)
        results = (
            self.client_for(index)
            .collections[collection]
            .documents.import_(
                [to_typesense(index, doc) for doc in docs], {"action": "upsert"}
            )
        )
        failures = [result for result in results if not result.get("success")]
        if failures:
            raise BackendError(
                f"Typesense rejected {len(failures)} of {len(docs)} documents; "
                f"first error: {failures[0].get('error')}"
            )
        return WriteResult(self.alias, len(docs))

    def _live_target(self, index: type["Index"]) -> str:
        return self.alias_name(index)

    def _delete_in(
        self, collection: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        filtered = [doc_id for doc_id in ids if filterable_id(doc_id)]
        documents = self.client.collections[collection].documents
        deleted = 0
        if filtered:
            compiled = FilterCompiler(index, self.alias).compile(
                DocumentIds(tuple(filtered))
            )
            deleted = documents.delete({"filter_by": compiled}).get("num_deleted", 0)
        # Ids an id filter can't express (``*`` would delete every document)
        # are deleted one by one, by their URL.
        for doc_id in ids:
            if filterable_id(doc_id):
                continue
            try:
                documents[quote(doc_id, safe="")].delete()
                deleted += 1
            except ObjectNotFound:
                pass
        return WriteResult(self.alias, deleted)

    def drop_collection(self, name: str) -> None:
        try:
            self.client.collections[name].delete()
        except ObjectNotFound:
            pass

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        return self.alias_target(rebuild_marker(self.alias_name(index)))

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.import_documents(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self._delete_in(target, index, ids)

    def _clear(self, index: type["Index"]) -> WriteResult:
        alias = self.alias_name(index)
        if self.alias_target(alias) is None:
            return WriteResult(self.alias, 0)
        response = self.client.collections[alias].documents.delete({"truncate": True})
        return WriteResult(self.alias, response.get("num_deleted", 0))

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return TypesenseRebuild(self, index)

    def plan(self, index: type["Index"], spec: "SearchSpec") -> Plan:
        result = plan(index, spec, self.alias_name(index), self.alias, self.vector_ef)
        result.main = apply_hooks(spec, result.main)
        for field, query in result.facets.items():
            result.facets[field] = apply_hooks(spec, query)
        if spec.native and result.groups and spec.collapse is not None:
            values = apply_hooks(spec, result.groups[0])
            filters = FilterCompiler(index, self.alias)
            result.groups = [values, valued(filters, spec.collapse, values)]
        if spec.native and any(not isinstance(f, TermsFacet) for f in spec.facets):
            result.common = apply_hooks(spec, result.counting())
            result.narrowed = result.common.pop("filter_by", None)
        return result

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The multi-search request a spec becomes, for search previews."""
        return {"searches": self.plan(index, spec).queries()}

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        return converse(self._search(index, spec), self._multi)

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await aconverse(self._search(index, spec), self._amulti)

    def _engine_steps[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        exchange = self._search(index, spec)
        try:
            searches = next(exchange)
            while True:
                found = yield Round(self, searches, self._multi, self._amulti)
                searches = exchange.send(found)
        except StopIteration as done:
            return done.value

    def _multi(self, searches: list[Json]) -> list[Json]:
        found: list[Json] = []
        for batch in batched(searches, MAX_SEARCHES):
            body = cast(Any, {"searches": list(batch)})
            found += checked(self.client.multi_search.perform(body))
        return found

    async def _amulti(self, searches: list[Json]) -> list[Json]:
        async def perform(batch: tuple[Json, ...]) -> list[Json]:
            body = cast(Any, {"searches": list(batch)})
            return checked(await self.async_client.multi_search.perform(body))

        batches = batched(searches, MAX_SEARCHES)
        found = await asyncio.gather(*map(perform, batches))
        return [response for batch in found for response in batch]

    def _search[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Exchange[list[Json], list[Json], "Results[I]"]:
        """A search as multi-search rounds: the pinned documents it can
        show, the search with its facet searches, then histogram buckets,
        once their bounds are known."""
        requested = spec
        if isinstance(spec.query, Pinned):
            spec = yield from self._shown_pins(index, spec, spec.query)
        search_plan = self.plan(index, spec)
        if requested is not spec and search_plan.facets:
            # A pin hidden by a selection may still count for the facet
            # whose own selection is left out.
            search_plan.facets = self.plan(index, requested).facets
        numeric = NumericFacets(
            index,
            spec,
            RangeCounting(index, search_plan, FilterCompiler(index, self.alias)),
            backend=self.alias,
        )
        queries = search_plan.queries()
        responses = yield [*queries, *numeric.first()]
        expanded_counts = yield from self._selected(
            index, spec, search_plan, responses[: len(queries)]
        )
        buckets = numeric.then(responses[len(queries) :])
        counted = (yield buckets) if buckets else []
        return parse_results(
            index,
            spec,
            search_plan,
            responses[: len(queries)],
            numeric=numeric.finish(counted),
            expanded_counts=expanded_counts,
        )

    def _selected(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        search_plan: Plan,
        responses: Sequence[Json],
    ) -> Exchange[list[Json], list[Json], dict[str, list[Json]]]:
        """Counts of selected values that aren't among the most frequent ones
        a facet lists: a query each, sent together."""
        queries = search_plan.queries()
        filters = FilterCompiler(index, self.alias)
        listed: dict[str, list[Json]] = {}
        asked: list[tuple[str, Any]] = []
        searches: list[Json] = []
        for facet in spec.facets:
            if not isinstance(facet, TermsFacet) or not facet.selected:
                continue
            query = search_plan.facets.get(facet.field, search_plan.main)
            response = responses[queries.index(query)]
            inner = index.get_field(facet.field).element
            counts = next(
                (
                    entry["counts"]
                    for entry in response.get("facet_counts", [])
                    if entry["field_name"] == facet.field
                ),
                [],
            )
            if len(counts) < query["max_facet_values"]:
                continue  # every value is listed
            present = {facet_value(inner, str(count["value"])) for count in counts}
            for value in facet.selected:
                if value in present:
                    continue
                clause = filters.compile(Compare(facet.field, Comparison.EQ, value))
                search = {
                    **query,
                    "filter_by": joined([query.get("filter_by"), clause]),
                    "per_page": 0,
                }
                for name in (
                    "facet_by",
                    "max_facet_values",
                    "group_by",
                    "group_limit",
                    "group_missing_values",
                ):
                    search.pop(name, None)
                listed.setdefault(facet.field, list(counts))
                asked.append((facet.field, inner.to_json(value)))
                searches.append(search)
        found = (yield searches) if searches else []
        for (field, value), response in zip(asked, found, strict=True):
            listed[field].append({"value": str(value), "count": response["found"]})
        return listed

    def keeping(
        self, index: type["Index"], nodes: Sequence[Node]
    ) -> Callable[[Any], Any]:
        compiler = FilterCompiler(index, self.alias)
        clauses: list[str | None] = [compiler.compile(node) for node in nodes]

        def keep(query: Json) -> Json:
            return {**query, "filter_by": joined([query.get("filter_by"), *clauses])}

        return keep

    def can_filter(self, index: type["Index"], node: Node) -> bool:
        try:
            FilterCompiler(index, self.alias).compile(node)
        except UnsupportedFeature:
            return False
        return True

    def check_boosts(
        self, spec: "SearchSpec", index: type["Index"] | None = None
    ) -> None:
        super().check_boosts(spec, index)
        if index is not None and spec.boosts:
            sort_by(index, spec, FilterCompiler(index, self.alias))

    def _shown_pins(
        self, index: type["Index"], spec: "SearchSpec", pinned: Pinned
    ) -> Exchange[list[Json], list[Json], "SearchSpec"]:
        """``spec`` pinning only the documents that exist and pass its
        filters. Typesense keeps a pinned place for an id it doesn't find,
        so the pins after it wouldn't lead; looking them up costs a request."""
        narrowed = self.plan(index, spec).main.get("filter_by")
        filters = FilterCompiler(index, self.alias)
        chunks = [
            pinned.ids[start : start + MAX_PAGE_SIZE]
            for start in range(0, len(pinned.ids), MAX_PAGE_SIZE)
        ]
        lookups = [
            {
                "collection": self.alias_name(index),
                "q": "*",
                "filter_by": joined([narrowed, filters.compile(DocumentIds(chunk))]),
                "per_page": len(chunk),
                "include_fields": "id",
                "highlight_fields": "none",
            }
            for chunk in chunks
        ]
        responses = (yield lookups) if lookups else []
        found = {
            str(hit["document"]["id"])
            for response in responses
            for hit in response.get("hits", [])
        }
        shown = tuple(doc_id for doc_id in pinned.ids if doc_id in found)
        query = replace(pinned, ids=shown) if shown else pinned.query
        return replace(spec, query=query)

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Count whole values before applying word boundaries. ``facet_query``
        tokenizes punctuation and can discard candidates before ranking."""
        inner = index.get_field(field).element
        if spec.native or inner.type_name not in TEXT_TYPES:
            # Hooks edit the main query, which the facet query doesn't send.
            return super()._facet_values(index, spec, field, prefix, size)
        query: Json = {
            **self.plan(index, spec).counting(),
            "facet_by": field,
            "facet_strategy": "exhaustive",
        }
        matching: list[Bucket] = []
        for limit in (1000, 10_000):
            (result,) = self._multi([{**query, "max_facet_values": limit}])
            counts = next(
                (
                    c["counts"]
                    for c in result.get("facet_counts", [])
                    if c["field_name"] == field
                ),
                [],
            )
            ranked = sorted(counts, key=lambda c: (-c["count"], str(c["value"])))
            matching = [
                Bucket(facet_value(inner, str(c["value"])), c["count"])
                for c in ranked
                if value_matches(c["value"], prefix)
            ]
            if len(counts) < limit or (
                len(matching) >= size and matching[size - 1].count > ranked[-1]["count"]
            ):
                return matching[:size]
        return matching[:size]

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Words that typo-tolerant searches for each typed word actually matched
        (Typesense reports them as ``matched_tokens``), counted over the top hits."""
        searchable = {boost.field for boost in index.searchable_fields()}
        query_by = ",".join(name for name in fields if name in searchable)
        searches = [
            {
                "collection": self.alias_name(index),
                "q": word,
                "query_by": query_by,
                "num_typos": 2,
                "typo_tokens_threshold": 100,
                "prefix": "false",
                "highlight_fields": query_by,
                "per_page": 25,
            }
            for word in words
        ]
        return {
            word: matched_words(matched_tokens(hit) for hit in response.get("hits", []))
            for word, response in zip(words, self._multi(searches), strict=True)
        }

    def engine_embedded(self, index: type["Index"]) -> frozenset[str]:
        return engine_embedded(index)

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        # Typesense's hybrid search needs the query text embedded by the
        # engine; with vectors from the application, sift fuses instead.
        query = spec.query
        return (
            isinstance(query, Hybrid)
            and isinstance(query.text, TextNode)
            and isinstance(query.vector, NearestText)
            and query.vector.field in engine_embedded(index)
            and not spec.sort
            and not spec.boosts
            and spec.after is None
        )

    def check(self) -> list[Issue]:
        try:
            self.client.operations.is_healthy()
        except Exception as exc:  # noqa: BLE001 - any failure means unreachable
            return [unreachable(f"Typesense at {', '.join(self.nodes)}", exc)]
        return []

    def close(self) -> None:
        self._client = None
        self._model_client = None
        self._async_clients.clear()

    async def aclose(self) -> None:
        self._client = None
        self._model_client = None
        if client := self._async_clients.pop():
            close = getattr(client.api_call, "aclose", None)
            if close is not None:
                await close()
