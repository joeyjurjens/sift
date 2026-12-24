import asyncio
import re
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx
import meilisearch
from meilisearch.errors import MeilisearchApiError
from meilisearch.models.task import TaskInfo

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.facet_values import value_matches
from python_sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    WriteVisibility,
)
from python_sift.backends.base.health import Issue, unreachable, without_credentials
from python_sift.backends.base.lifts import Unfinished, overloaded
from python_sift.backends.base.loops import PerLoop
from python_sift.backends.base.steps import Round, Steps, arun, lockstep, run
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.backends.hosted import apply_hooks, boosts
from python_sift.backends.hosted.facets import NumericFacets
from python_sift.backends.hosted.numbers import facet_value
from python_sift.backends.hosted.text import matched_words
from python_sift.backends.meilisearch.compiler import FilterCompiler
from python_sift.backends.meilisearch.planning import (
    Plan,
    RangeCounting,
    Turns,
    check_covered,
    elements_queries,
    keyset,
    matched_fields,
    merged,
    most_elements,
    plan,
    takes_turns,
    total_of,
    uncovered_query,
    weights,
)
from python_sift.backends.meilisearch.results import (
    MissingSelection,
    matched_texts,
    missing_selections,
    parse_results,
)
from python_sift.backends.meilisearch.schema import (
    engine_embedded,
    matchable,
    ranks_by_field,
    settings_for,
    to_meili,
    typo_tolerance,
    vector_presence,
    vectors_of,
)
from python_sift.backends.meilisearch.values import (
    ALL_FIELD,
    COUNT_PREFIX,
    COVERED_PREFIX,
    ELEMENTS_PREFIX,
    ID_FIELD,
    KEY_FIELD,
    KEY_HINT,
    MAX_ATTRIBUTES,
    Json,
    facet_key,
    keyable,
    narrowed,
)
from python_sift.exceptions import (
    BackendError,
    ConfigurationError,
    DocumentError,
    UnsupportedFeature,
)
from python_sift.query import stopwords, synonyms
from python_sift.query.facets import TermsFacet, selection_filters
from python_sift.query.hybrid import collapsed
from python_sift.query.nodes import (
    Compare,
    Comparison,
    DocumentIds,
    Nearest,
    NearestText,
    Node,
)
from python_sift.query.synonyms import Synonyms
from python_sift.query.typos import Typos
from python_sift.results import Bucket, FacetResult, FacetResults, Hit, Results
from python_sift.schema.hierarchy import HierarchyField
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

_INVALID_NAME = re.compile(r"[^A-Za-z0-9_-]")
_MATCH_ATTRIBUTE = re.compile(
    f"attributes? `({COUNT_PREFIX}|{COVERED_PREFIX}|{ELEMENTS_PREFIX})", re.IGNORECASE
)
"""How Meilisearch names an attribute of ``match()`` it can't filter by."""
REBUILD_TIMEOUT = 12 * 60 * 60
"""Seconds a rebuild waits for each of its writes: Meilisearch takes them in
together, so one can last as long as indexing everything does."""


