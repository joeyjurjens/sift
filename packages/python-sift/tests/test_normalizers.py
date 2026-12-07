"""Normalizers: keyword values stored and compared without case, accents
or stray spaces, on every engine."""

import pytest

import python_sift as sift
from python_sift.backends.base.handler import backends
from python_sift.exceptions import ConfigurationError
from python_sift.text.normalizers import INSENSITIVE


class People(sift.Index):
    name = sift.TextField(searchable=True)
    name_exact = sift.KeywordField(
        variant_of="name",
        filterable=True,
        sortable=True,
        facetable=True,
        normalizer=INSENSITIVE,
    )
    tags = sift.ListField(
        sift.KeywordField(normalizer=sift.Normalizer("lowercase")), filterable=True
    )

    class Meta:
        name = "normalizers_people"


ROWS = [
    {"id": "1", "name": "Émile  Zola", "tags": ["Author"]},
    {"id": "2", "name": "zoe Saldana", "tags": ["actor"]},
    {"id": "3", "name": "Anna", "tags": ["AUTHOR"]},
]


@pytest.fixture
def people():
    backend = backends["default"]
    backend.setup(People)
    backend.upsert(People, People.prepare_many(ROWS)).wait()
    yield
    backend.clear(People).wait()


def test_values_are_stored_normalized():
    doc = People.prepare(ROWS[0]).data
    assert doc["name_exact"] == "emile zola"
    assert doc["tags"] == ["author"]


def test_searches_compare_normalized_values(people):
    search = People.search()
    assert [
        h.id for h in search.filter(People.name_exact == "EMILE ZOLA").execute()
    ] == ["1"]
    assert search.filter(name_exact="Zoe   saldana").execute().total == 1, "lookups too"
    assert search.filter(People.tags.any_of(["Author"])).execute().total == 2
    ordered = search.order_by(People.name_exact.asc()).execute()
    assert [hit.id for hit in ordered] == ["3", "1", "2"], "A–Z without case or accents"


def test_unknown_steps_are_refused():
    with pytest.raises(ConfigurationError, match="Normalizer steps"):
        sift.Normalizer("stem")
