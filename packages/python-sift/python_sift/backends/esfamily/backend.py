"""What Elasticsearch and OpenSearch share as backends.

They share their query language (they forked at Elasticsearch 7.10) and
their clients' APIs, so ``ESFamilyBackend`` holds the backend logic, from
mappings to client calls and alias-based rebuilds. Subclasses name their
client classes and differ where the engines do: vector mappings and
queries, points in time, pinning.

Each sift index is an *alias* pointing at a physical index named
``<alias>-<random suffix>``. Rebuilds fill a fresh physical index and move
the alias in one atomic call, which is also how mapping changes are applied:
``setup()`` only adds fields, and refuses incompatible changes with a hint
to rebuild.
"""

import asyncio
import re
import uuid
from collections.abc import Callable, Mapping
from contextvars import copy_context
from dataclasses import replace
from types import ModuleType
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.clients import Clients
from python_sift.backends.base.facet_values import TEXT_TYPES, value_matches
from python_sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    WriteVisibility,
)
from python_sift.backends.base.health import Issue, unreachable, without_credentials
from python_sift.backends.base.lifts import Unfinished
from python_sift.backends.base.steps import Call, Offload, Steps, arun, lockstep, run
from python_sift.backends.base.writes import (
    AliasRebuild,
    Rebuild,
    WriteResult,
    rebuild_marker,
)
from python_sift.backends.esfamily import analysis
from python_sift.backends.esfamily.compiler import (
    FilterCompiler,
    TextCompiler,
    apart,
    build_body,
    may_lack,
    word_prefix_pattern,
)
from python_sift.backends.esfamily.mapping import (
    Json,
    analysis_for,
    autocomplete_names,
    concrete_name,
    mapping_for,
    merge,
    sources,
)
from python_sift.backends.esfamily.results import (
    expired_snapshot,
    joined,
    parse_response,
)
from python_sift.exceptions import (
    ConfigurationError,
    DocumentError,
)
from python_sift.query import typos
from python_sift.query.embedding import find_text
from python_sift.query.facets import FACET_SCAN, TermsFacet
from python_sift.query.sorting import SCORE, by_score
from python_sift.results import Bucket
from python_sift.schema.fields import TextField, VectorField
from python_sift.schema.index import Document
from python_sift.text.analysis import Analyzer, Stage

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

_INVALID_NAME = re.compile(r'[\\/*?"<>| ,#:]')
MAX_ANALYZE_TEXT = 2000
"""Characters an analyzer preview takes."""
MAX_ID_BYTES = 512
"""The longest document id the engines take, in UTF-8 bytes
(``IndexRequest.MAX_DOCUMENT_ID_LENGTH_IN_BYTES``)."""


class Client(Protocol):
    """What sift uses of a sync Elasticsearch or OpenSearch client."""

    @property
    def indices(self) -> Any: ...

    @property
    def search(self) -> Any: ...

    @property
    def delete_by_query(self) -> Any: ...

    @property
    def close(self) -> Any: ...

    @property
    def info(self) -> Any: ...


class AsyncClient(Protocol):
    @property
    def indices(self) -> Any: ...

    @property
    def search(self) -> Any: ...

    @property
    def close(self) -> Any: ...


class ESFamilyRebuild(AliasRebuild["ESFamilyBackend[Any, Any]"]):
    def __init__(
        self, backend: "ESFamilyBackend[Any, Any]", index: type["Index"]
    ) -> None:
        super().__init__(backend, index, backend.alias_name(index))

    def create(self) -> str:
        return self.backend.create_physical_index(self.index)

    def targets(self, alias: str) -> list[str]:
        return self.backend.alias_indices(alias)

    def point(self, alias: str, target: str) -> None:
        self.backend.update_aliases(
            [
                *(
                    {"remove": {"index": name, "alias": alias}}
                    for name in self.backend.alias_indices(alias)
                ),
                {"add": {"index": target, "alias": alias}},
            ]
        )

    def unpoint(self, alias: str, target: str) -> None:
        self.backend.update_aliases([{"remove": {"index": target, "alias": alias}}])

    def drop(self, target: str) -> None:
        self.backend.client.indices.delete(index=target, ignore_unavailable=True)

    def flush(self, target: str) -> None:
        self.backend.client.indices.refresh(index=target)


