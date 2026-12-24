import copy
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

from python_sift.backends.base import variants
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Features, WriteVisibility
from python_sift.backends.base.health import Issue, unreachable, without_credentials
from python_sift.backends.base.lifts import Unfinished, overloaded
from python_sift.backends.base.loops import PerLoop
from python_sift.backends.base.steps import Exchange, aconverse, converse
from python_sift.backends.base.writes import Rebuild, WriteResult
from python_sift.backends.solr import analysis
from python_sift.backends.solr.planning import build_body, histogram_body
from python_sift.backends.solr.results import parse_response, with_histograms
from python_sift.backends.solr.schema import (
    CHILD_ID_SEPARATOR,
    FIELD_DEFAULTS,
    MANAGED,
    copy_fields_for,
    schema_for,
    to_solr,
)
from python_sift.backends.solr.values import Json, solr_name
from python_sift.exceptions import BackendError, DocumentError, InvalidCursor
from python_sift.query import stopwords, synonyms
from python_sift.query.synonyms import Synonyms
from python_sift.results import Results
from python_sift.schema.fields import TextField
from python_sift.schema.index import Document
from python_sift.text.analysis import Analyzer, Stage

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

SPELLING_TERMS = 2000
"""Indexed words "did you mean" looks through per field, most frequent first."""
_INVALID_NAME = re.compile(r"[^A-Za-z0-9_.-]")
SCHEMALESS_PROCESSORS = ("remove-blank", "add-schema-fields")
"""The ``_default`` configset's update processors that change what sift
sends: the first drops empty strings, the second adds guessed fields."""
_NO_OP_PROCESSOR: Json = {
    "class": "solr.IgnoreFieldUpdateProcessorFactory",
    "fieldName": "sift_no_such_field",
}
"""An update processor that does nothing: it drops a field no document has."""


def _path(value: str) -> str:
    """``value`` as one segment of a managed resource's URL path. Encoded
    twice: the servlet decodes the path, then Solr's RestManager decodes the
    resource id again (``+`` would become a space, ``%`` would fail)."""
    return quote(quote(value, safe=""), safe="")


def _same(have: Any, want: Any) -> bool:
    """Whether a definition Solr lists matches the one sift sends: Solr may
    list numbers and booleans as strings, and add properties of its own."""
    if isinstance(want, dict):
        return isinstance(have, dict) and all(
            key in have and _same(have[key], value) for key, value in want.items()
        )
    if isinstance(want, list):
        return (
            isinstance(have, list)
            and len(have) == len(want)
            and all(_same(a, b) for a, b in zip(have, want, strict=True))
        )
    return str(have).lower() == str(want).lower()


