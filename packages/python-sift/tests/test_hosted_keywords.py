from dataclasses import replace

import pytest

import python_sift as sift
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.query import fusion
from python_sift.testing.base import ids


class Products(sift.Index):
    title = sift.TextField()
    code = sift.KeywordField(searchable=True, filterable=True)
    typing = sift.Profile(sift.Searched(code, match=sift.Matching.PREFIX))

    class Meta:
        name = "hosted_codes"


@pytest.fixture
def products(search_backends, monkeypatch):
    # Force the hosted ranking path with a deterministic order inside each probe.
    backend = backends["default"]
    feature = Feature.TEXT_KEYWORD_VALUES
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {feature},
        emulated=backend.features.emulated | {feature},
    )
    monkeypatch.setattr(fusion, "MAX_WINDOW", 2)
    backend.upsert(
        Products,
        Products.prepare_many(
            [
                {"id": "1", "title": "red lamp", "code": "red1"},
                {"id": "2", "title": "red table", "code": "red2"},
                {"id": "3", "title": "chair", "code": "red"},
            ]
        ),
    ).wait()
    return Products.search()


def test_equal_code_beats_words_unless_the_title_is_boosted(products):
    assert ids(products.query("red")) == ["3", "1"]
    fields = [Products.title.boosted(3), Products.code]
    assert ids(products.query("red", fields=fields)) == ["1", "2"]


def test_equal_code_beyond_the_prefix_window_still_ranks_first(products):
    result = products.query("red", profile=Products.typing).execute()
    assert [hit.id for hit in result] == ["3", "1"]
    assert not result.total_is_exact
