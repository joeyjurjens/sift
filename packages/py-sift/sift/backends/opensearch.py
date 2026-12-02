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

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from opensearchpy import AsyncOpenSearch, NotFoundError, OpenSearch, RequestError
from opensearchpy import helpers as os_helpers
from opensearchpy.helpers.search import Search

from sift.backends.esfamily.base import (
    ESFamilyBackend,
    Json,
    expired_snapshot,
    has_vectors,
)
from sift.exceptions import ConfigurationError
from sift.query.cursor import Snapshot

if TYPE_CHECKING:
    from sift.index import Index


class OpenSearchBackend(ESFamilyBackend):
    family = "opensearch"

    def __init__(self, alias: str, params: Mapping[str, Any]) -> None:
        super().__init__(alias, params)
        self._client: OpenSearch | None = None
        self._async_client: AsyncOpenSearch | None = None

    def settings_for(self, index: type["Index"]) -> Json:
        # Vector fields need the k-NN plugin enabled on the index.
        settings = super().settings_for(index)
        if has_vectors(index):
            return {**settings, "index.knn": True}
        return settings

    @property
    def client(self) -> OpenSearch:
        """The native client, for anything sift doesn't cover."""
        if self._client is None:
            self._client = OpenSearch(self.hosts, **self.client_options)
        return self._client

    @property
    def async_client(self) -> AsyncOpenSearch:
        if self._async_client is None:
            self._async_client = AsyncOpenSearch(self.hosts, **self.client_options)
        return self._async_client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
        # The async client must be closed from its own event loop; drop it so
        # a new one binds to the next loop.
        self._async_client = None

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
