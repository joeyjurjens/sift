"""OpenSearch 2/3 backend (``pip install django-sift[opensearch]``).

``Search.native()`` hooks receive an ``opensearchpy.helpers.search.Search``
and return a modified copy. ``backend.client`` is the native client; pass
e.g. AWS SigV4 auth through ``OPTIONS["client"]``.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "python_sift.backends.opensearch.OpenSearchBackend",
            "OPTIONS": {"hosts": ["http://localhost:9200"], "index_prefix": "myproject-"},
        },
    }

See ``esfamily`` for the behaviour shared with Elasticsearch.
"""

import time
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from opensearchpy import (
    AsyncOpenSearch,
    NotFoundError,
    OpenSearch,
    RequestError,
    helpers,
)
from opensearchpy.helpers.query import Query
from opensearchpy.helpers.search import Search

from python_sift.backends.base.compiler import handles
from python_sift.backends.base.features import Feature
from python_sift.backends.esfamily.backend import ESFamilyBackend
from python_sift.backends.esfamily.compiler import TextCompiler, bool_query
from python_sift.backends.esfamily.mapping import Json, has_vectors, mapping_for
from python_sift.exceptions import ConfigurationError
from python_sift.query.cursor import Snapshot
from python_sift.query.embedding import find_text
from python_sift.query.nodes import Hybrid, Nearest, NearestText, Similarity
from python_sift.schema.fields import VectorField
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index

_SPACES = {
    Similarity.COSINE: "cosinesimil",
    Similarity.DOT_PRODUCT: "innerproduct",
    Similarity.L2: "l2",
}


class HybridQuery(Query):
    """``hybrid`` for opensearch-py's DSL, so ``native()`` hooks get it parsed."""

    name = "hybrid"
    _param_defs = {"queries": {"type": "query", "multi": True}}


class NeuralQuery(Query):
    """``neural`` (ML Commons), kept as given."""

    name = "neural"


class KnnQuery(Query):
    """``knn`` (k-NN plugin), kept as given."""

    name = "knn"


DEFAULT_MODEL: Json = {
    "name": "huggingface/sentence-transformers/all-MiniLM-L6-v2",
    "version": "1.0.2",
    "model_format": "TORCH_SCRIPT",
    "dims": 384,
}
"""What ``options={"opensearch": {"model": True}}`` uses: one of OpenSearch's
pretrained models, registered and deployed by sift on first use."""


MODELS_META = "sift_models"
"""Where an index's mapping says which model embedded each vector field."""


def text_attribute(name: str) -> str:
    """The source field the ingest pipeline embeds into vector field ``name``."""
    return f"sift_text_{name}"


def model_spec(declared: VectorField) -> Json | None:
    """How OpenSearch embeds the field: a deployed model's id, or a
    pretrained model to register (``name``, ``version``, ``model_format``,
    ``dims``). ``None`` when the field's vectors come from elsewhere."""
    configured = declared.options.get("opensearch", {}).get("model")
    if not configured:
        return None
    if configured is True:
        return dict(DEFAULT_MODEL)
    if isinstance(configured, str):
        return {"model_id": configured}
    return dict(configured)


class OpenSearchTextCompiler(TextCompiler):
    models: dict[str, str] = {}
    """The engine's embedding models by vector field, for ``nearest_text()``."""

    def query(self, spec: "SearchSpec") -> Json:
        if not isinstance(spec.query, Hybrid):
            return super().query(spec)
        # OpenSearch's hybrid query: top-level, filters inside each side.
        return {
            "hybrid": {
                "queries": [
                    bool_query(
                        must=[self.compile(spec.query.text)], filter=self.filters
                    ),
                    self.compile(spec.query.vector),
                ],
            }
        }

    @handles(Nearest)
    def nearest(self, node: Nearest) -> Json:
        # Filters go inside the kNN query too, so neighbours are picked among
        # matching documents rather than filtered out afterwards.
        clause: Json = {"vector": list(node.vector), "k": node.k}
        if self.filters:
            clause["filter"] = bool_query(filter=self.filters)
        return {"knn": {node.field: clause}}

    @handles(NearestText)
    def nearest_text(self, node: NearestText) -> Json:
        model = self.models.get(node.field)
        if model is None:
            raise TypeError(f"{node.field!r} isn't embedded by the engine.")
        clause: Json = {"query_text": node.text, "model_id": model, "k": node.k}
        if self.filters:
            clause["filter"] = bool_query(filter=self.filters)
        return {"neural": {node.field: clause}}


