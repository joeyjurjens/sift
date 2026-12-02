import pytest

import sift
from sift import indexing
from sift.embedders import CachedEmbedder, FunctionEmbedder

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


def test_search_by_text():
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


def test_misconfigurations_fail_early():
    with pytest.raises(ValueError, match="needs an embedder"):
        sift.VectorField(dims=3, embed_from=["title"])
    with pytest.raises(ValueError, match="3-dimensional"):
        sift.VectorField(dims=4, embedder=embedder)
    with pytest.raises(ValueError, match="no embedder"):
        sift.VectorField(dims=3).nearest_text("x")
