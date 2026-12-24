"""``PopularityField``: values read for a batch at once, and the lift it
gives text searches unless they say otherwise."""

import asyncio
import math

import pytest

import python_sift as sift
from python_sift import checks, indexing, params
from python_sift.backends.base.handler import backends
from python_sift.exceptions import ConfigurationError
from python_sift.query.ranking import Boost
from python_sift.schema import popularity

SCORES = {"1": 0.0, "2": 1.0, "3": 0.4}
LIFT = Boost("popularity", 0.5)


class Goods(sift.Index):
    title = sift.TextField()
    price = sift.IntegerField(sortable=True)
    vector = sift.VectorField(dims=2)
    popularity = sift.PopularityField()

    class Meta:
        name = "popularity_goods"

    @classmethod
    def get_documents(cls):
        return [
            {"id": n, "title": "Desk lamp", "price": n, "vector": (1.0, n)}
            for n in (1, 2, 3)
        ]


class Quiet(sift.Index):
    title = sift.TextField()
    popularity = sift.PopularityField(boost=0)

    class Meta:
        name = "popularity_quiet"


@pytest.fixture(autouse=True)
def asked():
    """What the source was asked for, per batch."""
    batches: list[tuple[str, list[str]]] = []

    def scores(index, ids):
        batches.append((index._meta.name, list(ids)))
        return {doc_id: SCORES[doc_id] for doc_id in ids if SCORES[doc_id]}

    before = popularity.source
    popularity.use(scores)
    yield batches
    popularity.use(before)


def order(search) -> list[str]:
    return [hit.id for hit in search.execute()]


def test_values_are_read_once_a_batch(asked):
    indexing.rebuild(Goods, batch_size=2)
    assert asked == [
        ("popularity_goods", ["1", "2"]),
        ("popularity_goods", ["3"]),
    ]
    found = {hit.id: hit.doc.popularity for hit in Goods.search().execute()}
    assert found == SCORES, "one the source leaves out is 0"


def test_partitions_ask_for_the_whole_index(asked):
    class Split(sift.Index):
        popularity = sift.PopularityField()

        class Meta:
            name = "popularity_split"
            partitions = sift.Partitions(("a", "b"))

    document = Split.in_partition("b").prepare({"id": 2})
    assert document.data == {"popularity": 1.0}
    assert asked == [("popularity_split", ["2"])]


def test_text_searches_list_popular_matches_first():
    indexing.rebuild(Goods)
    search = Goods.search("lamp")
    assert order(search) == ["2", "3", "1"]
    assert [hit.id for hit in asyncio.run(search.aexecute())] == ["2", "3", "1"]
    scores = [hit.score or 0 for hit in search.execute()]
    assert scores[0] / scores[2] == pytest.approx(1 + 0.5 * math.log(2))
    assert search.rewritten().boosts == search.rewritten().lifts == (LIFT,)
    assert search.without_rewrites().rewritten().boosts == (LIFT,)
    pinned = sift.Pinned(("1",), sift.Match("lamp"))
    assert order(Goods.search(pinned)) == ["1", "2", "3"]


def test_a_search_can_say_what_popularity_does():
    indexing.rebuild(Goods)
    search = Goods.search("lamp")
    own = search.boost(Goods.popularity, weight=3)
    assert own.rewritten().boosts == (Boost("popularity", 3.0),)
    assert own.rewritten().lifts == ()
    tied = search.order_by(sift.score.desc(), Goods.popularity.desc())
    assert tied.rewritten().boosts == ()
    assert order(tied) == ["2", "3", "1"]
    assert order(search.order_by(Goods.popularity.asc())) == ["1", "3", "2"]


def test_other_searches_are_left_alone():
    near = Goods.vector.nearest((1.0, 1.0))
    for search in (
        Goods.search(),
        Goods.search("lamp").order_by(Goods.price.desc()),
        Goods.search("lamp").order_by(Goods.price.desc(), sift.score.desc()),
        Goods.search(near),
        Goods.search().hybrid("lamp", near),
        Quiet.search("lamp"),
    ):
        assert search.rewritten().boosts == ()


def test_an_engine_that_cannot_boost_searches_without(search_backends):
    search_backends["default"] = {
        "BACKEND": "python_sift.backends.memory.MemoryBackend",
        "OPTIONS": {
            "behave_like": "python_sift.backends.meilisearch.MeilisearchBackend"
        },
    }
    backends.close_all()
    assert not checks.check([Goods], backends.__getitem__)
    indexing.rebuild(Goods)
    assert Goods.search("lamp").execute().total == 3


def test_only_fields_with_a_boost_rank():
    assert [f.name for f in popularity.ranking_fields(Goods)] == ["popularity"]
    assert popularity.ranking_fields(Quiet) == ()
    assert [f.name for f in popularity.fields_of(Quiet)] == ["popularity"]


@pytest.mark.parametrize("boost", [-1, 1001, "2", True, float("nan")])
def test_an_impossible_boost_is_refused(boost):
    with pytest.raises(ConfigurationError, match="boost"):
        sift.PopularityField(boost=boost)


def test_without_a_source_the_check_and_indexing_say_so():
    popularity.use(None)
    (issue,) = checks.check([Goods], backends.__getitem__)
    assert issue.id == "sift.E105"
    with pytest.raises(ConfigurationError, match="nothing measuring popularity"):
        Goods.prepare({"id": 1})


def test_generated_forms_offer_the_most_popular_first():
    found = params.SearchParams.for_index(Goods).params["sort"]
    assert isinstance(found, params.Sort)
    names = [name for name in found.options if "popularity" in name]
    assert names == ["-popularity"]
    assert found.labels["-popularity"] == "Most popular"


def test_a_field_the_live_index_lacks_doesnt_rank(monkeypatch):
    from python_sift.query import popularity as ranking

    asked = []

    def missing(index, alias):
        asked.append((index._meta.name, alias))
        return {"popularity"}

    monkeypatch.setattr(ranking, "not_stored", missing)
    assert Goods.search("lamp").rewritten().boosts == ()
    assert Goods.search().rewritten().boosts == ()
    assert asked == [("popularity_goods", "default")], "only where it would rank"
