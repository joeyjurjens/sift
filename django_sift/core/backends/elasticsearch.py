"""Elasticsearch 9 backend, built on ``elasticsearch.dsl``.

Each sift index is an Elasticsearch *alias* pointing at a physical index
named ``<alias>-<random suffix>``. Rebuilds fill a fresh physical index and
then move the alias in one atomic call, which is also how mapping changes
are applied: ``setup()`` only adds fields, and refuses incompatible changes
with a hint to rebuild.

Queries are built with ``elasticsearch.dsl``; ``Search.native()`` hooks
receive the ``elasticsearch.dsl.Search`` and return a modified copy, so the
whole DSL (and anything it can't express, via ``.extra()``) stays reachable.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "django_sift.core.backends.elasticsearch.ElasticsearchBackend",
            "OPTIONS": {
                "hosts": ["http://localhost:9200"],
                "index_prefix": "myproject-",
                "client": {"api_key": "..."},
                "index_settings": {"number_of_replicas": 1},
            },
        },
    }
"""

import datetime as dt
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from elasticsearch import AsyncElasticsearch, BadRequestError, Elasticsearch, helpers
from elasticsearch.dsl import A, Q, Search
from elasticsearch.dsl.query import Query

from ..exceptions import ConfigurationError
from ..facets import (
    Bucket,
    CalendarInterval,
    Facet,
    FacetResult,
    HistogramFacet,
    TermsFacet,
)
from ..features import Feature, Features, WriteVisibility
from ..fields import Field, ListField
from ..index import Document
from ..query import (
    And,
    AnyOf,
    Compare,
    Comparison,
    Exists,
    FieldBoost,
    Fuzzy,
    GeoDistance,
    Match,
    Not,
    Or,
    Phrase,
    Range,
    StartsWith,
    TextNode,
)
from ..results import FacetResults, Hit, Results
from ..sorting import SCORE
from .base import BaseBackend, Compiler, Rebuild, WriteResult, handles

if TYPE_CHECKING:
    from ..index import Index
    from ..search import SearchSpec

_MAPPING_TYPES: dict[str, dict[str, Any]] = {
    "text": {"type": "text"},
    "keyword": {"type": "keyword"},
    "integer": {"type": "long"},
    "float": {"type": "double"},
    "decimal": {"type": "double"},
    "boolean": {"type": "boolean"},
    "date": {"type": "date"},
    "datetime": {"type": "date"},
    "geo_point": {"type": "geo_point"},
}
_RANGE_KEYS = {
    Comparison.GT: "gt",
    Comparison.GTE: "gte",
    Comparison.LT: "lt",
    Comparison.LTE: "lte",
}
# Terms buckets of these types are read from key_as_string, not the raw key.
_STRING_KEYS = {"boolean", "date", "datetime"}
_INVALID_NAME = re.compile(r'[\\/*?"<>| ,#:]')


def _element(field: Field[Any]) -> Field[Any]:
    return field.inner if isinstance(field, ListField) else field


def mapping_for(index: type["Index"]) -> dict[str, Any]:
    """The Elasticsearch mapping for an index's fields.

    A field's ``options["elasticsearch"]`` is merged into its mapping, e.g.
    ``{"analyzer": "dutch"}``.
    """
    properties = {}
    for name, field in index.get_fields().items():
        mapping = dict(_MAPPING_TYPES[_element(field).type_name])
        mapping.update(field.options.get("elasticsearch", {}))
        properties[name] = mapping
    return {"dynamic": False, "properties": properties}


class FilterCompiler(Compiler[Query]):
    def __init__(self, index: type["Index"]) -> None:
        self.index = index

    def _value(self, name: str, value: Any) -> Any:
        return _element(self.index.get_field(name)).to_json(value)

    @handles(And)
    def and_(self, node: And) -> Query:
        return Q("bool", filter=[self.compile(child) for child in node.children])

    @handles(Or)
    def or_(self, node: Or) -> Query:
        return Q(
            "bool",
            should=[self.compile(child) for child in node.children],
            minimum_should_match=1,
        )

    @handles(Not)
    def not_(self, node: Not) -> Query:
        return Q("bool", must_not=[self.compile(node.child)])

    @handles(Compare)
    def compare(self, node: Compare) -> Query:
        value = self._value(node.field, node.value)
        if node.op is Comparison.EQ:
            return Q("term", **{node.field: value})
        if node.op is Comparison.NE:
            # must_not keeps documents without the field, like the other backends.
            return Q("bool", must_not=[Q("term", **{node.field: value})])
        return Q("range", **{node.field: {_RANGE_KEYS[node.op]: value}})

    @handles(AnyOf)
    def any_of(self, node: AnyOf) -> Query:
        return Q(
            "terms", **{node.field: [self._value(node.field, v) for v in node.values]}
        )

    @handles(Range)
    def range(self, node: Range) -> Query:
        bounds = {
            key: self._value(node.field, value)
            for key, value in (("gte", node.gte), ("lte", node.lte))
            if value is not None
        }
        return Q("range", **{node.field: bounds}) if bounds else Q("match_all")

    @handles(Exists)
    def exists(self, node: Exists) -> Query:
        return Q("exists", field=node.field)

    @handles(StartsWith)
    def startswith(self, node: StartsWith) -> Query:
        return Q("prefix", **{node.field: node.value})

    @handles(GeoDistance)
    def geo_distance(self, node: GeoDistance) -> Query:
        return Q(
            "geo_distance",
            distance=f"{node.km}km",
            **{node.field: {"lat": node.lat, "lon": node.lon}},
        )

    @handles(TextNode)
    def text(self, node: TextNode) -> Query:
        raise TypeError("Text queries belong in search(), not filter().")


