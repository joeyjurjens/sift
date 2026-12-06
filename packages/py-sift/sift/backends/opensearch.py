"""OpenSearch 2/3 backend (``pip install django-sift[opensearch]``).

``Search.native()`` hooks receive an ``opensearchpy.helpers.search.Search``
and return a modified copy. ``backend.client`` is the native client; pass
e.g. AWS SigV4 auth through ``OPTIONS["client"]``.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.opensearch.OpenSearchBackend",
            "OPTIONS": {"hosts": ["http://localhost:9200"], "index_prefix": "myproject-"},
        },
    }

See ``esfamily`` for the behaviour shared with Elasticsearch.
"""

import time
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from opensearchpy import AsyncOpenSearch, NotFoundError, OpenSearch, RequestError
from opensearchpy import helpers as os_helpers
from opensearchpy.helpers.query import Query
from opensearchpy.helpers.search import Search

from sift.backends.base.features import Feature
from sift.backends.base.loops import PerLoop
from sift.backends.esfamily.base import (
    ESFamilyBackend,
    Json,
    expired_snapshot,
    has_vectors,
    mapping_for,
)
from sift.exceptions import ConfigurationError
from sift.query.cursor import Snapshot
from sift.query.nodes import Hybrid
from sift.schema.fields import VectorField
from sift.schema.index import Document

if TYPE_CHECKING:
    from sift.query.search import SearchSpec
    from sift.schema.index import Index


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


class OpenSearchBackend(ESFamilyBackend):
    """OpenSearch; vector fields with ``options={"opensearch": {"model": ...}}``
    are embedded by OpenSearch's ML Commons (an ingest pipeline at indexing,
    ``neural`` queries at search time)."""

    family = "opensearch"
    # Pins are emulated with constant scores (native_pinned is False).
    features = replace(
        ESFamilyBackend.features,
        supported=ESFamilyBackend.features.supported - {Feature.PINNED},
        emulated=ESFamilyBackend.features.emulated | {Feature.PINNED},
    )

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self._client: OpenSearch | None = None
        self._async_clients: PerLoop[AsyncOpenSearch] = PerLoop(
            lambda: AsyncOpenSearch(self.hosts, **self.client_options)
        )
        self.model_timeout: float = float(self.options.get("model_timeout", 600))
        self._models: dict[tuple[str, str], str] = {}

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
        """The ingest pipeline that embeds each document's text."""
        models = {
            name: self.model_id(spec, deploy=True)
            for name, spec in self.model_fields(index).items()
        }
        if not models:
            return
        processors = [
            {
                "text_embedding": {
                    "model_id": model,
                    "field_map": {text_attribute(name): name},
                }
            }
            for name, model in models.items()
        ]
        self.client.ingest.put_pipeline(
            id=self.pipeline_name(index), body={"processors": processors}
        )

    def create_physical_index(self, index: type["Index"]) -> str:
        self.ensure_pipeline(index)
        return super().create_physical_index(index)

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
        return mapping_for(index, self.family, dims)

    def source_for(self, index: type["Index"], doc: Document) -> Json:
        source = super().source_for(index, doc)
        for name in self.model_fields(index):
            if isinstance(source.get(name), str):
                # The ingest pipeline embeds this text into the vector field.
                source[text_attribute(name)] = source.pop(name)
        return source

    @property
    def client(self) -> OpenSearch:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = OpenSearch(self.hosts, **self.client_options)
        return self._client

    @property
    def async_client(self) -> AsyncOpenSearch:
        return self._async_clients.get()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        # The async client must be closed from its own event loop; drop it so
        # a new one binds to the next loop.
        self._async_clients.clear()

    def request_object(self, body: Json) -> Search:
        return Search.from_dict(body)

    def request_body(self, request: Search) -> Json:
        return request.to_dict()

    def create_index(self, name: str, mapping: Json, settings: Json) -> None:
        body: Json = {"mappings": mapping}
        if settings:
            body["settings"] = settings
        self.client.indices.create(index=name, body=body)

    def alias_exists(self, alias: str) -> bool:
        return bool(self.client.indices.exists_alias(name=alias))

    def alias_indices(self, alias: str) -> list[str]:
        try:
            return list(self.client.indices.get_alias(name=alias))
        except NotFoundError:
            return []

    def put_alias(self, index: str, alias: str) -> None:
        self.client.indices.put_alias(index=index, name=alias)

    def put_mapping(self, alias: str, mapping: Json) -> None:
        try:
            self.client.indices.put_mapping(index=alias, body=mapping)
        except RequestError as exc:
            raise ConfigurationError(
                f"The mapping of {alias!r} can't be changed in place ({exc.error}). "
                "Run `manage.py sift rebuild` to apply it."
            ) from exc

    def update_aliases(self, actions: list[Json]) -> None:
        self.client.indices.update_aliases(body={"actions": actions})

    def delete_index(self, name: str) -> None:
        self.client.indices.delete(index=name, ignore_unavailable=True)

    def refresh(self, name: str) -> None:
        self.client.indices.refresh(index=name)

    def bulk(self, actions: list[Json], *, raise_on_error: bool) -> int:
        succeeded, _errors = os_helpers.bulk(
            self.client, actions, raise_on_error=raise_on_error
        )
        return succeeded

    def delete_all(self, alias: str) -> int:
        response = self.client.delete_by_query(
            index=alias,
            body={"query": {"match_all": {}}},
            conflicts="proceed",
            refresh=True,
            ignore_unavailable=True,
        )
        return response.get("deleted", 0)

    def explain_request(self, body: Json) -> Json:
        return self.client.indices.analyze(body=body)

    def analyze_text(self, alias: str, field: str, text: str) -> list[str]:
        response = self.client.indices.analyze(
            index=alias, body={"field": field, "text": text}
        )
        return [token["token"] for token in response["tokens"]]

    def search(self, alias: str, body: Json) -> Json:
        return self.client.search(index=alias, body=body)

    async def asearch(self, alias: str, body: Json) -> Json:
        return await self.async_client.search(index=alias, body=body)

    def open_snapshot(self, alias: str, keep_alive: str) -> str:
        response = self.client.create_pit(
            index=alias, params={"keep_alive": keep_alive}
        )
        return response["pit_id"]

    def search_snapshot(self, body: Json) -> Json:
        try:
            return self.client.search(body=body)
        except NotFoundError as error:
            raise expired_snapshot() from error

    async def asearch_snapshot(self, body: Json) -> Json:
        try:
            return await self.async_client.search(body=body)
        except NotFoundError as error:
            raise expired_snapshot() from error

    def close_snapshot(self, snapshot: Snapshot) -> None:
        if snapshot.id is not None:
            self.client.delete_pit(body={"pit_id": [snapshot.id]})
