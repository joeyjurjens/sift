import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx
import meilisearch
from meilisearch.errors import MeilisearchApiError
from meilisearch.models.task import TaskInfo

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.facet_values import count_values, value_matches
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
from python_sift.backends.hosted.numbers import facet_value
from python_sift.backends.hosted.text import matched_words
from python_sift.backends.meilisearch.compiler import FilterCompiler
from python_sift.backends.meilisearch.planning import (
    Plan,
    RangeCounting,
    check_covered,
    elements_queries,
    matched_fields,
    most_elements,
    plan,
    uncovered_query,
)
from python_sift.backends.meilisearch.results import hit, matched_texts, parse_results
from python_sift.backends.meilisearch.schema import (
    engine_embedded,
    matchable,
    settings_for,
    to_meili,
    typo_tolerance,
)
from python_sift.backends.meilisearch.values import (
    COUNT_PREFIX,
    COVERED_PREFIX,
    ELEMENTS_PREFIX,
    ID_FIELD,
    KEY_FIELD,
    KEY_HINT,
    MAX_ATTRIBUTES,
    Json,
    all_of,
    keyable,
)
from python_sift.exceptions import BackendError, DocumentError, UnsupportedFeature
from python_sift.query import stopwords, synonyms
from python_sift.query.facets import TermsFacet
from python_sift.query.nodes import AnyOf, DocumentIds, Hybrid, TextNode
from python_sift.query.synonyms import Synonyms
from python_sift.query.typos import Typos
from python_sift.results import Bucket, FacetResults, Results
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
MAX_COUNTED_DOCUMENTS = 10_000
"""The most documents read to count a facet with more values than Meilisearch
returns."""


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


def _refused(message: str) -> BackendError:
    if "sift_tokens_" in message:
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


def _read[T](setting: Callable[[], T]) -> T:
    try:
        return setting()
    except MeilisearchApiError as error:
        raise _refused(str(error.message)) from error