class TextCompiler(Compiler[Query]):
    def __init__(self, default_fields: tuple[FieldBoost, ...]) -> None:
        self.default_fields = default_fields

    def _fields(self, node: TextNode) -> list[str]:
        return [
            f"{boost.field}^{boost.boost}"
            for boost in node.fields or self.default_fields
        ]

    @handles(Match)
    def match(self, node: Match) -> Query:
        # most_fields sums the per-field scores, like the database backends.
        return Q(
            "multi_match",
            query=node.text,
            fields=self._fields(node),
            type="most_fields",
            operator=node.operator.value,
        )

    @handles(Phrase)
    def phrase(self, node: Phrase) -> Query:
        return Q(
            "multi_match", query=node.text, fields=self._fields(node), type="phrase"
        )

    @handles(Fuzzy)
    def fuzzy(self, node: Fuzzy) -> Query:
        return Q(
            "multi_match",
            query=node.text,
            fields=self._fields(node),
            type="most_fields",
            fuzziness="AUTO" if node.distance is None else node.distance,
        )

    @handles(And)
    def and_(self, node: And) -> Query:
        return Q("bool", must=[self.compile(child) for child in node.children])

    @handles(Or)
    def or_(self, node: Or) -> Query:
        return Q(
            "bool",
            should=[self.compile(child) for child in node.children],
            minimum_should_match=1,
        )

    @handles(Not)
    def not_(self, node: Not) -> Query:
        return Q("bool", must_not=[self.compile(node.child)])


class ElasticsearchRebuild(Rebuild):
    """Fill a fresh physical index, then move the alias to it atomically."""

    def __init__(self, backend: "ElasticsearchBackend", index: type["Index"]) -> None:
        self.backend = backend
        self.index = index
        self.alias = backend.alias_name(index)
        self.target = backend.create_physical_index(index)

    def upsert(self, docs: Iterable[Document]) -> WriteResult:
        return self.backend.bulk_index(self.target, self.index, list(docs))

    def promote(self) -> None:
        client = self.backend.client
        client.indices.refresh(index=self.target)
        previous = list(
            client.indices.get_alias(name=self.alias, ignore_unavailable=True)
        )
        client.indices.update_aliases(
            actions=[
                *(
                    {"remove": {"index": name, "alias": self.alias}}
                    for name in previous
                ),
                {"add": {"index": self.target, "alias": self.alias}},
            ]
        )
        for name in previous:
            client.indices.delete(index=name, ignore_unavailable=True)

    def abort(self) -> None:
        self.backend.client.indices.delete(index=self.target, ignore_unavailable=True)