class ESFamilyBackend[C: Client, A: AsyncClient](BaseBackend):
    """Backend logic shared by Elasticsearch and OpenSearch.

    Subclasses name their clients (``client_class``, ``async_client_class``,
    ``helpers``, ``not_found``, ``bad_request``), the DSL ``Search`` class
    that native hooks receive, their ``text_compiler``, and implement
    ``vector_mapping`` and points in time.

    ``OPTIONS``: ``hosts`` (default ``["http://localhost:9200"]``),
    ``index_prefix``, ``index_settings`` (e.g. ``{"number_of_replicas": 1}``)
    and ``client``: extra keyword arguments for the client (auth, TLS, ...).
    """

    client_class: ClassVar[type[Any]]
    async_client_class: ClassVar[type[Any]]
    helpers: ClassVar[ModuleType]
    """The client package's helpers module (``bulk``, ``async_bulk``)."""
    search_class: ClassVar[type[Any]]
    """The DSL ``Search`` that ``Search.native()`` hooks receive."""
    not_found: ClassVar[type[Exception]]
    bad_request: ClassVar[type[Exception]]
    text_compiler: ClassVar[type[TextCompiler]] = TextCompiler

    node_families = frozenset({"esfamily"})
    field_options = True
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_MINIMUM_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_KEYWORD_VALUES,
                Feature.TEXT_LANGUAGE,
                Feature.TEXT_STEMMING,
                Feature.TEXT_ANALYZERS,
                Feature.INDEXING_NATIVE_VARIANTS,
                Feature.RANKING_PINNED,
                Feature.TEXT_FUZZY,
                Feature.TEXT_TYPO_RULES,
                Feature.TEXT_TYPO_PER_SEARCH,
                Feature.TEXT_TYPO_EXACT_WORDS,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.FILTER_NESTED,
                Feature.SORT_GEO_DISTANCE,
                Feature.RANKING_BOOST,
                Feature.RANKING_BOOST_IF,
                Feature.RANKING_BOOST_SCORE,
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_SUGGEST,
                Feature.TEXT_ANALYZE,
                Feature.TEXT_MORE_LIKE_THIS,
                Feature.FACET_TERMS,
                Feature.FACET_SEARCH,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.PAGINATION_CURSOR,
                Feature.PAGINATION_SNAPSHOT,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.VECTOR_NEAREST,
            }
        ),
        write_visibility=WriteVisibility.REFRESH,
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        hosts = self.options.get("hosts", ["http://localhost:9200"])
        self.hosts: list[str] = [hosts] if isinstance(hosts, str) else list(hosts)
        self.client_options: dict[str, Any] = dict(self.options.get("client", {}))
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.index_settings: Json = dict(self.options.get("index_settings", {}))
        # Engines refuse from + size beyond index.max_result_window (10,000
        # unless raised in index_settings); fail early with a clear error.
        window = self.index_settings.get("max_result_window", 10_000)
        self.features = replace(
            type(self).features, limits=Limits(max_total_hits=int(window))
        )
        self.clients: Clients[C, A] = Clients(
            lambda: self.client_class(self.hosts, **self.client_options),
            lambda: self.async_client_class(self.hosts, **self.client_options),
            close=lambda client: client.close(),
            aclose=lambda client: client.close(),
        )

    @property
    def client(self) -> C:
        """The native client, for anything sift doesn't cover."""
        return self.clients.sync

    def check(self) -> list[Issue]:
        try:
            self.client.info()
        except Exception as exc:  # noqa: BLE001 - any failure means unreachable
            engine = type(self).__name__.removesuffix("Backend")
            hosts = ", ".join(without_credentials(host) for host in self.hosts)
            return [unreachable(f"{engine} at {hosts}", exc)]
        return []

    @property
    def async_client(self) -> A:
        """The native async client of the running event loop."""
        return self.clients.asynchronous

    def close(self) -> None:
        self.clients.close()

    async def aclose(self) -> None:
        await self.clients.aclose()

    def json(self, response: Any) -> Json:
        """A response's JSON body; clients that wrap it unwrap it here."""
        return response

    def vector_mapping(self, field: VectorField, dims: int) -> Json:
        raise NotImplementedError

    def open_snapshot(self, alias: str, keep_alive: str) -> str:
        """Open a point in time over ``alias``; return its id."""
        raise NotImplementedError

    def alias_name(self, index: type["Index"]) -> str:
        name = (self.index_prefix + index._meta.name).lower()
        return _INVALID_NAME.sub("_", name).lstrip("-_+")

    def _live_target(self, index: type["Index"]) -> str:
        return self.alias_name(index)

    def check_document(self, index: type["Index"], doc: Document) -> None:
        size = len(doc.id.encode())
        if size > MAX_ID_BYTES:
            raise DocumentError(
                f"The {index._meta.name} document id {doc.id[:40]!r}... is {size} "
                f"bytes long; {self.family} takes ids of at most {MAX_ID_BYTES} "
                "bytes (UTF-8). Use shorter ids, e.g. a hash of this one."
            )

    def create_physical_index(self, index: type["Index"]) -> str:
        name = f"{self.alias_name(index)}-{uuid.uuid4().hex[:8]}"
        body: Json = {"mappings": self.mapping_for(index)}
        settings = self.settings_for(index)
        if settings:
            body["settings"] = settings
        self.client.indices.create(index=name, body=body)
        return name

    def mapping_for(self, index: type["Index"]) -> Json:
        return mapping_for(index, self.family, self.vector_mapping)

    def sources_for(self, index: type["Index"], docs: list[Document]) -> list[Json]:
        """The documents' ``_source``s."""
        return sources(index, docs)

    def embedding_models(self, index: type["Index"]) -> dict[str, str]:
        """Model ids by vector field, for fields the engine embeds; finding
        them may ask the engine (once), unlike ``engine_embedded()``."""
        return {}

    def settings_for(self, index: type["Index"]) -> Json:
        """Index settings: ``index_settings``, plus what the index's fields need.

        Analysis the fields define with DSL objects is merged in; settings
        written in ``index_settings["analysis"]`` win on conflicts.
        """
        settings = dict(self.index_settings)
        found = analysis_for(index, self.family)
        if found:
            settings["analysis"] = merge(found, settings.get("analysis", {}))
            for spec in found.get("filter", {}).values():
                if (
                    isinstance(spec, dict)
                    and spec.get("type") == "ngram"
                    and "max_gram" in spec
                    and "min_gram" in spec
                ):
                    nested = dict(settings.get("index", {}))
                    settings["max_ngram_diff"] = max(
                        int(settings.get("max_ngram_diff", 1)),
                        int(settings.pop("index.max_ngram_diff", 1)),
                        int(nested.pop("max_ngram_diff", 1)),
                        int(spec["max_gram"]) - int(spec["min_gram"]),
                    )
                    if nested:
                        settings["index"] = nested
                    else:
                        settings.pop("index", None)
        return settings

    def alias_indices(self, alias: str) -> list[str]:
        """Physical indexes behind ``alias``; empty if it doesn't exist."""
        try:
            return list(self.json(self.client.indices.get_alias(name=alias)))
        except self.not_found:
            return []

    async def _aalias_indices(self, alias: str) -> list[str]:
        try:
            found = await self.async_client.indices.get_alias(name=alias)
        except self.not_found:
            return []
        return list(self.json(found))

    def update_aliases(self, actions: list[Json]) -> None:
        self.client.indices.update_aliases(body={"actions": actions})

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        if not self.client.indices.exists_alias(name=alias):
            self.client.indices.put_alias(
                index=self.create_physical_index(index), name=alias
            )
            return
        try:
            self.client.indices.put_mapping(index=alias, body=self.mapping_for(index))
        except self.bad_request as error:
            raise ConfigurationError(
                f"The mapping of {alias!r} can't be changed in place ({error}). "
                "Run `manage.py sift rebuild` to apply it."
            ) from error

    def _bulk_index(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> list[Json]:
        return [
            {"_index": target, "_id": doc.id, "_source": source}
            for doc, source in zip(docs, self.sources_for(index, docs), strict=True)
        ]

    def _bulk_delete(self, target: str, ids: list[str]) -> list[Json]:
        # A longer id can't have been written (check_document), and the
        # engine would refuse to look it up.
        return [
            {"_op_type": "delete", "_index": target, "_id": doc_id}
            for doc_id in ids
            if len(doc_id.encode()) <= MAX_ID_BYTES
        ]

    def _written_to(self, target: str, count: int) -> WriteResult:
        """A write to ``target``, searchable after its next refresh."""
        return WriteResult(
            self.alias,
            count,
            waiter=lambda timeout: self.client.indices.refresh(index=target),
            awaiter=lambda: self.async_client.indices.refresh(index=target),
        )

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        actions = self._bulk_index(target, index, docs)
        self.helpers.bulk(self.client, actions, raise_on_error=True)
        return self._written_to(target, len(docs))

    async def _aupsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        actions = self._bulk_index(target, index, docs)
        await self.helpers.async_bulk(self.async_client, actions, raise_on_error=True)
        return self._written_to(target, len(docs))

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        actions = self._bulk_delete(target, ids)
        deleted, _ = self.helpers.bulk(self.client, actions, raise_on_error=False)
        return self._written_to(target, deleted)

    async def _adelete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        actions = self._bulk_delete(target, ids)
        deleted, _ = await self.helpers.async_bulk(
            self.async_client, actions, raise_on_error=False
        )
        return self._written_to(target, deleted)

    def _clear(self, index: type["Index"]) -> WriteResult:
        response = self.client.delete_by_query(
            index=self.alias_name(index),
            body={"query": {"match_all": {}}},
            conflicts="proceed",
            refresh=True,
            ignore_unavailable=True,
        )
        return WriteResult(self.alias, self.json(response).get("deleted", 0))

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        targets = self.alias_indices(rebuild_marker(self.alias_name(index)))
        return targets[0] if targets else None

    async def _afind_rebuild(self, index: type["Index"]) -> str | None:
        targets = await self._aalias_indices(rebuild_marker(self.alias_name(index)))
        return targets[0] if targets else None

    def _start_rebuild(self, index: type["Index"]) -> Rebuild[Any]:
        return ESFamilyRebuild(self, index)

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        response = self.client.indices.analyze(
            index=self.alias_name(index),
            body={"field": concrete_name(index, field), "text": text},
        )
        return [token["token"] for token in self.json(response)["tokens"]]

    def _explain(self, analyzer: Analyzer, text: str, searching: bool) -> list[Stage]:
        if not searching and any(step.kind == "infixes" for step in analyzer.filters):
            # An indexless _analyze request can't raise max_ngram_diff.
            from python_sift.text.pipeline import stages

            return list(stages(analyzer, text[:MAX_ANALYZE_TEXT], searching))
        request = analysis.explain_request(
            analyzer, text[:MAX_ANALYZE_TEXT], searching=searching
        )
        response = self.json(self.client.indices.analyze(body=request))
        return analysis.stages(analyzer, response, searching=searching)

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Near words from the term suggester, plus how many documents match
        each typed word as is (so indexed words are kept), in one request."""
        text_fields = [
            name for name in fields if isinstance(index.get_field(name), TextField)
        ]
        body: Json = {
            **self._without_hits(),
            "suggest": {
                "text": " ".join(words),
                **{
                    f"f{n}": {
                        "term": {
                            "field": concrete_name(index, name),
                            "suggest_mode": "always",
                            "max_edits": 2,
                            "size": 10,
                        }
                    }
                    for n, name in enumerate(text_fields)
                },
            },
            "aggs": {
                "exact": {
                    "filters": {
                        "filters": {
                            word: {"multi_match": {"query": word, "fields": fields}}
                            for word in words
                        }
                    }
                }
            },
        }
        response = self.search(self.alias_name(index), body)
        self._check_search(response)
        found: dict[str, dict[str, int]] = {word: {} for word in words}
        for entries in (response.get("suggest") or {}).values():
            for entry in entries:
                options = found.setdefault(entry["text"], {})
                for option in entry["options"]:
                    options[option["text"]] = max(
                        options.get(option["text"], 0), option["freq"]
                    )
        exact = response["aggregations"]["exact"]["buckets"]
        for word in words:
            if exact.get(word, {}).get("doc_count"):
                found[word][word] = exact[word]["doc_count"]
        return found

    def compiler(self, index: type["Index"], spec: "SearchSpec") -> TextCompiler:
        """The compiler of the spec's query, with its filters compiled in."""
        filters = FilterCompiler(index)
        return self.text_compiler(
            self.alias,
            index.searchable_fields(),
            autocomplete_names(index),
            [filters.compile(node) for node in spec.filters],
            typos.for_index(index),
        )

    def build_body(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The search request body for a spec, before ``native()`` hooks."""
        return build_body(
            index, spec, self.compiler(index, spec), FilterCompiler(index)
        )

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The final request body: ``build_body`` passed through ``native()`` hooks."""
        body = self.build_body(index, spec)
        if not spec.native:
            return body
        request = self.search_class.from_dict(body)
        for hook in spec.native:
            request = hook(request) or request
        return request.to_dict()

    def search(self, alias: str, body: Json) -> Json:
        return self.json(self.client.search(index=alias, body=body))

    async def asearch(self, alias: str, body: Json) -> Json:
        return self.json(await self.async_client.search(index=alias, body=body))

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        if index.get_field(field).element.type_name not in TEXT_TYPES:
            return super()._facet_values(index, spec, field, prefix, size)
        # The pattern counts any non-ASCII-alphanumeric as a word boundary;
        # value_matches() drops the few extra values that lets through.
        wanted = min(FACET_SCAN, size * 4)
        scan = replace(spec, facets=(TermsFacet(field, size=wanted),))
        body = self.request(index, scan)
        if not spec.native:
            body.update(self._without_hits())
            body.pop("collapse", None)
            body.pop("sort", None)
        name = f"facet_{field}"
        terms = body["aggs"][name]["aggs"]["values"]["terms"]
        alias = self.alias_name(index)

        def fetch() -> Json:
            response = self.search(alias, body)
            self._check_search(response)
            return response["aggregations"][name]

        matching: list[Bucket] = []
        # İ can account for two code points in a lowercased prefix.
        if "i\u0307" not in prefix.lower():
            terms["include"] = word_prefix_pattern(prefix)
        for count in dict.fromkeys((wanted, FACET_SCAN)):
            # Each shard lists as many, so their sums hold for the top ones.
            terms.update(size=count, shard_size=FACET_SCAN)
            values = fetch()["values"]
            matching = [
                Bucket(item["key"], item["doc_count"])
                for item in values["buckets"]
                if value_matches(item["key"], prefix)
            ]
            if len(matching) >= size or not values.get("sum_other_doc_count"):
                break
        return matching[:size]

    def _without_hits(self) -> Json:
        """The options of a request that only needs what it aggregates."""
        if self.family == "opensearch":
            # OpenSearch can report early termination on size-zero queries
            # even with aggregations to collect. Ask for one id instead.
            return {"size": 1, "_source": False, "track_total_hits": True}
        return {"size": 0, "track_total_hits": False}

    def _check_search(self, response: Json) -> None:
        if response.get("timed_out"):
            raise Unfinished(f"{self.alias}: search timed out.")
        if failed := response.get("_shards", {}).get("failed"):
            raise Unfinished(f"{self.alias}: {failed} shards failed during search.")
        if response.get("terminated_early"):
            raise Unfinished(f"{self.alias}: search terminated early.")

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        return run(self._searched(index, spec))

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await arun(self._searched(index, spec))

    def _searched[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        if spec.snapshot is not None:
            return (yield from self._snapshot_searched(index, spec))
        alias = self.alias_name(index)
        if find_text(spec.query):
            # Text the engine embeds needs its model's id, which may be looked
            # up on the engine the first time; keep that off the loop.
            bodies = yield Offload(lambda: self._bodies(index, spec))
        else:
            bodies = self._bodies(index, spec)

        def ask(body: Json) -> Steps[Json]:
            return (
                yield Call(
                    lambda: self.search(alias, body), lambda: self.asearch(alias, body)
                )
            )

        responses = yield from lockstep(map(ask, bodies))
        return self._answer(index, spec, responses)

    def _bodies(self, index: type["Index"], spec: "SearchSpec") -> list[Json]:
        """The requests one search takes: one, but two to collapse by a field
        that documents can lack (``compiler.apart``)."""
        if spec.collapse is None or not may_lack(index, spec.collapse):
            return [self.request(index, spec)]
        whole = replace(spec, page=1, page_size=spec.page * spec.page_size)
        return apart(
            spec.collapse,
            self.request(index, whole),
            self.request(index, replace(whole, collapse=None)),
        )

    def _answer[I: "Index"](
        self, index: type[I], spec: "SearchSpec", responses: list[Json]
    ) -> "Results[I]":
        for response in responses:
            self._check_search(response)
        if len(responses) == 1:
            return parse_response(index, spec, responses[0])
        groups, alone = responses
        return joined(
            spec,
            parse_response(index, replace(spec, facets=()), groups),
            parse_response(index, replace(spec, collapse=None), alone),
        )

    def _snapshot_searched[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        """A search over a point in time: the one in the cursor, or a new one.

        A new one is closed when the search fails, as no cursor reaches the
        caller to close it. One from a cursor stays open for a retry.
        """
        snapshot = spec.snapshot
        assert snapshot is not None
        keep_alive = f"{snapshot.keep_alive}s"
        pit = snapshot.id

        def open_new() -> None:
            # Assigned here rather than from the step's outcome: a cancelled
            # caller gets no outcome, but still has to close what was opened.
            nonlocal pit
            pit = self.open_snapshot(self.alias_name(index), keep_alive)

        try:
            if snapshot.id is None:
                yield self._completing(open_new)
            spec = replace(spec, snapshot=replace(snapshot, id=pit))
            responses = []
            for body in self._bodies(index, spec):
                # A point-in-time search names no index: the point in time does.
                body["pit"] = {"id": pit, "keep_alive": keep_alive}
                response = yield Call(
                    lambda body=body: self._search_snapshot(body),
                    lambda body=body: self._asearch_snapshot(body),
                )
                # The engine may hand out a new id; later requests must use it.
                pit = response.get("pit_id") or pit
                responses.append(response)
            spec = replace(spec, snapshot=replace(snapshot, id=pit))
            results = self._answer(index, spec, responses)
            # Elasticsearch appends an implicit _shard_doc tiebreaker to the
            # sort values; sift_id already makes the order exact, so cursors
            # leave it.
            width = len(spec.sort or ((SCORE,) if by_score(spec) else ())) + 1
            hits = tuple(
                replace(hit, sort_key=tuple(hit.sort_key[:width]))
                if hit.sort_key is not None and len(hit.sort_key) > width
                else hit
                for hit in results.hits
            )
            return replace(results, hits=hits)
        except GeneratorExit:
            # An abandoned coroutine can't wait on anything any more; the
            # point in time expires after keep_alive.
            raise
        except BaseException as error:
            if snapshot.id is None and pit is not None:
                opened = replace(snapshot, id=pit)
                try:
                    yield self._completing(lambda: self.close_snapshot(opened))
                except Exception as failure:  # noqa: BLE001 - the search's error matters
                    error.add_note(f"Closing its snapshot failed too: {failure!r}")
            raise

    def _completing(self, work: Callable[[], None]) -> Call[None]:
        """``work`` as a step that cancellation can't cut short: a cancelled
        async caller waits for it to finish first."""

        async def complete() -> None:
            # A future rather than a task (as ``run_blocking`` would need):
            # asyncio cancels every task when its loop shuts down.
            done = asyncio.get_running_loop().run_in_executor(
                None, copy_context().run, work
            )
            cancelled: asyncio.CancelledError | None = None
            while not done.done():
                try:
                    await asyncio.wait([done])
                except asyncio.CancelledError as error:
                    cancelled = error
            failure = done.exception()
            if cancelled is not None:
                raise cancelled
            if failure is not None:
                raise failure

        return Call(work, complete)

    def _search_snapshot(self, body: Json) -> Json:
        try:
            return self.json(self.client.search(body=body))
        except self.not_found as error:
            raise expired_snapshot() from error

    async def _asearch_snapshot(self, body: Json) -> Json:
        try:
            return self.json(await self.async_client.search(body=body))
        except self.not_found as error:
            raise expired_snapshot() from error
