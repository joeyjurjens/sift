import asyncio
from pathlib import Path
from typing import Any

import pytest

import python_sift as sift
from python_sift.testing.base import aids, ids
from python_sift.text.analysis import PRESETS


class CaptionIndex(sift.Index):
    title = sift.TextField()
    body = sift.TextField(language="en")
    analyzed = sift.TextField(analyzer=PRESETS["names"])

    class Meta:
        name = "test_sqlite_proximity"


@pytest.fixture
def captions(
    search_backends: dict[str, Any], tmp_path: Path
) -> sift.Search[CaptionIndex]:
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": f"sqlite:///{tmp_path / 'captions.db'}"},
    }
    search = CaptionIndex.search().using("sqlite")
    backend = search.get_backend()
    backend.setup(CaptionIndex)
    titles = {
        "far": "red maple beside the old barn tree",
        "near": "tree beside the old maple red barn",
        "together": "red maple tree beside the old barn",
        "split": "red maple beside the old barn",
        "partial": "red maple beside the old barn",
        "other": "the old barn",
    }
    rows = [
        {
            "id": key,
            "title": title,
            "body": "tree" if key == "split" else title,
            "analyzed": title,
        }
        for key, title in titles.items()
    ]
    backend.upsert(CaptionIndex, CaptionIndex.prepare_many(rows)).wait()
    return search


def test_closer_words_in_either_order_score_higher(
    captions: sift.Search[CaptionIndex],
) -> None:
    title = CaptionIndex.title
    for query in ("maple tree", "red maple tree"):
        search = captions.query(
            sift.Match(query, (title.boosted(1),), sift.Operator.AND)
        )
        together, near, far = search.highlight(title).execute()
        assert [together.id, near.id, far.id] == ["together", "near", "far"]
        assert together.score is not None
        assert near.score is not None
        assert far.score is not None
        assert together.score > near.score > far.score
        assert "<mark>tree</mark>" in far.highlights["title"][0]
        assert asyncio.run(aids(search)) == ["together", "near", "far"]


def test_proximity_does_not_change_which_documents_match(
    captions: sift.Search[CaptionIndex],
) -> None:
    every = {"together", "near", "far", "split"}
    ranked = ids(captions.query("maple tree"))
    assert set(ranked) == every | {"partial"}
    assert ranked.index("together") < ranked.index("near") < ranked.index("far")
    both = sift.Match("maple tree", operator=sift.Operator.AND)
    two = sift.Match("maple tree missing", at_least=2)
    assert set(ids(captions.query(both))) == every
    assert set(ids(captions.query(two))) == every
    assert ids(captions.query(sift.Phrase("maple tree"))) == ["together"]


def test_prefixes_stems_and_analyzed_words_get_the_bonus(
    captions: sift.Search[CaptionIndex],
) -> None:
    for field, query, prefix in (
        (CaptionIndex.title, "maple tr", True),
        (CaptionIndex.body, "maples trees", False),
        (CaptionIndex.analyzed, "maple tree", False),
    ):
        match = sift.Match(
            query, (field.boosted(1),), sift.Operator.AND, prefix_last=prefix
        )
        search = captions.query(match)
        assert ids(search) == ["together", "near", "far"]