class ElasticsearchBackend(BaseBackend):
    family = "elasticsearch"
    features = Features(
        supported=frozenset(
            {
                Feature.TEXT_MATCH,
                Feature.TEXT_PHRASE,
                Feature.TEXT_FUZZY,
                Feature.FILTER_STARTSWITH,
                Feature.FILTER_GEO,
                Feature.FACET_TERMS,
                Feature.FACET_DISJUNCTIVE,
                Feature.FACET_HISTOGRAM,
                Feature.HIGHLIGHT,
                Feature.ATOMIC_REBUILD,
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
        self.index_settings: dict[str, Any] = dict(
            self.options.get("index_settings", {})
        )
        self._client: Elasticsearch | None = None
        self._async_client: AsyncElasticsearch | None = None

    @property
    def client(self) -> Elasticsearch:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = Elasticsearch(self.hosts, **self.client_options)
        return self._client

    @property
    def async_client(self) -> AsyncElasticsearch:
        if self._async_client is None:
            self._async_client = AsyncElasticsearch(self.hosts, **self.client_options)
        return self._async_client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        # The async client must be closed from its event loop; drop it so a
        # new one binds to the next loop.
        self._async_client = None

    def alias_name(self, index: type["Index"]) -> str:
        name = (self.index_prefix + index._meta.name).lower()
        return _INVALID_NAME.sub("_", name).lstrip("-_+")

    def create_physical_index(self, index: type["Index"]) -> str:
        name = f"{self.alias_name(index)}-{uuid.uuid4().hex[:8]}"
        self.client.indices.create(
            index=name,
            mappings=mapping_for(index),
            settings=self.index_settings or None,
        )
        return name

    def setup(self, index: type["Index"]) -> None:
        alias = self.alias_name(index)
        if not self.client.indices.exists_alias(name=alias):
            physical = self.create_physical_index(index)
            self.client.indices.put_alias(index=physical, name=alias)
            return
        try:
            self.client.indices.put_mapping(index=alias, **mapping_for(index))
        except BadRequestError as exc:
            raise ConfigurationError(
                f"The mapping of {alias!r} can't be changed in place ({exc.message}). "
                "Run `manage.py sift rebuild` to apply it."
            ) from exc

    def bulk_index(
        self, target: str, index: type["Index"], docs: list[Document]
    ) -> WriteResult:
        helpers.bulk(
            self.client,
            (
                {"_index": target, "_id": doc.id, "_source": index.to_json(doc.data)}
                for doc in docs
            ),
        )
        return WriteResult(self.alias, len(docs), waiter=self._refresher(target))

    def _refresher(self, target: str) -> Any:
        return lambda timeout: self.client.indices.refresh(index=target)

    def _upsert(self, index: type["Index"], docs: list[Document]) -> WriteResult:
        return self.bulk_index(self.alias_name(index), index, docs)

    def _delete(self, index: type["Index"], ids: list[str]) -> WriteResult:
        alias = self.alias_name(index)
        deleted, _missing = helpers.bulk(
            self.client,
            ({"_op_type": "delete", "_index": alias, "_id": doc_id} for doc_id in ids),
            raise_on_error=False,
        )
        return WriteResult(self.alias, deleted, waiter=self._refresher(alias))

    def _clear(self, index: type["Index"]) -> WriteResult:
        alias = self.alias_name(index)
        response = self.client.delete_by_query(
            index=alias,
            query={"match_all": {}},
            conflicts="proceed",
            refresh=True,
            ignore_unavailable=True,
        )
        return WriteResult(self.alias, response.get("deleted", 0))

    def _start_rebuild(self, index: type["Index"]) -> Rebuild:
        return ElasticsearchRebuild(self, index)

    def request(self, index: type["Index"], spec: "SearchSpec") -> Search:
        """The ``elasticsearch.dsl.Search`` for a spec, after ``native()`` hooks."""
        filters = FilterCompiler(index)
        text = (
            TextCompiler(index.searchable_fields()).compile(spec.query)
            if spec.query is not None
            else None
        )
        search = Search(index=self.alias_name(index)).query(
            Q(
                "bool",
                must=[text] if text is not None else [],
                filter=[filters.compile(node) for node in spec.filters],
            )
        )
        selections = {
            facet.field: filters.compile(AnyOf(facet.field, facet.selected))
            for facet in spec.facets
            if isinstance(facet, TermsFacet) and facet.selected
        }
        if selections:
            # post_filter narrows hits without narrowing the aggregations,
            # which each apply the selections they should see themselves.
            search = search.post_filter(Q("bool", filter=list(selections.values())))
        for facet in spec.facets:
            self._aggregate(search, index, facet, selections)

        sort: list[Any] = []
        for item in spec.sort:
            order = "desc" if item.descending else "asc"
            if item.field == SCORE:
                sort.append({"_score": {"order": order}})
            else:
                sort.append({item.field: {"order": order, "missing": "_last"}})
        if sort:
            search = search.sort(*sort)
        if spec.highlight:
            search = search.highlight_options(
                pre_tags=["<mark>"], post_tags=["</mark>"], number_of_fragments=0
            ).highlight(*spec.highlight)
        search = search.extra(
            from_=(spec.page - 1) * spec.page_size,
            size=spec.page_size,
            track_total_hits=True,
            track_scores=text is not None,
        )
        for hook in spec.native:
            search = hook(search) or search
        return search

    def _aggregate(
        self,
        search: Search,
        index: type["Index"],
        facet: Facet,
        selections: dict[str, Query],
    ) -> None:
        element = _element(index.get_field(facet.field))
        own_excluded = isinstance(facet, TermsFacet) and facet.multi
        active = [
            selection
            for name, selection in selections.items()
            if not (own_excluded and name == facet.field)
        ]
        scope = search.aggs.bucket(
            f"facet_{facet.field}", A("filter", filter=Q("bool", filter=active))
        )
        if isinstance(facet, TermsFacet):
            terms: dict[str, Any] = {
                "field": facet.field,
                "size": facet.size,
                "order": [{"_count": "desc"}, {"_key": "asc"}],
            }
            if element.type_name == "date":
                terms["format"] = "yyyy-MM-dd"
            scope.bucket("values", A("terms", **terms))
            if facet.selected:
                scope.bucket(
                    "selected",
                    A(
                        "filters",
                        filters={
                            str(position): Q(
                                "term", **{facet.field: element.to_json(value)}
                            )
                            for position, value in enumerate(facet.selected)
                        },
                    ),
                )
        elif isinstance(facet, HistogramFacet):
            if isinstance(facet.interval, CalendarInterval):
                scope.bucket(
                    "values",
                    A(
                        "date_histogram",
                        field=facet.field,
                        calendar_interval=facet.interval.value,
                        min_doc_count=1,
                        format="yyyy-MM-dd",
                    ),
                )
            else:
                scope.bucket(
                    "values",
                    A(
                        "histogram",
                        field=facet.field,
                        interval=facet.interval,
                        min_doc_count=1,
                    ),
                )

    def _execute[I: "Index"](self, index: type[I], spec: "SearchSpec") -> "Results[I]":
        search = self.request(index, spec)
        response = self.client.search(
            index=self.alias_name(index), body=search.to_dict()
        )
        return self._results(index, spec, response.body)

    async def _aexecute[I: "Index"](
        self, index: type[I], spec: "SearchSpec"
    ) -> "Results[I]":
        search = self.request(index, spec)
        response = await self.async_client.search(
            index=self.alias_name(index), body=search.to_dict()
        )
        return self._results(index, spec, response.body)

    def _results[I: "Index"](
        self, index: type[I], spec: "SearchSpec", body: dict[str, Any]
    ) -> "Results[I]":
        hits = tuple(
            Hit(
                id=hit["_id"],
                doc=index.from_document(
                    Document(hit["_id"], index.from_json(hit["_source"]))
                ),
                score=hit.get("_score") if spec.query is not None else None,
                highlights={
                    name: tuple(fragments)
                    for name, fragments in hit.get("highlight", {}).items()
                },
            )
            for hit in body["hits"]["hits"]
        )
        total = body["hits"]["total"]
        aggregations = body.get("aggregations", {})
        facets = {
            facet.field: self._facet_result(
                index, facet, aggregations[f"facet_{facet.field}"]
            )
            for facet in spec.facets
        }
        return Results(
            index=index,
            spec=spec,
            hits=hits,
            total=total["value"],
            total_is_exact=total["relation"] == "eq",
            facets=FacetResults(facets),
            raw=body,
        )

    def _facet_result(
        self, index: type["Index"], facet: Facet, aggregation: dict[str, Any]
    ) -> FacetResult:
        element = _element(index.get_field(facet.field))
        raw_buckets = aggregation["values"]["buckets"]
        if isinstance(facet, HistogramFacet):
            return FacetResult(
                facet.field,
                tuple(
                    Bucket(
                        self._histogram_key(element, facet, bucket), bucket["doc_count"]
                    )
                    for bucket in raw_buckets
                ),
            )
        assert isinstance(facet, TermsFacet)
        counts: dict[Any, int] = {}
        for bucket in raw_buckets:
            key = (
                bucket["key_as_string"]
                if element.type_name in _STRING_KEYS
                else bucket["key"]
            )
            counts[element.from_json(key)] = bucket["doc_count"]
        selected_counts = aggregation.get("selected", {}).get("buckets", {})
        for position, value in enumerate(facet.selected):
            counts.setdefault(
                value, selected_counts.get(str(position), {}).get("doc_count", 0)
            )
        selected = set(facet.selected)
        return FacetResult(
            facet.field,
            tuple(
                Bucket(value, count, value in selected)
                for value, count in counts.items()
            ),
        )

    @staticmethod
    def _histogram_key(
        element: Field[Any], facet: HistogramFacet, bucket: dict[str, Any]
    ) -> Any:
        if isinstance(facet.interval, CalendarInterval):
            return dt.date.fromisoformat(bucket["key_as_string"])
        key = bucket["key"]
        if element.type_name == "integer" and float(facet.interval).is_integer():
            return int(key)
        return element.decode(key) if element.type_name == "decimal" else float(key)
