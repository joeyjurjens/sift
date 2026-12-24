"""``indexing.refresh(unchanged=True)``: documents written again keep the
vectors that still belong to their text, on every engine."""

import asyncio
import copy
import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

import python_sift as sift
from python_sift import indexing
from python_sift.backends.base.handler import backends
from python_sift.query.nodes import DocumentIds
from python_sift.schema import popularity
from python_sift.schema.embedders import FunctionEmbedder
from python_sift.testing.fixtures import ENGINES

embedded: list[str] = []
"""Every text given to the embedder."""
objects: dict[str, dict[str, Any]] = {}
"""What the indexes are fed from, by id."""


def _embed(texts: list[str]) -> list[list[float]]:
    embedded.extend(texts)
    return [[float(len(text)), 1 / (1 + len(text)), 1.0] for text in texts]


EMBEDDER = FunctionEmbedder(_embed, dims=3)


class Maker(sift.Object):
    name = sift.KeywordField(filterable=True)


class Size(sift.Object):
    label = sift.KeywordField(filterable=True)
    stock = sift.IntegerField(filterable=True)


class Stored(sift.Index, abstract=True):
    title = sift.TextField()
    body = sift.TextField(null=True)
    price = sift.DecimalField(filterable=True)
    rating = sift.FloatField(null=True, filterable=True)
    in_stock = sift.BooleanField(filterable=True)
    released = sift.DateField(filterable=True)
    updated = sift.DateTimeField(filterable=True)
    tags = sift.ListField(sift.KeywordField(), filterable=True)
    place = sift.GeoPointField(null=True, filterable=True)
    maker = sift.ObjectField(Maker)
    sizes = sift.NestedField(Size)
    popularity = sift.PopularityField()

    @classmethod
    def load_objects(cls, ids):
        return [copy.deepcopy(objects[i]) for i in ids if i in objects]


class FromFields(Stored):
    """Its text is made of fields the index stores."""

    meaning = sift.VectorField(
        embedder=EMBEDDER,
        embed_from=["title", "body", "price", "updated", "tags"],
        null=True,
    )

    class Meta:
        name = "test_stored_vectors_fields"


class FromHook(Stored):
    """Its text is made in code, from something the index doesn't store."""

    meaning = sift.VectorField(embedder=EMBEDDER, null=True)

    def prepare_meaning(self, obj):
        return f"{obj['title']} {obj['secret']}"

    class Meta:
        name = "test_stored_vectors_hook"


def thing(number: int) -> dict[str, Any]:
    return {
        "id": str(number),
        "title": f"Thing {number}",
        "body": "" if number == 1 else "Long and useful",
        "price": Decimal("19.90"),
        "rating": None if number == 1 else 4.3,
        "in_stock": True,
        "released": dt.date(2026, 5, 1),
        "updated": dt.datetime(
            2026, 5, 1, 9, 30, tzinfo=dt.timezone(dt.timedelta(hours=2))
        ),
        "tags": ["a", "b"] if number % 2 else [],
        "place": sift.GeoPoint(52.37, 4.9),
        "maker": {"name": "Acme"},
        "sizes": [{"label": "S", "stock": 3}, {"label": "M", "stock": 0}],
        "secret": "sauce",
    }


scores: dict[str, float] = {}


@pytest.fixture(autouse=True)
def three_things():
    before = popularity.source
    popularity.use(lambda index, ids: {i: scores[i] for i in ids if i in scores})
    objects.clear()
    objects.update({str(n): thing(n) for n in (1, 2, 3)})
    scores.clear()
    embedded.clear()
    yield
    popularity.use(before)


def use_sqlite(search_backends: dict[str, Any], alias: str = "sqlite") -> None:
    search_backends[alias] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {
            "engine": sa.create_engine(
                "sqlite://",
                poolclass=StaticPool,
                connect_args={"check_same_thread": False},
            )
        },
    }


@pytest.fixture(
    params=[
        "memory",
        "sqlite",
        *(pytest.param(name, marks=pytest.mark.containers) for name in ENGINES),
    ]
)
def alias(request: pytest.FixtureRequest, search_backends: dict[str, Any]) -> str:
    use_sqlite(search_backends)
    if request.param in ENGINES:
        request.getfixturevalue(f"{request.param}_backend")
        if request.param == "postgres":
            search_backends["postgres"]["OPTIONS"]["vectors"] = True
    return "default" if request.param == "memory" else request.param


def index_things(index: type[sift.Index], *aliases: str) -> None:
    for result in indexing.rebuild(index, list(objects.values()), using=aliases):
        result.wait()
    embedded.clear()


