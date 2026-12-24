import asyncio

import httpx
import pytest

from python_sift.backends.elasticsearch import ElasticsearchBackend
from python_sift.backends.opensearch import OpenSearchBackend
from python_sift.backends.solr import SolrBackend
from python_sift.backends.typesense.results import checked
from python_sift.exceptions import BackendError
from python_sift.testing import ConformancePlaceIndex as Place


@pytest.mark.parametrize("engine", [ElasticsearchBackend, OpenSearchBackend])
@pytest.mark.parametrize(
    "response",
    [{"timed_out": True}, {"_shards": {"failed": 1}}, {"terminated_early": True}],
)
def test_partial_hits_are_not_search_results(engine, response, monkeypatch):
    backend = engine("test", {})
    monkeypatch.setattr(backend, "search", lambda alias, body: response)
    with pytest.raises(BackendError):
        backend.execute(Place, Place.search().spec)


def test_failed_initial_snapshot_releases_rotated_id(monkeypatch):
    backend = ElasticsearchBackend("test", {})
    closed = []

    async def partial(body):
        return {"timed_out": True, "pit_id": "rotated"}

    monkeypatch.setattr(backend, "open_snapshot", lambda alias, keep_alive: "first")
    monkeypatch.setattr(
        backend, "close_snapshot", lambda snapshot: closed.append(snapshot.id)
    )
    monkeypatch.setattr(backend, "_asearch_snapshot", partial)
    with pytest.raises(BackendError, match="timed out"):
        asyncio.run(backend.aexecute(Place, Place.search().snapshot().spec))
    assert closed == ["rotated"]


@pytest.mark.parametrize("flag", [True, "omitted"])
def test_solr_refuses_partial_or_omitted_results(flag):
    response = httpx.Response(200, json={"responseHeader": {"partialResults": flag}})
    with pytest.raises(BackendError, match="partial"):
        SolrBackend._checked(response)


def test_typesense_refuses_cutoffs_in_secondary_queries():
    with pytest.raises(BackendError, match="timed out"):
        checked({"results": [{"found": 2}, {"search_cutoff": True}]})
