import re
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx
import meilisearch
from meilisearch.errors import MeilisearchApiError
from meilisearch.models.task import TaskInfo

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.facet_values import TEXT_TYPES, value_matches
from python_sift.backends.base.features import (
    Feature,
    Features,
    Limits,
    WriteVisibility,
)
from python_sift.backends.base.health import Issue, unreachable, without_credentials
from python_sift.backends.base.loops import PerLoop
from python_sift.backends.base.steps import Exchange, aconverse, converse
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.backends.hosted.facets import NumericFacets
from python_sift.backends.hosted.text import matched_words
from python_sift.backends.meilisearch.compiler import FilterCompiler
from python_sift.backends.meilisearch.planning import Plan, RangeCounting, plan
from python_sift.backends.meilisearch.results import matched_texts, parse_results
from python_sift.backends.meilisearch.schema import (
    engine_embedded,
    settings_for,
    to_meili,
    typo_tolerance,
)
from python_sift.backends.meilisearch.values import (
    KEY_FIELD,
    KEY_HINT,
    Json,
    attribute,
    keyable,
)
from python_sift.exceptions import BackendError, DocumentError
from python_sift.query import stopwords, synonyms
from python_sift.query.nodes import DocumentIds, Hybrid, TextNode
from python_sift.query.synonyms import Synonyms
from python_sift.query.typos import Typos
from python_sift.results import Bucket, Results
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

_INVALID_NAME = re.compile(r"[^A-Za-z0-9_-]")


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
        backend.create_index(index, self.target)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.add_documents(self.target, self.index, list(docs))

    def promote(self) -> None:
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
        self.backend.wait(self.backend.client.delete_index(self.target))


def staging_uid(uid: str) -> str:
    return f"{uid}__rebuild"


class MeilisearchBackend(BaseBackend):
    family = "meilisearch"
    field_options = True
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_RELAX,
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
                Feature.FACET_TERMS,
                Feature.FACET_SEARCH,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.VECTOR_NEAREST,
                Feature.VECTOR_HYBRID,
                Feature.TEXT_SYNONYMS,
                Feature.TEXT_STOPWORDS,
                Feature.PAGINATION_CURSOR,
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_USER_SYNTAX,
            }
        ),
        emulated=frozenset(
            {
                Feature.TEXT_MINIMUM_MATCH,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.RANKING_BOOST,
                Feature.RANKING_PINNED,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.TEXT_SUGGEST,
            }
        ),
        write_visibility=WriteVisibility.TASK,
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.url: str = self.options.get("url", "http://localhost:7700")
        self.api_key: str | None = self.options.get("api_key")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.index_settings: Json = dict(self.options.get("index_settings", {}))
        self.max_total_hits = int(self.options.get("max_total_hits", 1000))
        self.max_values_per_facet = int(self.options.get("max_values_per_facet", 100))
        self.task_timeout = float(self.options.get("task_timeout", 30))
        self.features = replace(
            type(self).features, limits=Limits(max_total_hits=self.max_total_hits)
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

    def create_index(self, index: type["Index"], uid: str) -> None:
        if not self.index_exists(uid):
            self.wait(self.client.create_index(uid, {"primaryKey": KEY_FIELD}))
        settings = {
            **settings_for(index, self.ranking_rules()),
            "synonyms": synonyms.pairs(synonyms.rules.for_index(index)),
            "stopWords": sorted(stopwords.rules.for_index(index)),
            "pagination": {"maxTotalHits": self.max_total_hits},
            "faceting": {"maxValuesPerFacet": self.max_values_per_facet},
            **self.index_settings,
        }
        self.wait(self.client.index(uid).update_settings(settings))

    def setup(self, index: type["Index"]) -> None:
        self.create_index(index, self.index_uid(index))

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

    def plan(self, index: type["Index"], spec: "SearchSpec") -> Plan:
        result = plan(index, spec, self.index_uid(index), self.alias)
        for hook in spec.native:
            result.main = hook(dict(result.main)) or result.main
        return result

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The multi-search request a spec becomes, for search previews."""
        return {"queries": self.plan(index, spec).queries()}

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        return converse(self._search(index, spec), self._multi)

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        return await aconverse(self._search(index, spec), self._amulti)

    def _multi(self, queries: list[Json]) -> list[Json]:
        try:
            return self.client.multi_search(queries)["results"]
        except MeilisearchApiError as error:
            raise BackendError(f"Meilisearch: {error.message}") from error

    async def _amulti(self, queries: list[Json]) -> list[Json]:
        response = await self.async_client.post(
            "/multi-search", json={"queries": queries}
        )
        if response.is_error:
            try:
                message = response.json().get("message")
            except ValueError:
                message = None
            raise BackendError(f"Meilisearch: {message or response.text[:500]}")
        return response.json()["results"]

    def _search[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Exchange[list[Json], list[Json], "Results[I]"]:
        """A search as multi-search rounds: pinned documents first, when
        pinning (they shift the page); then the search with its facet
        queries; then histogram buckets, once their bounds are known."""
        search_plan = self.plan(index, spec)
        numeric = NumericFacets(
            index, spec, RangeCounting(index, search_plan), backend=self.alias
        )
        pinned: list[Json] = []
        if search_plan.pinned is not None:
            pinned = yield [search_plan.pinned.fetch, search_plan.pinned.matching]
            search_plan.after_pins(spec, len(pinned[0]["hits"]))
        queries = search_plan.queries()
        responses = yield [*queries, *numeric.first()]
        buckets = numeric.then(responses[len(queries) :])
        counted = (yield buckets) if buckets else []
        return parse_results(
            index,
            spec,
            search_plan,
            responses[: len(queries)],
            pinned=pinned,
            numeric=numeric.finish(counted),
            max_total_hits=self.max_total_hits,
        )

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Meilisearch's facet search, within the search's query and filters.

        Its matching is typo tolerant; values without a word starting with
        ``prefix`` are dropped, so results agree with other backends.
        """
        if spec.native or index.get_field(field).element.type_name not in TEXT_TYPES:
            # Hooks edit the main query, which the facet search doesn't send.
            return super()._facet_values(index, spec, field, prefix, size)
        search_plan = self.plan(index, spec)
        common = search_plan.common
        if "vector" in common or "hybrid" in common:
            return super()._facet_values(index, spec, field, prefix, size)
        params: Json = {
            key: common[key]
            for key in ("q", "matchingStrategy", "attributesToSearchOn")
            if key in common
        }
        params["filter"] = search_plan.narrowed
        params["exhaustiveFacetCount"] = True
        response = self.client.index(self.index_uid(index)).facet_search(
            attribute(index, field), prefix, params
        )
        hits = sorted(
            response["facetHits"], key=lambda hit: (-hit["count"], str(hit["value"]))
        )
        return [
            Bucket(hit["value"], hit["count"])
            for hit in hits
            if value_matches(hit["value"], prefix)
        ][:size]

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

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        # Meilisearch's hybrid search, unless pins (emulated) or a sort or
        # cursor (which hybrid ranking can't follow) are involved.
        return (
            isinstance(spec.query, Hybrid)
            and isinstance(spec.query.text, TextNode)
            and not spec.sort
            and spec.after is None
        )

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