def refresh(index: type[sift.Index], *aliases: str) -> None:
    ids = ["1", "2", "3"]
    for result in indexing.refresh(index, ids, using=aliases, unchanged=True):
        result.wait()


def nearest(index: type[sift.Index], alias: str, text_length: int) -> str:
    vector = [text_length, 1 / (1 + text_length), 1.0]
    query = index.field("meaning").nearest(vector, k=1)
    return index.search(query).using(alias).cache(False).execute().hits[0].id


def scored(index: type[sift.Index], alias: str) -> dict[str, float]:
    found = index.search().using(alias).cache(False).execute()
    return {hit.id: hit.doc._data["popularity"] for hit in found}


def test_a_new_score_embeds_nothing(alias):
    index_things(FromFields, alias)
    scores.update({"1": 0.5, "2": 0.25})
    refresh(FromFields, alias)
    assert embedded == []
    assert scored(FromFields, alias) == {"1": 0.5, "2": 0.25, "3": 0.0}
    objects["2"]["title"] = "A much longer title than the others have"
    refresh(FromFields, alias)
    assert len(embedded) == 1 and embedded[0].startswith("A much longer title")
    assert FromFields.search("longer").using(alias).cache(False).execute().total == 1
    assert nearest(FromFields, alias, len(embedded[0])) == "2", "text and vector agree"


def test_a_hooks_text_is_always_embedded(search_backends):
    """Nothing stored says which text a hook's vector was made from."""
    use_sqlite(search_backends)
    index_things(FromHook, "default", "sqlite")
    refresh(FromHook, "default", "sqlite")
    assert len(embedded) == 3, "once, for both backends"


def test_a_hooks_vector_isnt_kept_from_before_a_save_written_meanwhile(monkeypatch):
    """The save is committed before this refresh reads the object, and its
    document is written after this refresh read the stored vector."""
    index_things(FromHook, "default")
    backend = backends["default"]
    upsert = backend.upsert
    objects["2"]["secret"] = "a new and much longer secret"
    others = []

    def meanwhile(index, docs):
        if not others:
            others.append(True)
            upsert(index, index.prepare_many([objects["2"]]))
        return upsert(index, docs)

    monkeypatch.setattr(backend, "upsert", meanwhile)
    refresh(FromHook, "default")
    text = f"{objects['2']['title']} {objects['2']['secret']}"
    (hit,) = FromHook.search().filter(DocumentIds(("2",))).execute()
    assert hit.doc.meaning == tuple(_embed([text])[0])


class NewModel(FromFields):
    """The same index in code that embeds with another model."""

    meaning = sift.VectorField(
        embedder=FunctionEmbedder(
            lambda texts: [[9.0, 9.0, float(len(text))] for text in texts], dims=3
        ),
        embed_from=["title", "body", "price", "updated", "tags"],
        null=True,
    )

    class Meta(FromFields.Meta):
        name = "test_stored_vectors_fields"


@pytest.mark.parametrize("begins", ["before", "while it writes"])
def test_a_rebuild_with_another_model_never_gets_the_old_ones_vectors(
    alias, monkeypatch, begins
):
    index_things(FromFields, alias)
    backend = backends[alias]
    rebuilds = []

    def begin():
        rebuilds.append(backend.start_rebuild(NewModel))
        docs = backend.prepare_writes(NewModel, NewModel.prepare_many(objects.values()))
        rebuilds[0].upsert(docs).wait()

    if begins == "before":
        begin()
    else:
        upsert = backend.upsert

        def meanwhile(index, docs):
            if not rebuilds:
                begin()
            return upsert(index, docs)

        monkeypatch.setattr(backend, "upsert", meanwhile)
    refresh(NewModel, alias)
    rebuilds[0].promote()
    found = NewModel.search().using(alias).cache(False).execute()
    assert [hit.doc.meaning[:2] for hit in found if hit.doc.meaning] == [(9.0, 9.0)] * 3


def test_an_embedder_isnt_asked_again_for_a_second_backend(search_backends):
    use_sqlite(search_backends)
    index_things(FromFields, "default", "sqlite")
    objects["1"]["title"] = "Changed"
    refresh(FromFields, "default", "sqlite")
    assert len(embedded) == 1


def test_a_document_the_index_doesnt_have_is_embedded(search_backends):
    del objects["3"]
    index_things(FromFields, "default")
    objects["3"] = thing(3)
    refresh(FromFields, "default")
    assert [text.split("\n")[0] for text in embedded] == ["Thing 3"]


