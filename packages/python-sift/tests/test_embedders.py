import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.exceptions import ConfigurationError
from python_sift.schema.embedders import (
    CachedEmbedder,
    FunctionEmbedder,
    embed_documents,
)

WORDS = ("sea", "forest", "city")
calls: list[list[str]] = []


def embed(texts: list[str]) -> list[list[float]]:
    calls.append(texts)
    return [
        [float(text.lower().count(word)) + 0.01 for word in WORDS] for text in texts
    ]


embedder = FunctionEmbedder(embed, dims=3)


class TripIndex(sift.Index):
    title = sift.TextField()
    body = sift.TextField()
    meaning = sift.VectorField(dims=3, embedder=embedder, embed_from=["title", "body"])

    class Meta:
        name = "trips"


TRIPS = [
    {"id": "1", "title": "Sea and more sea", "body": "waves"},
    {"id": "2", "title": "Deep forest", "body": "trees in the forest"},
    {"id": "3", "title": "City lights", "body": "near the sea"},
]


@pytest.fixture(autouse=True)
def trips():
    calls.clear()
    indexing.update(TripIndex, TRIPS)


def test_documents_are_embedded_in_one_batch():
    assert len(calls) == 1 and len(calls[0]) == 3
    assert calls[0][0] == "Sea and more sea\nwaves"


def test_text_is_embedded_to_search_by_meaning():
    hits = TripIndex.search().query(TripIndex.meaning.nearest_text("by the sea", k=2))
    assert [hit.id for hit in hits.execute()] == ["1", "3"]


def test_prepare_hook_may_return_text():
    class NoteIndex(sift.Index):
        text = sift.TextField()
        meaning = sift.VectorField(dims=3, embedder=embedder)

        class Meta:
            name = "notes"

        def prepare_meaning(self, obj):
            return obj["text"].upper()

    doc = NoteIndex.prepare({"id": "n", "text": "forest"})
    assert doc.data["meaning"] == (0.01, 1.01, 0.01)


def test_cached_embedder_remembers_queries():
    cached = CachedEmbedder(embedder, size=2)
    calls.clear()
    cached.embed(["sea"])
    cached.embed(["sea"])
    assert calls == [["sea"]]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_vectors_are_rejected_before_search_or_indexing(value, monkeypatch):
    vector = (1, value, 0)
    with pytest.raises(sift.FieldError, match="finite"):
        TripIndex.meaning.nearest(vector)
    monkeypatch.setattr(embedder, "embed", lambda texts: [vector] * len(texts))
    with pytest.raises(sift.DocumentError, match="finite"):
        TripIndex.prepare(TRIPS[0])
    with pytest.raises(sift.FieldError, match="finite"):
        TripIndex.search().query(TripIndex.meaning.nearest_text("waves")).execute()


@pytest.mark.parametrize("size", [0, -1, 1.5, True, float("nan")])
def test_vector_dimensions_and_neighbour_counts_are_positive_integers(size):
    with pytest.raises(ConfigurationError, match="positive integer"):
        sift.VectorField(dims=size)
    with pytest.raises(sift.FieldError, match="positive integer"):
        TripIndex.meaning.nearest_text("waves", k=size)
    with pytest.raises(sift.FieldError, match="positive integer"):
        TripIndex.meaning.nearest((1, 0, 0), k=size)


def test_misconfigurations_fail_early():
    with pytest.raises(ConfigurationError, match="needs dims"):
        sift.VectorField()
    with pytest.raises(ConfigurationError, match="3-dimensional"):
        sift.VectorField(dims=4, embedder=embedder)


def test_text_without_any_embedder_fails_when_used():
    class BareIndex(sift.Index):
        title = sift.TextField()
        meaning = sift.VectorField(embed_from=["title"])

        class Meta:
            name = "bare"

    with pytest.raises(sift.ConfigurationError, match="no Python embedder"):
        indexing.update(BareIndex, [{"id": "1", "title": "sea"}])
    with pytest.raises(sift.ConfigurationError, match="no Python embedder"):
        BareIndex.search().query(BareIndex.meaning.nearest_text("sea")).execute()
    with pytest.raises(sift.ConfigurationError, match="has no dims"):
        BareIndex.meaning.dims


def test_cache_embeds_a_batch_larger_than_itself_once():
    seen: list[list[str]] = []

    def counting(texts: list[str]) -> list[list[float]]:
        seen.append(list(texts))
        return [[float(len(text)), 0.0, 1.0] for text in texts]

    cached = CachedEmbedder(FunctionEmbedder(counting, dims=3), size=2)
    vectors = cached.embed(["a", "bb", "ccc", "a"])
    assert seen == [["a", "bb", "ccc"]]
    assert [vector[0] for vector in vectors] == [1.0, 2.0, 3.0, 1.0]


def test_cache_keeps_the_texts_used_last():
    seen: list[str] = []

    def counting(texts: list[str]) -> list[list[float]]:
        seen.extend(texts)
        return [[1.0, 0.0, 0.0] for _ in texts]

    cached = CachedEmbedder(FunctionEmbedder(counting, dims=3), size=2)
    cached.embed(["sea"])
    cached.embed(["forest"])
    cached.embed(["sea"])  # used again: now the most recent
    cached.embed(["city"])  # evicts "forest", not "sea"
    seen.clear()
    cached.embed(["sea"])
    assert seen == []


def test_documents_keep_their_text_until_written():
    (doc,) = TripIndex.prepare_many([TRIPS[0]], embed=False)
    assert doc.data["meaning"] == "Sea and more sea\nwaves"
    (embedded,) = embed_documents(TripIndex, [doc])
    assert isinstance(embedded.data["meaning"], tuple)
    assert doc.data["meaning"] == "Sea and more sea\nwaves", "the original is unchanged"


def test_opensearch_searches_and_writes_never_deploy_a_model(monkeypatch):
    """Deploying waits up to minutes; only setup() may, never a search or a
    write (or an event loop would block on it)."""
    from python_sift.backends.opensearch import OpenSearchBackend
    from python_sift.testing import ConformanceStoryIndex

    backend = OpenSearchBackend("engine", {})
    asked: list[str] = []

    def ml(method, path, body=None):
        asked.append(path)
        return {"hits": {"hits": []}}

    monkeypatch.setattr(backend, "_ml", ml)
    index = ConformanceStoryIndex
    assert backend.engine_embedded(index) == {"meaning"}
    assert "index.default_pipeline" in backend.settings_for(index)
    assert asked == []
    nearest = index.search().query(index.meaning.nearest_text("cat")).spec
    with pytest.raises(sift.ConfigurationError, match="setup"):
        backend.request(index, nearest)
    assert asked == ["/models/_search"], "looked up, not registered or deployed"