class MeilisearchRebuild(Rebuild):
    """Fill a staging index, then swap it with the live one in one task.

    The staging index has a fixed name, ``<uid>__rebuild``, so every
    process can see that a rebuild is running and write to it too.
    """

    def __init__(self, backend: "MeilisearchBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.live = backend.index_uid(index)
        self.target = staging_uid(self.live)
        if backend.index_exists(self.target):
            backend.wait(backend.client.delete_index(self.target))  # interrupted
        self.created = backend.create_index(index, self.target)
        """The last task before any document was written."""
        self.staged: list[WriteResult] = []

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        written = self.backend.add_documents(self.target, self.index, list(docs))
        self.staged.append(written)
        return written

    def _finish_writes(self) -> None:
        """Wait for the documents; raise if any write to the staging index
        failed, also one from elsewhere while the rebuild ran."""
        for written in self.staged:
            written.wait(REBUILD_TIMEOUT)
        failed = self.backend.client.get_tasks(
            {
                "indexUids": [self.target],
                "statuses": ["failed", "canceled"],
                "limit": 1,  # the latest
            }
        ).results
        if failed and failed[0].uid > self.created:
            raise BackendError(
                f"Meilisearch task {failed[0].uid} {failed[0].status}: "
                f"{failed[0].error}"
            )

    def promote(self) -> None:
        try:
            self._finish_writes()
        except BackendError:
            # The live index stays; without the staging one, a next rebuild
            # can start and other writes stop following this one.
            self.abort()
            self.backend.note_rebuild(self.index, None)
            raise
        client = self.backend.client
        if self.backend.index_exists(self.live):
            self.backend.wait(
                client.swap_indexes([{"indexes": [self.live, self.target]}])
            )
            self.backend.wait(client.delete_index(self.target))
        else:
            self.backend.wait(
                client.swap_indexes(
                    [{"indexes": [self.target, self.live], "rename": True}]
                )
            )

    def abort(self) -> None:
        if self.backend.index_exists(self.target):
            self.backend.wait(self.backend.client.delete_index(self.target))


def staging_uid(uid: str) -> str:
    return f"{uid}__rebuild"


def _refused(message: str, status: int) -> BackendError:
    if overloaded(status):
        return Unfinished(f"Meilisearch: {message}")
    if "sift_has_vector_" in message:
        message += (
            " Rebuild the index (sift rebuild) for nullable vectors. If you set "
            "filterableAttributes, include each sift_has_vector_<field> attribute."
        )
    elif "sift_tokens_" in message:
        message += (
            " Rebuild the index (sift rebuild) after adding a custom analyzer. "
            "If you set filterableAttributes, include the analyzer's token attribute."
        )
    elif _MATCH_ATTRIBUTE.search(message):
        message += (
            " match() reads attributes sift adds to an index with nested fields: "
            "rebuild the index (sift rebuild), and list them if index_settings "
            "sets filterableAttributes."
        )
    return BackendError(f"Meilisearch: {message}")


def _requests(queries: Sequence[Json]) -> list[Json]:
    """Multi-search takes any number of queries, or one federated search."""
    plain = [query for query in queries if "federation" not in query]
    apart = [query for query in queries if "federation" in query]
    return [*([{"queries": plain}] if plain else []), *apart]


def _answers(queries: Sequence[Json], responses: list[Json]) -> list[Json]:
    """The answer to each of ``queries``, from those to ``_requests()``."""
    plain = any("federation" not in query for query in queries)
    results = iter(responses[0]["results"] if plain else ())
    apart = iter(responses[1:] if plain else responses)
    return [
        merged(query["queries"][0]["indexUid"], next(apart))
        if "federation" in query
        else next(results)
        for query in queries
    ]


def _read[T](setting: Callable[[], T]) -> T:
    try:
        return setting()
    except MeilisearchApiError as error:
        raise _refused(str(error.message), error.status_code) from error


class MeilisearchBackend(BaseBackend):
    family = "meilisearch"
    bucket_identity = staticmethod(facet_key)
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
                Feature.TEXT_TYPO_EXACT_WORDS,
                Feature.TEXT_AUTOCOMPLETE,
                # localizedAttributes: words split per language, not stemmed.
                Feature.TEXT_LANGUAGE,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_GEO_POLYGON,
                Feature.SORT_GEO_DISTANCE,
                Feature.RANKING_BOOST_IF,
                Feature.RANKING_BOOST_SCORE,
                Feature.FACET_TERMS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.VECTOR_NEAREST,
                Feature.TEXT_SYNONYMS,
                Feature.TEXT_STOPWORDS,
                Feature.PAGINATION_CURSOR,
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_USER_SYNTAX,
            }
        ),
        emulated=frozenset(
            {
                Feature.TEXT_KEYWORD_VALUES,
                Feature.TEXT_ANALYZERS,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.RANKING_PINNED,
                Feature.FILTER_NESTED,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_SEARCH,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.TEXT_SUGGEST,
            }
        ),
        write_visibility=WriteVisibility.TASK,
        limits=Limits(max_boost_conditions=boosts.MAX_CONDITIONS),
    )
    feature_hints = {
        Feature.RANKING_BOOST: "Meilisearch ranks by a number or date in every "
        "search of an index, not per search: add it to rankingRules in the "
        "backend's index_settings. boost_if() works, also on a range or distance."
    }

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.url: str = self.options.get("url", "http://localhost:7700")
        self.api_key: str | None = self.options.get("api_key")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.index_settings: Json = dict(self.options.get("index_settings", {}))
        pagination = self.index_settings.get("pagination", {})
        self.max_total_hits = int(
            pagination.get("maxTotalHits", self.options.get("max_total_hits", 1000))
        )
        faceting = self.index_settings.get("faceting", {})
        self.values_listed = int(
            faceting.get(
                "maxValuesPerFacet", self.options.get("max_values_per_facet", 100)
            )
        )
        self.max_values_per_facet = self.values_listed
        self.task_timeout = float(self.options.get("task_timeout", 30))
        self.features = replace(
            type(self).features,
            limits=replace(
                type(self).features.limits, max_total_hits=self.max_total_hits
            ),
        )
        self._client: meilisearch.Client | None = None
        self._async_clients: PerLoop[httpx.AsyncClient] = PerLoop(
            lambda: httpx.AsyncClient(
                base_url=self.url,
                headers=(
                    {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
                ),
                timeout=30,
            )
        )
        self._ranking_rules: list[str] | None = None
        self._counted: set[str] = set()
        self._limits: ContextVar[dict[str, int] | None] = ContextVar(
            "meili_search_limits", default=None
        )

    @property
    def client(self) -> meilisearch.Client:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = meilisearch.Client(self.url, self.api_key)
        return self._client

    @property
    def async_client(self) -> httpx.AsyncClient:
        """An ``httpx.AsyncClient`` on Meilisearch's URL, for the running event
        loop: the native client has no async API, so async searches use the
        HTTP API directly."""
        return self._async_clients.get()

    def index_uid(self, index: type["Index"]) -> str:
        return _INVALID_NAME.sub("_", self.index_prefix + index._meta.name)

    def wait(self, task: TaskInfo, timeout: float | None = None) -> None:
        seconds = self.task_timeout if timeout is None else timeout
        done = self.client.wait_for_task(
            task.task_uid, timeout_in_ms=int(seconds * 1000)
        )
        if done.status != "succeeded":
            raise BackendError(
                f"Meilisearch task {done.uid} {done.status}: {done.error}"
            )

    def index_exists(self, uid: str) -> bool:
        try:
            self.client.get_raw_index(uid)
        except MeilisearchApiError as exc:
            if exc.code == "index_not_found":
                return False
            raise
        return True

    def ranking_rules(self) -> list[str]:
        """The server's default ranking rules; their names changed across versions."""
        if self._ranking_rules is None:
            probe = f"{self.index_prefix}sift_probe_{uuid.uuid4().hex[:8]}"
            self.wait(self.client.create_index(probe, {"primaryKey": KEY_FIELD}))
            try:
                self._ranking_rules = self.client.index(probe).get_ranking_rules()
            finally:
                self.wait(self.client.delete_index(probe))
        return self._ranking_rules

    def create_index(self, index: type["Index"], uid: str) -> int:
        """Create the index if needed and apply its settings; returns the
        number of the task that did."""
        if not self.index_exists(uid):
            self.wait(self.client.create_index(uid, {"primaryKey": KEY_FIELD}))
        settings = {
            **settings_for(index, self.ranking_rules()),
            "synonyms": synonyms.pairs(synonyms.rules.for_index(index)),
            "stopWords": sorted(stopwords.rules.for_index(index)),
            **self.index_settings,
            "pagination": {
                **self.index_settings.get("pagination", {}),
                "maxTotalHits": self.max_total_hits,
            },
            "faceting": {
                "sortFacetValuesBy": {"*": "count"},
                **self.index_settings.get("faceting", {}),
                "maxValuesPerFacet": self.max_values_per_facet,
            },
        }
        filterable = settings["filterableAttributes"]
        if ALL_FIELD not in filterable:
            settings["filterableAttributes"] = [*filterable, ALL_FIELD]
        task = self.client.index(uid).update_settings(settings)
        self.wait(task)
        return task.task_uid

    def setup(self, index: type["Index"]) -> None:
        uid = self.index_uid(index)
        self._check_covered(index, uid)
        self.create_index(index, uid)

    def _check_covered(self, index: type["Index"], uid: str) -> None:
        """Check derived attributes before mixing new and old documents."""
        fields = matchable(index)
        flags = [
            vector_presence(name)
            for name, field in vectors_of(index).items()
            if field.null
        ]
        if not (fields or flags) or not self.index_exists(uid):
            return
        if flags:
            query = {
                "indexUid": uid,
                "q": "",
                "filter": " OR ".join(f"{flag} NOT EXISTS" for flag in flags),
                "page": 1,
                "hitsPerPage": 0,
            }
            try:
                (coverage,) = self._multi([query])
                missing = coverage["totalHits"]
            except BackendError as error:
                if not any(
                    f"attribute `{flag}`" in str(error).lower() for flag in flags
                ):
                    raise
                missing = self.client.index(uid).get_stats().number_of_documents
            if missing:
                raise ConfigurationError(
                    f"{uid} lacks nullable vector flags ({', '.join(flags)}); "
                    "rebuild it (sift rebuild) and include these flags if you set filterableAttributes."
                )
        if not fields:
            return
        try:
            (response,) = self._multi([uncovered_query(uid, fields)])
        except BackendError as error:
            if not _MATCH_ATTRIBUTE.search(str(error)):
                raise
            # Not filterable: set up before there were positions, or settings
            # of the project's own, with which match() fails as loudly.
            if "filterableAttributes" in self.index_settings:
                return
            documents = self.client.index(uid).get_stats().number_of_documents
            response = {"totalHits": documents}
        check_covered(uid, fields, response)

    def _stopwords(self, index: type["Index"]) -> Collection[str]:
        if "stopWords" in self.index_settings:
            return frozenset(self.index_settings["stopWords"] or ())
        return stopwords.rules.for_index(index)

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        self.wait(
            self.client.index(self.index_uid(index)).update_stop_words(sorted(words))
        )

    def set_synonyms(self, index: type["Index"], rules: Synonyms) -> None:
        self.wait(
            self.client.index(self.index_uid(index)).update_synonyms(
                synonyms.pairs(rules)
            )
        )

    def set_typos(self, index: type["Index"], rules: Typos | None) -> None:
        self.wait(
            self.client.index(self.index_uid(index)).update_typo_tolerance(
                # OPTIONS' index_settings win, as they do on setup.
                {
                    **typo_tolerance(rules),
                    **self.index_settings.get("typoTolerance", {}),
                }
            )
        )

    def add_documents(
        self, uid: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        if not docs:
            return WriteResult(self.alias, 0)
        task = self.client.index(uid).add_documents(
            [to_meili(index, doc) for doc in docs], primary_key=KEY_FIELD
        )
        return WriteResult(
            self.alias, len(docs), waiter=lambda timeout: self.wait(task, timeout)
        )

    def check_document(self, index: type["Index"], doc: Document) -> None:
        if not keyable(doc.id):
            raise DocumentError(
                f"The {index._meta.name} document id {doc.id[:40]!r} can't be "
                f"stored: {KEY_HINT}"
            )
        needed = sum(
            len(doc.data.get(path) or ()) * len(fields)
            for path, fields in matchable(index).items()
        )
        if needed > MAX_ATTRIBUTES:
            raise DocumentError(
                f"The {index._meta.name} document {doc.id[:40]!r} has too many "
                f"nested elements: match() needs {needed:,} attributes for them, "
                f"and a Meilisearch index holds {MAX_ATTRIBUTES:,}."
            )

    def _live_target(self, index: type["Index"]) -> str:
        return self.index_uid(index)

    def _delete_in(self, uid: str, index: type["Index"], ids: list[str]) -> WriteResult:
        # An id that makes no key can't have been written (check_document).
        ids = [doc_id for doc_id in ids if keyable(doc_id)]
        if not ids:
            return WriteResult(self.alias, 0)
        # By filter: deleting by id list is deprecated in the client.
        task = self.client.index(uid).delete_documents(
            filter=FilterCompiler(index, self.alias).compile(DocumentIds(tuple(ids)))
        )
        return WriteResult(
            self.alias, len(ids), waiter=lambda timeout: self.wait(task, timeout)
        )

    def _clear(self, index: type["Index"]) -> WriteResult:
        task = self.client.index(self.index_uid(index)).delete_all_documents()
        return WriteResult(
            self.alias, 0, waiter=lambda timeout: self.wait(task, timeout)
        )

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return MeilisearchRebuild(self, index)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        staging = staging_uid(self.index_uid(index))
        return staging if self.index_exists(staging) else None

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.add_documents(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self._delete_in(target, index, ids)

    def plan(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        elements: Mapping[str, int] | None = None,
    ) -> Plan:
        """``elements`` is needed with ``match()`` filters: ``_elements()``."""
        result = plan(
            index,
            spec,
            self.index_uid(index),
            self.alias,
            elements,
            ranks_by_field=ranks_by_field(index, self.index_settings),
            stopwords=self._stopwords(index),
        )
        if spec.native:
            if result.counts is not None:
                result.counts = apply_hooks(spec, result.counts)
            for field, query in result.facets.items():
                result.facets[field] = apply_hooks(spec, query)
            if spec.after is not None and result.cursor_keys:
                main = apply_hooks(spec, {**result.main, "filter": result.narrowed})
                result.main = narrowed(main, keyset(result.cursor_keys, spec.after))
            elif result.pinned is None:
                result.main = apply_hooks(spec, result.main)
            else:
                # Apply the id restrictions last: a hook replacing the filter
                # must neither pin unrelated ids nor return the pins twice.
                pins = result.pinned
                clause = FilterCompiler(index, self.alias).compile(
                    DocumentIds(pins.ids)
                )

                def restricted(query: Json, ids: str) -> Json:
                    changed = apply_hooks(spec, {**query, "filter": result.narrowed})
                    return narrowed(changed, ids)

                result.main = restricted(result.main, f"NOT ({clause})")
                result.pinned = replace(
                    pins,
                    fetch=restricted(pins.fetch, clause),
                    matching=restricted(pins.matching, clause),
                )
        return result

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The multi-search request a spec becomes, for search previews. With
        ``match()`` filters this asks Meilisearch how many elements there are.
        A boosted search is a request of its own, next to those that count."""
        elements = run(self._elements(index, spec))
        main, *others = self.plan(index, spec, elements).sent()
        if "federation" not in main:
            return {"queries": [main, *others]}
        return {**main, "counting": {"queries": others}} if others else main

    def _elements(
        self, index: type["Index"], spec: "SearchSpec"
    ) -> Steps[dict[str, int]]:
        """How many elements the nested fields under ``match()`` have at most."""
        fields = matched_fields(spec)
        if not fields:
            return {}
        uid = self.index_uid(index)
        counts, uncovered = yield self._round(elements_queries(uid, fields))
        check_covered(uid, fields, uncovered)
        return most_elements(fields, counts)

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        return run(self._search(index, spec))

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await arun(self._search(index, spec))

    def _engine_steps[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        return self._search(index, spec)

    def _round(self, queries: list[Json]) -> Round:
        return Round(self, queries, self._multi, self._amulti)

    def _facet_limit(self, index: type["Index"]) -> int:
        live = self.client.index(self.index_uid(index))
        return _read(live.get_faceting_settings).max_values_per_facet

    def keeping(
        self, index: type["Index"], nodes: Sequence[Node]
    ) -> Callable[[Any], Any]:
        compiler = FilterCompiler(index, self.alias)
        clauses = [compiler.compile(node) for node in nodes]

        def keep(query: Json) -> Json:
            for clause in clauses:
                query = narrowed(query, clause)
            return query

        return keep

    def can_filter(self, index: type["Index"], node: Node) -> bool:
        elements = dict.fromkeys(index.nested_fields(), 1)
        try:
            FilterCompiler(index, self.alias, elements).compile(node)
        except UnsupportedFeature:
            return False
        return True

    def check_boosts(
        self, spec: "SearchSpec", index: type["Index"] | None = None
    ) -> None:
        super().check_boosts(spec, index)
        if boosts.ordering(spec) and spec.query is not None:
            for node in spec.query.walk():
                if isinstance(node, Nearest | NearestText):
                    self._require_reach(node.k, "boosting")
        if index is not None and spec.boosts:
            elements = dict.fromkeys(index.nested_fields(), 1)
            filters = FilterCompiler(index, self.alias, elements)
            if weights(filters, spec) and ranks_by_field(index, self.index_settings):
                takes_turns(spec, self.alias)

    def _multi(self, queries: list[Json]) -> list[Json]:
        requests = _requests(queries)
        if len(requests) == 1:
            found = [self._send(requests[0])]
        else:
            with ThreadPoolExecutor(len(requests)) as pool:
                found = list(pool.map(self._send, requests))
        return _answers(queries, found)

    async def _amulti(self, queries: list[Json]) -> list[Json]:
        requests = _requests(queries)
        found = await asyncio.gather(*map(self._asend, requests))
        return _answers(queries, list(found))

    def _send(self, request: Json) -> Json:
        try:
            return self.client.multi_search(**request)
        except MeilisearchApiError as error:
            raise _refused(str(error.message), error.status_code) from error

    async def _asend(self, request: Json) -> Json:
        response = await self.async_client.post("/multi-search", json=request)
        if response.is_error:
            try:
                message = response.json().get("message")
            except ValueError:
                message = None
            raise _refused(message or response.text[:500], response.status_code)
        return response.json()

    def _nearest_facets[I: "Index"](
        self, index: type[I], spec: "SearchSpec", k: int
    ) -> Steps[Results[I]]:
        """Facets and groups of the ``k`` nearest: Meilisearch counts every
        document that could be one. The ``k`` are read, without their fields,
        and the engine counts and returns documents by their ids."""
        from python_sift.query.search import stored_names

        self._require_reach(k, "counting facets over")
        fields = stored_names(index, (spec.collapse,)) if spec.collapse else ()
        ranking = replace(
            spec,
            collapse=None,
            facets=(),
            highlight=(),
            fields=fields,
            page=1,
            page_size=k,
        )
        terms = [f for f in spec.facets if isinstance(f, TermsFacet)]
        separate = [f for f in terms if f.multi and f.selected]
        plain = replace(
            spec,
            query=None,
            sort=(),
            boosts=(),
            collapse=None,
            highlight=(),
            native=(),
            page=1,
        )
        asked = [(None, tuple(f for f in spec.facets if f not in separate))]
        asked += [(facet, (facet,)) for facet in separate]
        rankings = yield from lockstep(
            self._search(
                index,
                replace(
                    ranking,
                    filters=(
                        *spec.filters,
                        *selection_filters(
                            terms, leaving_out=omit.field if omit else None
                        ),
                    ),
                    # Only the order of the hits needs them, not what's counted.
                    boosts=spec.boosts if omit is None else (),
                ),
            )
            for omit, _ in asked
        )
        hits: tuple[Hit[I], ...] = rankings[0].hits
        if spec.collapse:
            hits = tuple(collapsed(self, hits, spec.collapse))
        start = (spec.page - 1) * spec.page_size
        page = hits[start : start + spec.page_size]
        visible = replace(
            plain,
            filters=(DocumentIds(tuple(hit.id for hit in page)),),
            facets=(),
            page_size=max(1, len(page)),
        )
        counting = [
            replace(
                plain,
                filters=(DocumentIds(tuple(hit.id for hit in found)),),
                facets=facets,
                fields=(),
                page_size=1,
            )
            for (_, facets), found in zip(asked, rankings, strict=True)
            if facets
        ]
        documents, *counts = yield from lockstep(
            self._search(index, one) for one in (visible, *counting)
        )
        counted: dict[str, FacetResult] = {}
        for found in counts:
            counted.update(found.facets)
        by_id = {hit.id: hit.doc for hit in documents}
        return replace(
            documents,
            spec=spec,
            # One deleted since the ranking was read is left out.
            hits=tuple(
                replace(hit, doc=by_id[hit.id]) for hit in page if hit.id in by_id
            ),
            total=len(hits),
            total_is_exact=True,
            facets=FacetResults({f.field: counted[f.field] for f in spec.facets}),
        )

    def _search[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        if isinstance(spec.query, Nearest | NearestText):
            if spec.facets or spec.collapse:
                return (yield from self._nearest_facets(index, spec, spec.query.k))
            if boosts.ordering(spec):
                return (yield from self._nearest_boosted(index, spec, spec.query.k))
        return (yield from self._planned(index, spec))

    def _nearest_boosted[I: "Index"](
        self, index: type[I], spec: "SearchSpec", k: int
    ) -> Steps["Results[I]"]:
        """The ``k`` nearest in their boosted order. Which those are doesn't
        depend on the boosts, so they're found first, by id."""
        self._require_reach(k, "boosting")
        plain = replace(
            spec, boosts=(), highlight=(), fields=(), page=1, page_size=max(1, k)
        )
        found = yield from self._planned(index, plain)
        ids = DocumentIds(tuple(hit.id for hit in found))
        ranked = yield from self._planned(
            index, replace(spec, filters=(*spec.filters, ids))
        )
        return replace(ranked, spec=spec, total=len(found))

    def _require_reach(self, k: int, what: str) -> None:
        if k > self.max_total_hits:
            raise UnsupportedFeature(
                f"{what} {k} neighbours",
                backend=self.alias,
                hint=f"Ask for at most max_total_hits ({self.max_total_hits}).",
            )

    def _planned[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Steps["Results[I]"]:
        """A search as multi-search rounds: how many elements ``match()`` has
        to look at; pinned documents, when pinning (they shift the page);
        then the search with its facet queries; then histogram buckets, once
        their bounds are known."""
        elements = yield from self._elements(index, spec)
        search_plan = self.plan(index, spec, elements)
        ranges = RangeCounting(
            index, search_plan, FilterCompiler(index, self.alias, elements)
        )
        numeric = NumericFacets(index, spec, ranges, backend=self.alias)
        pinned: list[Json] = []
        if search_plan.pinned is not None:
            pinned = yield self._round(
                [search_plan.pinned.fetch, search_plan.pinned.matching]
            )
            # A clipped lookup returns pins in engine order. Reordering
            # those hits can't recover a missing pin from the front.
            ids = search_plan.pinned.ids
            fetched = pinned[0]["hits"]
            shown = {str(raw[ID_FIELD]) for raw in fetched}
            if (
                len(shown) != len(fetched)
                or not shown.issubset(ids)
                or len(shown) != pinned[0]["totalHits"]
                or len(ids) >= self.max_total_hits
            ):
                raise UnsupportedFeature(
                    "ordering an incomplete set of pinned documents",
                    backend=self.alias,
                    hint="Pin fewer documents or increase max_total_hits and run sift setup.",
                )
            search_plan.after_pins(spec, len(shown))
        turns = (
            Turns(search_plan.main, search_plan.weights)
            if search_plan.in_turn
            else None
        )
        queries = search_plan.sent()
        if spec.native:
            ranges.source = apply_hooks(spec, ranges.source)
        responses = yield self._round([*queries, *numeric.first()])
        if turns is not None:
            asked = len(turns.weights)
            later = turns.then(responses[:asked])
            found = (yield self._round(later)) if later else []
            responses = [turns.finish(found), *responses[asked:]]
            queries = search_plan.queries()
        missing = missing_selections(
            index, spec, search_plan, responses, self.values_listed
        )
        selected_counts = {}
        if missing:
            selected_counts = yield from self._selected(index, missing, elements)
        facet_limit = None
        if any(
            isinstance(index.get_field(f.field), HierarchyField) for f in spec.facets
        ):
            facet_limit = yield self.blocking(lambda: self._facet_limit(index))
        buckets = numeric.then(responses[len(queries) :])
        counted = (yield self._round(buckets)) if buckets else []
        results = parse_results(
            index,
            spec,
            search_plan,
            responses[: len(queries)],
            pinned=pinned,
            selected_counts=selected_counts,
            facet_limit=facet_limit,
            numeric=numeric.finish(counted),
            max_total_hits=self.max_total_hits,
        )
        if (
            spec.collapse is None
            and results.total_is_exact
            and results.total >= self.max_total_hits
        ):
            exact = yield from self._all_counted(index)
            return replace(results, total_is_exact=exact)
        return results

    def _all_counted(self, index: type["Index"]) -> Steps[bool]:
        """Whether every document has ``sift_all``, which exact totals past
        the limit go by. Every write since adds it, so once is enough."""
        uid = self.index_uid(index)
        if uid not in self._counted:
            missing = {
                "indexUid": uid,
                "q": "",
                "filter": f"{ALL_FIELD} NOT EXISTS",
                "page": 1,
                "hitsPerPage": 0,
            }
            (found,) = yield self._round([missing])
            if found["totalHits"]:
                return False
            self._counted.add(uid)
        return True

    def _selected(
        self,
        index: type["Index"],
        missing: list[MissingSelection],
        elements: Mapping[str, int],
    ) -> Steps[dict[str, dict[str, int]]]:
        """Counts of selected values that aren't among the most frequent ones
        Meilisearch lists: a query each, sent together."""
        filters = FilterCompiler(index, self.alias, elements)
        asked = [(item, value) for item in missing for value in item.missing]
        queries = [
            {
                **narrowed(
                    item.source,
                    filters.compile(Compare(item.field, Comparison.EQ, value)),
                ),
                "facets": [ALL_FIELD],
                "page": 1,
                "hitsPerPage": 0,
            }
            for item, value in asked
        ]
        for query in queries:
            query.pop("offset", None)
            query.pop("limit", None)
        found = yield self._round(queries)
        counts = {item.field: dict(item.counts) for item in missing}
        for (item, value), response in zip(asked, found, strict=True):
            if total := total_of(response):
                inner = index.get_field(item.field).element
                counts[item.field][str(inner.to_json(value))] = total
        return counts

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """The matches among the most frequent values, by any of their words,
        and the engine's own search of all values, by their start."""
        plain = replace(spec, collapse=None)
        most = TermsFacet(field, size=self.values_listed)
        listed = self.execute(index, replace(plain, facets=(most,))).facets[field]
        found = {facet_key(b.value): b for b in listed.buckets}
        inner = index.get_field(field).element
        if len(listed.buckets) >= self.values_listed and not spec.native:
            search_plan = self.plan(index, plain, run(self._elements(index, plain)))
            query = {
                key: value
                for key, value in search_plan.counting().items()
                if key in {"q", "filter", "matchingStrategy", "attributesToSearchOn"}
            }
            live = self.client.index(self.index_uid(index))
            answer = _read(lambda: live.facet_search(field, prefix, query))
            for item in answer["facetHits"]:
                bucket = Bucket(facet_value(inner, item["value"]), item["count"])
                found.setdefault(facet_key(bucket.value), bucket)
        buckets = [b for b in found.values() if value_matches(b.value, prefix)]
        buckets.sort(key=lambda b: (-b.count, str(b.value)))
        return buckets[:size]

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Words that typo-tolerant searches for each typed word actually matched.

        Meilisearch has no suggestion API, but it reports where each hit
        matched (``_matchesPosition``); those words, counted over the top
        hits, are the candidates.
        """
        uid = self.index_uid(index)
        queries = [
            {
                "indexUid": uid,
                # A trailing space: no prefix matching, only whole words and typos.
                "q": f"{word} ",
                "attributesToSearchOn": fields,
                "attributesToRetrieve": fields,
                "showMatchesPosition": True,
                "limit": 25,
            }
            for word in words
        ]
        return {
            word: matched_words(matched_texts(hit) for hit in response["hits"])
            for word, response in zip(words, self._multi(queries), strict=True)
        }

    def engine_embedded(self, index: type["Index"]) -> frozenset[str]:
        return engine_embedded(index)

    def check(self) -> list[Issue]:
        try:
            self.client.health()
        except Exception as exc:  # noqa: BLE001 - any failure means unreachable
            return [unreachable(f"Meilisearch at {without_credentials(self.url)}", exc)]
        return []

    def close(self) -> None:
        self._client = None
        # The async client belongs to its event loop; let the next one bind anew.
        self._async_clients.clear()

    async def aclose(self) -> None:
        self._client = None
        if client := self._async_clients.pop():
            await client.aclose()