def test_an_engine_that_keeps_its_vectors_gets_new_ones(monkeypatch):
    index_things(FromFields, "default")
    backend = backends["default"]
    execute = type(backend)._execute

    def without_vectors(self, index, spec):
        results = execute(self, index, spec)
        for hit in results.hits:
            hit.doc._data["meaning"] = None
        return results

    monkeypatch.setattr(type(backend), "_execute", without_vectors)
    refresh(FromFields, "default")
    assert len(embedded) == 3
    monkeypatch.undo()
    assert nearest(FromFields, "default", len(embedded[0])) == "1"


def test_a_vector_of_another_model_is_replaced(monkeypatch):
    index_things(FromFields, "default")
    for data in backends["default"].documents(FromFields).values():  # ty: ignore[missing-attribute]
        data["meaning"] = (1.0, 2.0)
    monkeypatch.setattr(FromFields.meaning, "_dims", 3)
    refresh(FromFields, "default")
    assert len(embedded) == 3


def test_an_emptied_text_loses_its_vector():
    index_things(FromHook, "default")

    class Emptied(FromHook):
        def prepare_meaning(self, obj):
            return None

        class Meta(FromHook.Meta):
            name = "test_stored_vectors_hook"

    refresh(Emptied, "default")
    assert embedded == []
    found = Emptied.search().execute()
    assert [hit.doc.meaning for hit in found] == [None] * 3


@pytest.mark.parametrize("index", [FromFields, FromHook])
@pytest.mark.parametrize("moment", ["before reading vectors", "after reading them"])
def test_a_save_meanwhile_is_never_overwritten(index, moment, monkeypatch):
    """Another process saves and indexes an object between this one reading
    it and writing its document."""
    index_things(index, "default")
    backend = backends["default"]
    name = "execute" if moment.startswith("before") else "upsert"
    original = getattr(backend, name)
    saved = []

    def meanwhile(*args):
        if not saved:
            saved.append(True)
            objects["2"].update(title="Saved meanwhile", secret="changed")
            backend.upsert(index, index.prepare_many([objects["2"]]))
        return original(*args)

    monkeypatch.setattr(backend, name, meanwhile)
    refresh(index, "default")
    (hit,) = index.search("meanwhile").execute()
    assert hit.id == "2"
    text = index.prepare_many([objects["2"]], embed=False)[0].data["meaning"]
    assert hit.doc.meaning == tuple(_embed([text])[0])
    embedded.clear()
    refresh(index, "default")
    if index is FromFields:
        assert embedded == [], "one saved while it's written is settled"


def test_an_object_deleted_meanwhile_stays_gone(monkeypatch):
    index_things(FromFields, "default")
    backend = backends["default"]
    upsert = backend.upsert

    def meanwhile(index, docs):
        if objects.pop("2", None):
            backend.delete(index, ["2"])
        return upsert(index, docs)

    monkeypatch.setattr(backend, "upsert", meanwhile)
    refresh(FromFields, "default")
    assert set(scored(FromFields, "default")) == {"1", "3"}


def test_async_refreshes_keep_vectors_too():
    index_things(FromFields, "default")
    scores["1"] = 1.0
    asyncio.run(indexing.arefresh(FromFields, ["1", "2", "3"], unchanged=True))
    assert embedded == []
    assert scored(FromFields, "default")["1"] == 1.0


def test_partitions_keep_their_own_vectors():
    class Split(FromFields):
        class Meta(FromFields.Meta):
            name = "test_stored_vectors_split"
            partitions = sift.Partitions(("a", "b"))

    index_things(Split, "default")
    scores["1"] = 1.0
    refresh(Split, "default")
    assert embedded == []
    assert scored(Split.in_partition("b"), "default")["1"] == 1.0


def test_a_plain_refresh_embeds_as_before():
    index_things(FromFields, "default")
    indexing.refresh(FromFields, ["1"])
    assert len(embedded) == 1


def test_each_backend_keeps_its_own_models_vectors(search_backends):
    """One backend rebuilt with another model, the other not yet."""
    use_sqlite(search_backends)
    index_things(FromFields, "default")
    for result in indexing.rebuild(NewModel, list(objects.values()), using=["sqlite"]):
        result.wait()

    def vectors(alias: str) -> dict[str, Any]:
        found = NewModel.search().using(alias).cache(False).execute()
        return {hit.id: hit.doc.meaning for hit in found}

    before = {alias: vectors(alias) for alias in ("default", "sqlite")}
    scores["1"] = 1.0
    for aliases in (("default", "sqlite"), ("sqlite", "default")):
        refresh(NewModel, *aliases)
        assert {alias: vectors(alias) for alias in aliases} == before