class SolrRebuild(Rebuild):
    """Fill a fresh collection, then move the alias to it in one call."""

    def __init__(self, backend: "SolrBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.alias = backend.alias_name(index)
        self.target = backend.create_collection(index)
        backend.create_alias(rebuild_marker(self.alias), self.target)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.add_documents(self.target, self.index, list(docs))

    def promote(self) -> None:
        self.backend.commit(self.target)
        previous = self.backend.alias_target(self.alias)
        self.backend.create_alias(self.alias, self.target)
        self.backend.delete_alias(rebuild_marker(self.alias))
        if previous and previous != self.target:
            self.backend.delete_collection(previous)

    def abort(self) -> None:
        self.backend.delete_alias(rebuild_marker(self.alias))
        self.backend.delete_collection(self.target)


def rebuild_marker(alias: str) -> str:
    return f"{alias}__rebuilding"


class SolrBackend(BaseBackend):
    """Apache Solr 9+, SolrCloud mode; see the package docs."""

    field_options = True
    facet_offsets = True
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_MINIMUM_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_FUZZY,
                Feature.TEXT_TYPO_RULES,
                Feature.TEXT_TYPO_PER_SEARCH,
                Feature.TEXT_TYPO_EXACT_WORDS,
                Feature.TEXT_AUTOCOMPLETE,
                Feature.TEXT_KEYWORD_VALUES,
                Feature.TEXT_LANGUAGE,
                Feature.TEXT_STEMMING,
                Feature.TEXT_ANALYZERS,
                Feature.INDEXING_NATIVE_VARIANTS,
                Feature.TEXT_USER_SYNTAX,
                Feature.TEXT_SYNONYMS,
                Feature.TEXT_STOPWORDS,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FILTER_NESTED,
                Feature.FILTER_GEO_POLYGON,
                Feature.SORT_GEO_DISTANCE,
                Feature.RANKING_BOOST,
                Feature.RANKING_BOOST_IF,
                Feature.RANKING_BOOST_SCORE,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_RANGES,
                Feature.FACET_STATS,
                Feature.RESULTS_HIGHLIGHT,
                Feature.REQUEST_HOOKS,
                Feature.INDEXING_ATOMIC_REBUILD,
                Feature.PAGINATION_CURSOR,
                Feature.PAGINATION_CURSOR_BY_RELEVANCE,
                Feature.VECTOR_NEAREST,
                Feature.RESULTS_COLLAPSE,
                Feature.TEXT_SUGGEST,
                Feature.TEXT_ANALYZE,
            }
        ),
        emulated=frozenset(
            {
                Feature.RANKING_PINNED,
                Feature.FACET_HISTOGRAM,
                Feature.FACET_SEARCH,
                Feature.VECTOR_HYBRID,
            }
        ),
        write_visibility=WriteVisibility.REFRESH,
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.url: str = str(
            self.options.get("url", "http://localhost:8983/solr")
        ).rstrip("/")
        self.index_prefix: str = self.options.get("index_prefix", "")
        self.configset: str = self.options.get("configset", "_default")
        self.num_shards: int = int(self.options.get("num_shards", 1))
        self.replication_factor: int = int(self.options.get("replication_factor", 1))
        self.commit_within: int = int(self.options.get("commit_within", 1000))
        self.client_options: Json = dict(self.options.get("client", {}))
        self.client_options.setdefault("timeout", 30)
        self._client: httpx.Client | None = None
        self._async_clients: PerLoop[httpx.AsyncClient] = PerLoop(
            lambda: httpx.AsyncClient(base_url=self.url, **self.client_options)
        )

    @property
    def client(self) -> httpx.Client:
        """An ``httpx.Client`` on Solr's base URL, for anything sift doesn't cover."""
        if self._client is None:
            self._client = httpx.Client(base_url=self.url, **self.client_options)
        return self._client

    @property
    def async_client(self) -> httpx.AsyncClient:
        return self._async_clients.get()

    def close(self) -> None:
        self._close_sync()
        self._async_clients.clear()

    def _close_sync(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    async def aclose(self) -> None:
        self._close_sync()
        if client := self._async_clients.pop():
            await client.aclose()

    def _call(self, method: str, path: str, **kwargs: Any) -> Json:
        response = self.client.request(method, path, **kwargs)
        return self._checked(response)

    @staticmethod
    def _checked(response: httpx.Response) -> Json:
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.is_error or data.get("error"):
            error = data.get("error", {})
            message = error.get("msg") if isinstance(error, dict) else str(error)
            kind = Unfinished if overloaded(response.status_code) else BackendError
            raise kind(f"Solr: {message or response.text[:500]}")
        if data.get("responseHeader", {}).get("partialResults") in (
            True,
            "true",
            "omitted",
        ):
            raise Unfinished("Solr returned partial results.")
        return data

    def _collections(self, **params: Any) -> Json:
        return self._call("GET", "/admin/collections", params={"wt": "json", **params})

    def alias_name(self, index: type["Index"]) -> str:
        return _INVALID_NAME.sub("_", self.index_prefix + index._meta.name)

    def aliases(self) -> dict[str, str]:
        return dict(self._collections(action="LISTALIASES").get("aliases", {}))

    def alias_target(self, alias: str) -> str | None:
        return self.aliases().get(alias)

    def create_alias(self, alias: str, collection: str) -> None:
        self._collections(action="CREATEALIAS", name=alias, collections=collection)

    def delete_alias(self, alias: str) -> None:
        if alias in self.aliases():
            self._collections(action="DELETEALIAS", name=alias)

    def _configsets(self, **params: Any) -> Json:
        return self._call("GET", "/admin/configs", params={"wt": "json", **params})

    def delete_collection(self, name: str) -> None:
        listed = self._collections(action="LIST").get("collections", [])
        if name in listed:
            self._collections(action="DELETE", name=name)
        configset = f"{name}.AUTOCREATED"
        if configset in self._configsets(action="LIST").get("configSets", []):
            self._configsets(action="DELETE", name=configset)

    def create_collection(self, index: type["Index"]) -> str:
        """A new collection for ``index``.

        With the ``_default`` configset, SolrCloud gives the collection its
        own copy (``<name>.AUTOCREATED``), so its schema and managed lists
        touch no other collection, and its schemaless processors are switched
        off. A named ``configset`` is used as is, so give each index its
        own, without a schemaless update chain.
        """
        name = f"{self.alias_name(index)}__{uuid.uuid4().hex[:8]}"
        configset = (
            {}
            if self.configset == "_default"
            else {"collection.configName": self.configset}
        )
        self._collections(
            action="CREATE",
            name=name,
            numShards=self.num_shards,
            replicationFactor=self.replication_factor,
            **configset,
        )
        if self.configset == "_default":
            self._without_schemaless_processors(name)
        self.apply_schema(name, index)
        self._push_rules(name, index)
        return name

    def _without_schemaless_processors(self, collection: str) -> None:
        """Make the ``_default`` configset's schemaless processors do
        nothing, so Solr indexes documents as sift sends them.

        Its default update chain adds a guessed field for any value the
        schema lacks, and drops empty strings (``remove-blank``). Setting
        ``update.autoCreateFields`` to false doesn't switch the chain off on
        Solr 9.8: the chain's ``default="${update.autoCreateFields:true}"``
        is read before user properties are. A processor redefined through
        the Config API replaces the configset's one of that name, also
        inside the chain.
        """
        found = self._call("GET", f"/{collection}/config/updateProcessor")
        defined = found.get("config", {}).get("updateProcessor", {})
        commands = [
            {"name": name, **_NO_OP_PROCESSOR}
            for name in SCHEMALESS_PROCESSORS
            if name in defined
        ]
        if commands:
            self._call(
                "POST",
                f"/{collection}/config",
                json={"update-updateprocessor": commands},
            )

    def apply_schema(self, collection: str, index: type["Index"]) -> None:
        """Add the index's field types and fields; replace changed ones.

        A replaced field type applies to documents indexed from then on;
        rebuild to reindex the others.
        """
        types, fields = schema_for(index)
        current = self._call("GET", f"/{collection}/schema")["schema"]
        have_types = {spec["name"]: spec for spec in current.get("fieldTypes", [])}
        have_fields = {spec["name"]: spec for spec in current.get("fields", [])}
        commands: Json = {}
        for spec in types:
            have = have_types.get(spec["name"])
            if have is None:
                commands.setdefault("add-field-type", []).append(spec)
            elif not _same(have, spec):
                commands.setdefault("replace-field-type", []).append(spec)
        for spec in fields:
            have = have_fields.get(spec["name"])
            if have is None:
                commands.setdefault("add-field", []).append(spec)
            elif any(
                have.get(key, FIELD_DEFAULTS.get(key)) != value
                for key, value in spec.items()
            ):
                commands.setdefault("replace-field", []).append(spec)
        # Copy rules into the index's own fields: added when missing, dropped
        # when a variant is no longer filled this way.
        wanted = {(c["source"], c["dest"]) for c in copy_fields_for(index)}
        ours = {spec["name"] for spec in fields}
        have_copies = {
            (c["source"], c["dest"])
            for c in current.get("copyFields", [])
            if c["dest"] in ours
        }
        for source, dest in sorted(have_copies - wanted):
            commands.setdefault("delete-copy-field", []).append(
                {"source": source, "dest": dest}
            )
        for source, dest in sorted(wanted - have_copies):
            commands.setdefault("add-copy-field", []).append(
                {"source": source, "dest": dest}
            )
        if commands:
            self._call("POST", f"/{collection}/schema", json=commands)

    def _push_rules(self, collection: str, index: type["Index"]) -> None:
        self._set_stopwords(collection, stopwords.rules.for_index(index))
        self._set_synonyms(collection, synonyms.rules.for_index(index))
        self._collections(action="RELOAD", name=collection)

    def _set_stopwords(self, collection: str, words: frozenset[str]) -> None:
        path = f"/{collection}/schema/analysis/stopwords/{MANAGED}"
        current = set(self._call("GET", path)["wordSet"]["managedList"])
        for word in current - words:
            self._call("DELETE", f"{path}/{_path(word)}")
        if words - current:
            self._call("PUT", path, json=sorted(words - current))

    def _set_synonyms(self, collection: str, rules: Synonyms) -> None:
        path = f"/{collection}/schema/analysis/synonyms/{MANAGED}"
        wanted = synonyms.pairs(rules)
        current = self._call("GET", path)["synonymMappings"]["managedMap"]
        for term in set(current) - set(wanted):
            self._call("DELETE", f"{path}/{_path(term)}")
        changed = {
            term: targets
            for term, targets in wanted.items()
            if sorted(current.get(term, [])) != sorted(targets)
        }
        for term in changed.keys() & current.keys():
            # A PUT adds to a term's mapping; replace it instead.
            self._call("DELETE", f"{path}/{_path(term)}")
        if changed:
            self._call("PUT", path, json=changed)

    def set_stopwords(self, index: type["Index"], words: frozenset[str]) -> None:
        for collection in self._collections_of(index):
            self._set_stopwords(collection, words)
            self._collections(action="RELOAD", name=collection)

    def set_synonyms(self, index: type["Index"], rules: Synonyms) -> None:
        for collection in self._collections_of(index):
            self._set_synonyms(collection, rules)
            self._collections(action="RELOAD", name=collection)

    def _collections_of(self, index: type["Index"]) -> list[str]:
        """The live collection, and a rebuild's, if one is running."""
        alias = self.alias_name(index)
        names = [self.alias_target(alias), self.alias_target(rebuild_marker(alias))]
        return [name for name in names if name]

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        target = self.alias_target(alias)
        if target is None:
            self.create_alias(alias, self.create_collection(index))
        else:
            self.apply_schema(target, index)
            self._push_rules(target, index)

    def add_documents(
        self, collection: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        if docs:
            natives = variants.native_variants(index)
            self._call(
                "POST",
                f"/{collection}/update",
                params={"commitWithin": self.commit_within},
                json=[to_solr(index, doc, natives) for doc in docs],
            )
        return WriteResult(
            self.alias, len(docs), waiter=lambda timeout: self.commit(collection)
        )

    def commit(self, collection: str) -> None:
        """Make writes visible now rather than within ``commit_within``."""
        self._call(
            "POST", f"/{collection}/update", params={"softCommit": "true"}, json={}
        )

    def delete_documents(self, collection: str, ids: list[str]) -> WriteResult:
        if ids:
            self._call(
                "POST",
                f"/{collection}/update",
                params={"commitWithin": self.commit_within},
                json={"delete": ids},
            )
        return WriteResult(
            self.alias, len(ids), waiter=lambda timeout: self.commit(collection)
        )

    def check_document(self, index: type["Index"], doc: Document) -> None:
        if CHILD_ID_SEPARATOR in doc.id:
            raise DocumentError(
                f"The {index._meta.name} document id {doc.id!r} has a NUL "
                "character (\\x00). On Solr, NUL joins nested elements' ids to "
                "their document's and separates ids in id filters: use ids "
                "without one."
            )

    def _live_target(self, index: type["Index"]) -> str:
        return self.alias_name(index)

    def _clear(self, index: type["Index"]) -> WriteResult:
        alias = self.alias_name(index)
        if self.alias_target(alias) is None:
            return WriteResult(self.alias, 0)
        self._call(
            "POST",
            f"/{alias}/update",
            params={"commit": "true"},
            json={"delete": {"query": "*:*"}},
        )
        return WriteResult(self.alias, 0)

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return SolrRebuild(self, index)

    def _find_rebuild(self, index: type["Index"]) -> str | None:
        return self.alias_target(rebuild_marker(self.alias_name(index)))

    def _upsert_into(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        return self.add_documents(target, index, docs)

    def _delete_from(
        self, target: str, index: type["Index"], ids: list[str]
    ) -> WriteResult:
        return self.delete_documents(target, ids)

    def request(self, index: type["Index"], spec: "SearchSpec") -> Json:
        """The JSON Request body a spec becomes, after ``native()`` hooks."""
        return self._hooked(build_body(index, spec), spec)

    @staticmethod
    def _hooked(body: Json, spec: "SearchSpec") -> Json:
        if not spec.native:
            return body
        # Hooks may change what they're given; the body stays as built.
        hooked = copy.deepcopy(body)
        for hook in spec.native:
            hooked = hook(hooked) or hooked
        return hooked

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        path = f"/{self.alias_name(index)}/query"
        return converse(
            self._search(index, spec),
            lambda body: self.client.post(path, json=body),
        )

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        path = f"/{self.alias_name(index)}/query"
        return await aconverse(
            self._search(index, spec),
            lambda body: self.async_client.post(path, json=body),
        )

    def _search[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> Exchange[Json, httpx.Response, "Results[I]"]:
        """A search as requests: one, and a second for histograms, which
        need the bounds the first finds."""
        body = build_body(index, spec)
        response = yield self._hooked(body, spec)
        try:
            found = self._checked(response)
        except BackendError as error:
            if spec.after is not None and "cursorMark" in str(error):
                raise InvalidCursor("Solr refused this cursor.") from error
            raise
        results = parse_response(index, spec, found)
        follow_up = histogram_body(
            index, spec, body, found.get("facets", {}), backend=self.alias
        )
        if follow_up is None:
            return results
        counted = self._checked((yield follow_up))
        return with_histograms(index, spec, results, counted)

    def _analyze(self, index: type["Index"], field: str, text: str) -> list[str]:
        response = self._call(
            "GET",
            f"/{self.alias_name(index)}/analysis/field",
            params={
                "analysis.fieldname": solr_name(field),
                "analysis.fieldvalue": text,
                "wt": "json",
            },
        )
        stages = response["analysis"]["field_names"][solr_name(field)]["index"]
        return [token["text"] for token in stages[-1]]

    def _spelling_candidates(
        self, index: type["Index"], words: list[str], fields: list[str]
    ) -> dict[str, dict[str, int]]:
        """Indexed words that start like each typed word, with how many
        documents have them, from the terms component in one request.
        Like Elasticsearch's suggester, the first letter is kept."""
        text_fields = [
            solr_name(name)
            for name in fields
            if isinstance(index.get_field(name), TextField)
        ]
        letters = sorted({re.escape(word[0].lower()) for word in words if word})
        if not text_fields or not letters:
            return {}
        response = self._call(
            "GET",
            f"/{self.alias_name(index)}/terms",
            params=[
                *(("terms.fl", field) for field in text_fields),
                ("terms.regex", f"[{''.join(letters)}].*"),
                ("terms.limit", str(SPELLING_TERMS)),
                ("wt", "json"),
            ],
        )
        counts: dict[str, int] = {}
        for listing in response.get("terms", {}).values():
            for term, count in zip(listing[::2], listing[1::2], strict=True):
                counts[str(term)] = counts.get(str(term), 0) + int(count)
        return {
            word: {
                term: count
                for term, count in counts.items()
                if term[:1] == word[:1].lower()
            }
            for word in words
        }

    def _explain(self, analyzer: Analyzer, text: str, searching: bool) -> list[Stage]:
        """The steps' tokens, from Solr's field analysis on a scratch
        collection holding the analyzer as a field type for the length of
        the request; a type per request, so previews running at once don't
        meet."""
        collection = self.analysis_collection()
        definition = analysis.field_type(analyzer)
        name = definition["name"] = f"sift_preview_{uuid.uuid4().hex[:12]}"
        schema = f"/{collection}/schema"
        self._call("POST", schema, json={"add-field-type": definition})
        try:
            params = {"analysis.fieldtype": name, "wt": "json"}
            key = "analysis.query" if searching else "analysis.fieldvalue"
            params[key] = text[:2000]
            response = self._call("GET", f"/{collection}/analysis/field", params=params)
        finally:
            self._call("POST", schema, json={"delete-field-type": {"name": name}})
        found = response["analysis"]["field_types"][name]
        return analysis.stages(
            analyzer, found["query" if searching else "index"], searching=searching
        )

    def analysis_collection(self) -> str:
        """A collection for analyzer previews, made on first use."""
        name = f"{_INVALID_NAME.sub('_', self.index_prefix)}sift_analysis"
        listed = self._collections(action="LIST").get("collections", [])
        if name not in listed:
            self._collections(
                action="CREATE",
                name=name,
                numShards=1,
                replicationFactor=1,
            )
        return name

    def check(self) -> list[Issue]:
        try:
            self._call("GET", "/admin/info/system", params={"wt": "json"})
        except (httpx.HTTPError, BackendError) as error:
            return [unreachable(f"Solr at {without_credentials(self.url)}", error)]
        return []
