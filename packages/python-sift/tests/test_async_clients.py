import asyncio

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from python_sift.backends.meilisearch import MeilisearchBackend
from python_sift.backends.postgres import PostgresBackend
from python_sift.backends.solr import SolrBackend
from python_sift.backends.sql.connection import EngineConnection
from python_sift.backends.typesense import TypesenseBackend


@pytest.mark.parametrize(
    "backend_type", [MeilisearchBackend, SolrBackend, TypesenseBackend]
)
def test_async_close_releases_only_the_calling_loops_pool(backend_type):
    backend = backend_type("test", {"OPTIONS": {"api_key": "test"}})

    async def client():
        return backend.async_client

    def closed(current):
        if isinstance(backend, TypesenseBackend):
            return current.api_call._client.is_closed
        return current.is_closed

    with asyncio.Runner() as first, asyncio.Runner() as second:
        one = first.run(client())
        two = second.run(client())
        assert one is not two
        first.run(backend.aclose())
        assert closed(one) and not closed(two)
        assert second.run(client()) is two
        second.run(backend.aclose())
        assert closed(two)


@pytest.mark.parametrize("owned", [True, False])
def test_async_close_disposes_only_pools_created_by_sift(owned):
    url = "postgresql+psycopg://localhost/test"
    options = {"url": url}
    if owned:
        options["async_url"] = url
    else:
        options["async_engine"] = create_async_engine(url)
    backend = PostgresBackend("test", {"OPTIONS": options})

    async def check():
        connection = backend.connection
        assert isinstance(connection, EngineConnection)
        assert connection.async_engines is not None
        engine = connection.async_engines()
        pool = engine.pool
        await backend.aclose()
        assert (engine.pool is not pool) is owned
        if not owned:
            await engine.dispose()

    asyncio.run(check())
