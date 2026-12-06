"""Elasticsearch 9 backend (``pip install django-sift[elasticsearch]``).

``Search.native()`` hooks receive an ``elasticsearch.dsl.Search`` and return
a modified copy, so the whole DSL (and anything it can't express, via
``.extra()``) stays reachable. ``backend.client`` is the native client.

    SEARCH_BACKENDS = {
        "default": {
            "BACKEND": "sift.backends.elasticsearch.ElasticsearchBackend",
            "OPTIONS": {
                "hosts": ["http://localhost:9200"],
                "index_prefix": "myproject-",
                "client": {"api_key": "..."},
            },
        },
    }

See ``esfamily`` for the behaviour shared with OpenSearch.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from elasticsearch import (
    AsyncElasticsearch,
    BadRequestError,
    Elasticsearch,
    NotFoundError,
)
from elasticsearch import helpers as es_helpers
from elasticsearch.dsl import Search

from sift.backends.base.loops import PerLoop
from sift.backends.esfamily.base import (
    ESFamilyBackend,
    Json,
    expired_snapshot,
    has_vectors,
)
from sift.exceptions import ConfigurationError
from sift.query.cursor import Snapshot

if TYPE_CHECKING:
    from sift.schema.index import Index


class ElasticsearchBackend(ESFamilyBackend):
    family = "elasticsearch"
    native_pinned = True  # the `pinned` query; OpenSearch emulates it

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self._client: Elasticsearch | None = None
        self._async_clients: PerLoop[AsyncElasticsearch] = PerLoop(
            lambda: AsyncElasticsearch(self.hosts, **self.client_options)
        )

    @property
    def client(self) -> Elasticsearch:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = Elasticsearch(self.hosts, **self.client_options)
        return self._client

    @property
    def async_client(self) -> AsyncElasticsearch:
        return self._async_clients.get()

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        # The async client must be closed from its own event loop; drop it so
        # a new one binds to the next loop.
        self._async_clients.clear()

    def settings_for(self, index: type["Index"]) -> Json:
        settings = super().settings_for(index)
        # Elasticsearch 9 leaves vectors out of _source by default, which
        # would drop them from hit.doc; keep them unless configured otherwise.
        if has_vectors(index):
            return {"index.mapping.exclude_source_vectors": False, **settings}
        return settings

    def request_object(self, body: Json) -> Search:
        return Search.from_dict(body)

    def request_body(self, request: Search) -> Json:
        return request.to_dict()

    def create_index(self, name: str, mapping: Json, settings: Json) -> None:
        self.client.indices.create(
            index=name, mappings=mapping, settings=settings or None
        )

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
            self.client.indices.put_mapping(index=alias, **mapping)
        except BadRequestError as exc:
            raise ConfigurationError(
                f"The mapping of {alias!r} can't be changed in place ({exc.message}). "
                "Run `manage.py sift rebuild` to apply it."
            ) from exc

    def update_aliases(self, actions: list[Json]) -> None:
        self.client.indices.update_aliases(actions=actions)

    def delete_index(self, name: str) -> None:
        self.client.indices.delete(index=name, ignore_unavailable=True)

    def refresh(self, name: str) -> None:
        self.client.indices.refresh(index=name)

    def bulk(self, actions: list[Json], *, raise_on_error: bool) -> int:
        succeeded, _errors = es_helpers.bulk(
            self.client, actions, raise_on_error=raise_on_error
        )
        return succeeded

    def delete_all(self, alias: str) -> int:
        response = self.client.delete_by_query(
            index=alias,
            query={"match_all": {}},
            conflicts="proceed",
            refresh=True,
            ignore_unavailable=True,
        )
        return response.get("deleted", 0)

    def explain_request(self, body: Json) -> Json:
        return self.client.indices.analyze(**body).body

    def analyze_text(self, alias: str, field: str, text: str) -> list[str]:
        response = self.client.indices.analyze(index=alias, field=field, text=text)
        return [token["token"] for token in response["tokens"]]

    def search(self, alias: str, body: Json) -> Json:
        return self.client.search(index=alias, body=body).body

    async def asearch(self, alias: str, body: Json) -> Json:
        return (await self.async_client.search(index=alias, body=body)).body

    def open_snapshot(self, alias: str, keep_alive: str) -> str:
        return self.client.open_point_in_time(index=alias, keep_alive=keep_alive)["id"]

    def search_snapshot(self, body: Json) -> Json:
        try:
            return self.client.search(body=body).body
        except NotFoundError as error:
            raise expired_snapshot() from error

    async def asearch_snapshot(self, body: Json) -> Json:
        try:
            return (await self.async_client.search(body=body)).body
        except NotFoundError as error:
            raise expired_snapshot() from error

    def close_snapshot(self, snapshot: Snapshot) -> None:
        if snapshot.id is not None:
            self.client.close_point_in_time(id=snapshot.id)
