"""Elasticsearch 9 backend (``pip install django-sift[elasticsearch]``).

``Search.native()`` hooks receive an ``elasticsearch.dsl.Search`` and return
a modified copy, so the whole DSL (and anything it can't express, via
``.extra()``) stays reachable. ``backend.client`` is the native client.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.elasticsearch.ElasticsearchBackend",
            "OPTIONS": {
                "hosts": ["http://localhost:9200"],
                "index_prefix": "myproject-",
                "client": {"api_key": "..."},
            },
        },
    }

See ``esfamily`` for the behaviour shared with OpenSearch.
"""

from typing import TYPE_CHECKING, Any

from elasticsearch import (
    AsyncElasticsearch,
    BadRequestError,
    Elasticsearch,
    NotFoundError,
    helpers,
)
from elasticsearch.dsl import Search

from python_sift.backends.base.compiler import handles
from python_sift.backends.esfamily.backend import ESFamilyBackend
from python_sift.backends.esfamily.compiler import TextCompiler
from python_sift.backends.esfamily.mapping import Json, has_vectors
from python_sift.query.cursor import Snapshot
from python_sift.query.nodes import Nearest, Pinned, Similarity
from python_sift.schema.fields import VectorField

if TYPE_CHECKING:
    from python_sift.schema.index import Index

MAX_PINNED = 100
"""The most ids Elasticsearch's pinned query takes."""
_SIMILARITIES = {
    Similarity.COSINE: "cosine",
    Similarity.DOT_PRODUCT: "dot_product",
    Similarity.L2: "l2_norm",
}


class ElasticsearchTextCompiler(TextCompiler):
    @handles(Nearest)
    def nearest(self, node: Nearest) -> Json:
        # Filters go inside the kNN query too, so neighbours are picked among
        # matching documents rather than filtered out afterwards.
        return {
            "knn": {
                "field": node.field,
                "query_vector": list(node.vector),
                "k": node.k,
                "num_candidates": min(10_000, max(100, node.k * 2)),
                **({"filter": self.filters} if self.filters else {}),
            }
        }

    @handles(Pinned)
    def pinned(self, node: Pinned) -> Json:
        if len(node.ids) > MAX_PINNED:
            return super().pinned(node)  # the pinned query refuses more
        return {"pinned": {"ids": list(node.ids), "organic": self.compile(node.query)}}


class ElasticsearchBackend(ESFamilyBackend[Elasticsearch, AsyncElasticsearch]):
    family = "elasticsearch"
    client_class = Elasticsearch
    async_client_class = AsyncElasticsearch
    helpers = helpers
    search_class = Search
    not_found = NotFoundError
    bad_request = BadRequestError
    query_errors = (BadRequestError,)
    text_compiler = ElasticsearchTextCompiler

    def json(self, response: Any) -> Json:
        return response.body

    def vector_mapping(self, field: VectorField, dims: int) -> Json:
        return {
            "type": "dense_vector",
            "dims": dims,
            "index": True,
            "similarity": _SIMILARITIES[field.similarity],
        }

    def settings_for(self, index: type["Index"]) -> Json:
        settings = super().settings_for(index)
        # Elasticsearch 9 leaves vectors out of _source by default, which
        # would drop them from hit.doc; keep them unless configured otherwise.
        if has_vectors(index):
            return {"index.mapping.exclude_source_vectors": False, **settings}
        return settings

    def open_snapshot(self, alias: str, keep_alive: str) -> str:
        return self.client.open_point_in_time(index=alias, keep_alive=keep_alive)["id"]

    def close_snapshot(self, snapshot: Snapshot) -> None:
        if snapshot.id is not None:
            self.client.close_point_in_time(id=snapshot.id)