class MeilisearchBackend(BaseBackend):
    family = "meilisearch"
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
                Feature.FACET_TERMS,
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
                Feature.TEXT_KEYWORD_VALUES,
                Feature.TEXT_ANALYZERS,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.RANKING_BOOST,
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
    )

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
        self.max_values_per_facet = int(
            faceting.get(
                "maxValuesPerFacet", self.options.get("max_values_per_facet", 100)
            )
        )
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
        task = self.client.index(uid).update_settings(settings)
        self.wait(task)
        return task.task_uid

    def setup(self, index: type["Index"]) -> None:
        uid = self.index_uid(index)
        self._check_covered(index, uid)
        self.create_index(index, uid)

    def _check_covered(self, index: type["Index"], uid: str) -> None:
        """Raise when the index holds documents without the positions
        ``match()`` filters by, before anything is written among them."""
        fields = matchable(index)
        if not fields or not self.index_exists(uid):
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
        result = plan(index, spec, self.index_uid(index), self.alias, elements)
        if self.native_hybrid(index, spec):
            # Meilisearch decides whether to include semantic hits from the
            # requested depth. Even the total can change with hitsPerPage.
            result.main.update(page=1, hitsPerPage=self.max_total_hits)
        for hook in spec.native:
            result.main = hook(dict(result.main)) or result.main
        return result

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The multi-search request a spec becomes, for search previews. With
        ``match()`` filters this asks Meilisearch how many elements there are."""
        elements = converse(self._elements(index, spec), self._multi)
        return {"queries": self.plan(index, spec, elements).queries()}

    def _elements(
        self, index: type["Index"], spec: "SearchSpec"
    ) -> Exchange[list[Json], list[Json], dict[str, int]]:
        """How many elements the nested fields under ``match()`` have at most."""
        fields = matched_fields(spec)
        if not fields:
            return {}
        uid = self.index_uid(index)
        counts, uncovered = yield elements_queries(uid, fields)
        check_covered(uid, fields, uncovered)
        return most_elements(fields, counts)

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        found = converse(self._search(index, spec), self._multi)
        if self._has_tree(index, spec):
            return self._tree_limits(index, found)
        return found

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        found = await aconverse(self._search(index, spec), self._amulti)
        if self._has_tree(index, spec):
            return await self.run_blocking(lambda: self._tree_limits(index, found))
        return found

    @staticmethod
    def _has_tree(index: type["Index"], spec: "SearchSpec") -> bool:
        return any(
            isinstance(index.get_field(f.field), HierarchyField) for f in spec.facets
        )

    def _tree_limits[I: "Index"](self, index: type[I], found: Results[I]) -> Results[I]:
        # A cached tree must be checked against the limit in force when its
        # counts were collected, even after a later setup raises that limit.
        live = self.client.index(self.index_uid(index))
        limit = _read(live.get_faceting_settings).max_values_per_facet
        facets = FacetResults(
            {
                name: replace(counted, bucket_limit=limit)
                if isinstance(index.get_field(name), HierarchyField)
                else counted
                for name, counted in found.facets.items()
            }
        )
        return replace(found, facets=facets)

    def _multi(self, queries: list[Json]) -> list[Json]:
        try:
            return self.client.multi_search(queries)["results"]
        except MeilisearchApiError as error:
            raise _refused(str(error.message)) from error

    async def _amulti(self, queries: list[Json]) -> list[Json]:
        response = await self.async_client.post(
            "/multi-search", json={"queries": queries}
        )
        if response.is_error:
            try:
                message = response.json().get("message")
            except ValueError:
                message = None
            raise _refused(message or response.text[:500])
        return response.json()["results"]

    def _search[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Exchange[list[Json], list[Json], "Results[I]"]:
        """A search as multi-search rounds: how many elements ``match()`` has
        to look at; pinned documents, when pinning (they shift the page);
        then the search with its facet queries; then histogram buckets, once
        their bounds are known."""
        elements = yield from self._elements(index, spec)
        search_plan = self.plan(index, spec, elements)
        numeric = NumericFacets(
            index, spec, RangeCounting(index, search_plan), backend=self.alias
        )
        pinned: list[Json] = []
        if search_plan.pinned is not None:
            pinned = yield [search_plan.pinned.fetch, search_plan.pinned.matching]
            search_plan.after_pins(spec, len(pinned[0]["hits"]))
        queries = search_plan.queries()
        responses = yield [*queries, *numeric.first()]
        selected_counts = {}
        for facet in spec.facets:
            if isinstance(facet, TermsFacet) and facet.selected:
                source = search_plan.facets.get(
                    facet.field, search_plan.counts or search_plan.main
                )
                response = responses[queries.index(source)]
                counts = dict(
                    (response.get("facetDistribution") or {}).get(facet.field, {})
                )
                yield from self._selected(index, spec, facet, source, counts)
                selected_counts[facet.field] = counts
        buckets = numeric.then(responses[len(queries) :])
        counted = (yield buckets) if buckets else []
        return parse_results(
            index,
            spec,
            search_plan,
            responses[: len(queries)],
            pinned=pinned,
            selected_counts=selected_counts,
            hybrid_window=self.native_hybrid(index, spec),
            numeric=numeric.finish(counted),
            max_total_hits=self.max_total_hits,
        )

    def _selected(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        facet: TermsFacet,
        source: Json,
        counts: dict[str, int],
    ) -> Exchange[list[Json], list[Json], None]:
        from python_sift.query.search import stored_names

        inner = index.get_field(facet.field).element
        missing = set(facet.selected) - {facet_value(inner, key) for key in counts}
        if not missing:
            return
        # A selected value may be outside the distribution even after
        # filtering by it: one list can contain thousands of other values.
        probe = dict(source)
        probe.pop("facets", None)
        if "hybrid" not in source and (
            not source.get("q") or source.get("matchingStrategy") == "all"
        ):
            filters = FilterCompiler(index, self.alias)
            clause = filters.compile(AnyOf(facet.field, tuple(missing)))
            probe["filter"] = all_of([source.get("filter"), clause])
        limit = min(MAX_COUNTED_DOCUMENTS + 1, self.max_total_hits)
        if "limit" not in probe:
            probe.update(page=1, hitsPerPage=limit)
        else:
            probe.update(offset=0, limit=limit)
        probe["attributesToRetrieve"] = [ID_FIELD, *stored_names(index, (facet.field,))]
        (selected,) = yield [probe]
        total = selected.get("totalHits", selected.get("estimatedTotalHits"))
        if total != len(selected["hits"]) or len(selected["hits"]) >= limit:
            raise UnsupportedFeature(
                "a capped selected facet count",
                backend=self.alias,
                hint="Increase max_values_per_facet or narrow the search.",
            )
        found = Results(
            index=index,
            spec=spec,
            total=len(selected["hits"]),
            hits=tuple(hit(index, spec, raw) for raw in selected["hits"]),
        )
        for bucket in count_values(found, facet.field, ""):
            if bucket.value in missing:
                counts[str(inner.to_json(bucket.value))] = bucket.count

    def _facet_values(
        self,
        index: type["Index"],
        spec: "SearchSpec",
        field: str,
        prefix: str,
        size: int,
    ) -> list[Bucket]:
        """Native facet search can miss prefixes after the first word and
        limits candidates before checking their frequencies.

        The limits come from the server. It keeps its own until ``setup()``
        applies changed options, and a facet cut off below the configured
        limit would look complete.
        """
        from python_sift.query.search import stored_names

        live = self.client.index(self.index_uid(index))
        cap = _read(live.get_faceting_settings).max_values_per_facet
        reachable: int | None = None
        plain = replace(spec, collapse=None)
        # Counts and documents cached or read at different moments can disagree.
        for attempt in (plain, replace(plain, cache=False)):
            # The size is part of the cache key, so counts cached under
            # another limit aren't taken for complete ones.
            counted = self.execute(
                index, replace(attempt, facets=(TermsFacet(field, size=cap),))
            )
            buckets = counted.facets[field].buckets
            if len(buckets) < cap:
                return [b for b in buckets if value_matches(b.value, prefix)][:size]
            if reachable is None:
                reachable = _read(live.get_pagination_settings).max_total_hits
            if (
                not counted.total_is_exact
                or counted.total >= reachable
                or counted.total > MAX_COUNTED_DOCUMENTS
            ):
                if counted.from_cache:
                    continue
                break
            page = replace(
                attempt,
                page_size=max(1, counted.total),
                fields=stored_names(index, (field,)),
            )
            found = self.execute(index, page)
            if (
                found.total_is_exact
                and len({hit.id for hit in found}) == len(found) == found.total
            ):
                return count_values(found, field, prefix)[:size]
        raise UnsupportedFeature(
            "searching a capped facet without all matching documents",
            backend=self.alias,
            hint=(
                f"The index returns at most {cap} values per facet and counts "
                f"fewer than {reachable} documents exactly. Raise "
                "max_values_per_facet or max_total_hits and apply it with "
                "sift setup, or narrow the search with filters."
            ),
        )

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

    async def aclose(self) -> None:
        self._client = None
        if client := self._async_clients.pop():
            await client.aclose()
