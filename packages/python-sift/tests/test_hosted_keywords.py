import asyncio
from dataclasses import replace

import pytest

import python_sift as sift
from python_sift.backends.base.features import Feature
from python_sift.backends.base.handler import backends
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import minimum
from python_sift.testing.base import ids


class Products(sift.Index):
    title = sift.TextField()
    code = sift.KeywordField(searchable=True, filterable=True)
    typing = sift.Profile(sift.Searched(code, match=sift.Matching.PREFIX))

    class Meta:
        name = "hosted_codes"


@pytest.fixture
def products(search_backends):
    # Force the hosted ranking path with a deterministic order inside each probe.
    backend = backends["default"]
    feature = Feature.TEXT_KEYWORD_VALUES
    backend.features = replace(
        backend.features,
        supported=backend.features.supported - {feature},
        emulated=backend.features.emulated | {feature},
    )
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
    assert ids(products.query("red")) == ["3", "1", "2"]
    fields = [Products.title.boosted(3), Products.code]
    assert ids(products.query("red", fields=fields)) == ["1", "2", "3"]


def test_equal_code_beyond_the_first_batch_of_prefixes_ranks_first(
    products, monkeypatch
):
    monkeypatch.setattr(minimum, "BATCH", 2)
    result = products.query("red", profile=Products.typing).execute()
    assert [hit.id for hit in result] == ["3", "1", "2"]
    assert result.total == 3 and result.total_is_exact


def test_a_prefix_with_too_many_codes_is_refused(products, monkeypatch):
    monkeypatch.setattr(minimum, "MAX_HITS", 2)
    typed = products.query("red", profile=Products.typing)
    with pytest.raises(UnsupportedFeature, match="over 2 matches"):
        typed.execute()
    with pytest.raises(UnsupportedFeature, match="over 2 matches"):
        asyncio.run(typed.aexecute())
    # A longer prefix narrows it.
    longer = products.query("red2", profile=Products.typing)
    assert ids(longer) == ["2"]