class OpenSearchBackend(ESFamilyBackend[OpenSearch, AsyncOpenSearch]):
    """OpenSearch; vector fields with ``options={"opensearch": {"model": ...}}``
    are embedded by OpenSearch's ML Commons (an ingest pipeline at indexing,
    ``neural`` queries at search time)."""

    family = "opensearch"
    client_class = OpenSearch
    async_client_class = AsyncOpenSearch
    helpers = helpers
    search_class = Search
    not_found = NotFoundError
    bad_request = RequestError
    query_errors = (RequestError,)
    text_compiler = OpenSearchTextCompiler
    # Pins are emulated with constant scores; hybrid search is the engine's.
    features = replace(
        ESFamilyBackend.features,
        supported=(ESFamilyBackend.features.supported - {Feature.RANKING_PINNED})
        | {Feature.VECTOR_HYBRID},
        emulated=ESFamilyBackend.features.emulated | {Feature.RANKING_PINNED},
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self.model_timeout: float = float(self.options.get("model_timeout", 600))
        self._models: dict[tuple[str, str], str] = {}

    def vector_mapping(self, field: VectorField, dims: int) -> Json:
        return {
            "type": "knn_vector",
            "dimension": dims,
            # Lucene's HNSW filters while searching, so filtered searches
            # still find k neighbours.
            "method": {
                "name": "hnsw",
                "engine": "lucene",
                "space_type": _SPACES[field.similarity],
            },
        }

    def compiler(self, index: type["Index"], spec: "SearchSpec") -> TextCompiler:
        compiler = super().compiler(index, spec)
        assert isinstance(compiler, OpenSearchTextCompiler)
        if find_text(spec.query):
            compiler.models = self.embedding_models(index)
        return compiler

    def build_body(self, index: type["Index"], spec: "SearchSpec") -> Json:
        body = super().build_body(index, spec)
        if isinstance(spec.query, Hybrid):
            # Normalization depends on the candidate pool. Changing its depth
            # between pages can repeat a hit or skip it entirely.
            body["query"]["hybrid"]["pagination_depth"] = (
                self.features.limits.max_total_hits
            )
            # Hybrid results come ranked by the mixed score, unsorted.
            del body["sort"]
            ratio = spec.query.semantic_ratio
            # Scores normalised per side, then mixed by semantic_ratio, in a
            # search pipeline that comes with the request.
            body["search_pipeline"] = {
                "phase_results_processors": [
                    {
                        "normalization-processor": {
                            "normalization": {"technique": "min_max"},
                            "combination": {
                                "technique": "arithmetic_mean",
                                "parameters": {"weights": [1 - ratio, ratio]},
                            },
                        }
                    }
                ]
            }
        return body

    def settings_for(self, index: type["Index"]) -> Json:
        # Vector fields need the k-NN plugin enabled on the index.
        settings = super().settings_for(index)
        if has_vectors(index):
            settings = {**settings, "index.knn": True}
        if self.model_fields(index):
            settings = {**settings, "index.default_pipeline": self.pipeline_name(index)}
        return settings

    def native_hybrid(self, index: type["Index"], spec: "SearchSpec") -> bool:
        # OpenSearch's hybrid query, with scores normalised and weighted by
        # semantic_ratio; sift fuses where it can't take part: pins, sorts,
        # cursors, collapsing, boosts, and ratios of exactly 0 or 1.
        query = spec.query
        return (
            isinstance(query, Hybrid)
            and 0 < query.semantic_ratio < 1
            and not spec.sort
            and spec.after is None
            and spec.collapse is None
            and not spec.boosts
        )

    def model_fields(self, index: type["Index"]) -> dict[str, Json]:
        return {
            name: spec
            for name, declared in index.get_fields().items()
            if isinstance(declared, VectorField)
            and (spec := model_spec(declared)) is not None
        }

    def engine_embedded(self, index: type["Index"]) -> frozenset[str]:
        # From the fields' options alone: searches and writes ask this, and
        # must not wait on the engine.
        return frozenset(self.model_fields(index))

    def embedding_models(self, index: type["Index"]) -> dict[str, str]:
        return {
            name: self.model_id(spec) for name, spec in self.model_fields(index).items()
        }

    def model_id(self, spec: Json, *, deploy: bool = False) -> str:
        """The id of a deployed model: given, or found once and remembered.

        Only ``setup()`` passes ``deploy``, registering and deploying a model
        that isn't yet (which can take minutes); searches just look it up.
        """
        if "model_id" in spec:
            return str(spec["model_id"])
        key = (str(spec["name"]), str(spec["version"]))
        if key not in self._models:
            self._models[key] = self._deploy(spec) if deploy else self._deployed(spec)
        return self._models[key]

    def _find_model(self, spec: Json) -> tuple[str | None, bool]:
        """A registered model's id (None if there's none) and whether it's
        deployed; a deployed one is preferred."""
        found = self._ml(
            "POST",
            "/models/_search",
            {"query": {"term": {"name.keyword": spec["name"]}}, "size": 100},
        )
        model_id = None
        for hit in found["hits"]["hits"]:
            source = hit["_source"]
            if "chunk_number" in source:
                continue  # a piece of a model's file, not a model
            model_id = hit["_id"]
            if source.get("model_state") == "DEPLOYED":
                return model_id, True
        return model_id, False

    def _deployed(self, spec: Json) -> str:
        model_id, deployed = self._find_model(spec)
        if model_id is None or not deployed:
            raise ConfigurationError(
                f"OpenSearch hasn't deployed the model {spec['name']!r}: run "
                "`sift setup` (or backend.setup(index)) to register and deploy it."
            )
        return model_id

    def _ml(self, method: str, path: str, body: Json | None = None) -> Json:
        return self.client.transport.perform_request(
            method, f"/_plugins/_ml{path}", body=body
        )

    def _deploy(self, spec: Json) -> str:
        model_id, deployed = self._find_model(spec)
        if deployed:
            assert model_id is not None
            return model_id
        if model_id is None:
            task = self._ml(
                "POST",
                "/models/_register?deploy=true",
                {
                    "name": spec["name"],
                    "version": spec["version"],
                    "model_format": spec.get("model_format", "TORCH_SCRIPT"),
                },
            )
            model_id = self._wait_for_task(task["task_id"])["model_id"]
        else:
            self._ml("POST", f"/models/{model_id}/_deploy")
        self._wait_for_model(model_id)
        return model_id

    def _wait_for_task(self, task_id: str) -> Json:
        deadline = time.monotonic() + self.model_timeout
        while True:
            task = self._ml("GET", f"/tasks/{task_id}")
            if task.get("state") == "COMPLETED":
                return task
            if task.get("state") in ("FAILED", "COMPLETED_WITH_ERROR"):
                raise ConfigurationError(
                    f"OpenSearch couldn't load the model: {task.get('error')}"
                )
            if time.monotonic() > deadline:
                raise ConfigurationError(
                    "Timed out waiting for OpenSearch to load the model."
                )
            time.sleep(1)

    def _wait_for_model(self, model_id: str) -> None:
        deadline = time.monotonic() + self.model_timeout
        while self._ml("GET", f"/models/{model_id}").get("model_state") != "DEPLOYED":
            if time.monotonic() > deadline:
                raise ConfigurationError(
                    f"Timed out waiting for OpenSearch to deploy model {model_id}."
                )
            time.sleep(1)

    def pipeline_name(self, index: type["Index"]) -> str:
        return f"{self.alias_name(index)}-sift-embed"

    def ensure_pipeline(self, index: type["Index"]) -> None:
        """The ingest pipeline that embeds each document's text.

        A document written again with the same text keeps its vector, from
        OpenSearch 3 on. That compares the text, not the model: after a change
        of model everything is embedded again, until a rebuild has made an
        index with vectors of the new one alone.
        """
        models = {
            name: self.model_id(spec, deploy=True)
            for name, spec in self.model_fields(index).items()
        }
        if not models:
            return
        kept = self._embedded_with(index, models) if self._can_skip() else {}
        processors = []
        for name, model in models.items():
            embedding: Json = {
                "model_id": model,
                "field_map": {text_attribute(name): name},
            }
            if kept.get(name) == model:
                embedding["skip_existing"] = True
            processors.append({"text_embedding": embedding})
        self.client.ingest.put_pipeline(
            id=self.pipeline_name(index), body={"processors": processors}
        )

    def _can_skip(self) -> bool:
        """Whether the server knows ``skip_existing``; older ones refuse a
        pipeline with it."""
        version = self.client.info()["version"]["number"]
        return int(version.partition(".")[0]) >= 3

    def _embedded_with(
        self, index: type["Index"], models: dict[str, str]
    ) -> dict[str, str]:
        """The model that made the vectors of each field in the live index;
        ``models`` where there is no index yet."""
        try:
            found = self.client.indices.get_mapping(index=self.alias_name(index))
        except NotFoundError:
            return models
        (live,) = found.values()
        return live["mappings"].get("_meta", {}).get(MODELS_META, {})

    def create_physical_index(self, index: type["Index"]) -> str:
        self.ensure_pipeline(index)
        name = super().create_physical_index(index)
        if models := self.embedding_models(index):
            # Not in mapping_for(): setup() sends that to the live index too,
            # whose vectors a change of model leaves as they are.
            self.client.indices.put_mapping(
                index=name, body={"_meta": {MODELS_META: models}}
            )
        return name

    def setup(self, index: type["Index"]) -> None:
        self.ensure_pipeline(index)
        super().setup(index)

    def mapping_for(self, index: type["Index"]) -> Json:
        dims = {}
        for name, spec in self.model_fields(index).items():
            declared = index.get_field(name)
            assert isinstance(declared, VectorField)
            size = spec.get("dims") or declared._dims
            if size is None:
                raise ConfigurationError(
                    f"{index._meta.name}.{name}: declare dims= to match the model "
                    "OpenSearch embeds it with."
                )
            dims[name] = int(size)
        return mapping_for(index, self.family, self.vector_mapping, dims)

    def sources_for(self, index: type["Index"], docs: list[Document]) -> list[Json]:
        found = super().sources_for(index, docs)
        embedded = list(self.model_fields(index))
        for source in found:
            for name in embedded:
                if isinstance(source.get(name), str):
                    # The ingest pipeline embeds this text into the vector field.
                    source[text_attribute(name)] = source.pop(name)
        return found

    def open_snapshot(self, alias: str, keep_alive: str) -> str:
        response = self.client.create_pit(
            index=alias, params={"keep_alive": keep_alive}
        )
        return response["pit_id"]

    def close_snapshot(self, snapshot: Snapshot) -> None:
        if snapshot.id is not None:
            self.client.delete_pit(body={"pit_id": [snapshot.id]})
