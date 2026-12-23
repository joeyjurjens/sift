"""Word forms where sift supplies the language analysis."""

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

import python_sift as sift
from python_sift.backends.sqlite import SQLiteBackend
from python_sift.testing.base import ids


class ReadingIndex(sift.Index):
    dutch = sift.TextField(language="nl")
    english = sift.TextField(language="en")
    portuguese = sift.TextField(language="pt", null=True)
    plain = sift.TextField()
    tags = sift.ListField(sift.TextField(language="en"), searchable=True)

    class Meta:
        name = "test_stemming"


BOOK = {
    "id": "book",
    "dutch": "De kat",
    "english": "Running <Shoes>!",
    "plain": "story",
    "tags": ["writers", "libraries"],
}


@pytest.fixture(params=["default", "sqlite"], ids=["memory", "sqlite"])
def reading(
    request: pytest.FixtureRequest, search_backends: dict[str, Any]
) -> sift.Search[ReadingIndex]:
    alias = request.param
    if alias == "sqlite":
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
    search = ReadingIndex.search().using(alias)
    backend = search.get_backend()
    backend.setup(ReadingIndex)
    other = {**BOOK, "id": "other", "dutch": "dog", "english": "kat", "plain": "kat"}
    backend.upsert(ReadingIndex, [ReadingIndex.prepare(row) for row in (BOOK, other)])
    return search


def test_stems_are_specific_to_the_field_language(
    reading: sift.Search[ReadingIndex],
) -> None:
    features = reading.get_backend().features
    assert features.support(sift.Feature.TEXT_LANGUAGE) is sift.Support.EMULATED
    assert features.support(sift.Feature.TEXT_STEMMING) is sift.Support.EMULATED
    assert ids(reading.query("KATTEN")) == ["book"]
    assert ids(reading.query("katten", fields=[ReadingIndex.english])) == []
    assert ids(reading.query("stories")) == []
    assert ids(reading.query("runs")) == ["book"]
    assert ids(reading.query("library", fields=[ReadingIndex.tags])) == [
        "book",
        "other",
    ]


def test_highlights_can_show_matches_in_fields_the_query_did_not_search(
    reading: sift.Search[ReadingIndex],
) -> None:
    found = reading.query("kat", fields=[ReadingIndex.plain])
    (hit,) = found.highlight(ReadingIndex.english).execute()
    assert hit.highlights["english"] == ("<mark>kat</mark>",)


def test_each_word_can_match_in_its_own_language(
    reading: sift.Search[ReadingIndex],
) -> None:
    every = sift.Match("katten runs story", operator=sift.Operator.AND)
    assert ids(reading.query(every)) == ["book"]
    assert ids(reading.query(sift.Match("katten run absent", at_least=2))) == ["book"]
    assert ids(reading.query(sift.Match("katten run absent", at_least=3))) == []


def test_phrases_match_consecutive_stems_and_show_the_original(
    reading: sift.Search[ReadingIndex],
) -> None:
    assert ids(reading.query(sift.Phrase("shoe run"))) == []
    assert ids(reading.query(sift.Phrase("run sho"))) == []
    search = reading.query(sift.Phrase("Runs shoe")).highlight(ReadingIndex.english)
    (hit,) = search.execute()
    assert hit.doc.english == BOOK["english"]
    assert hit.highlights["english"] == (
        "<mark>Running</mark> &lt;<mark>Shoes</mark>&gt;!",
    )
    tags = reading.query("library").highlight(ReadingIndex.tags).execute()
    assert "<mark>libraries</mark>" in tags.hits[0].highlights["tags"][0]


def test_prefixes_use_original_words_after_complete_stemmed_words(
    reading: sift.Search[ReadingIndex],
) -> None:
    for query in (
        sift.Autocomplete("runs sh"),
        sift.Match("runs sh", prefix_last=True, operator=sift.Operator.AND),
    ):
        (hit,) = reading.query(query).highlight(ReadingIndex.english).execute()
        assert hit.highlights["english"] == (
            "<mark>Running</mark> &lt;<mark>Sh</mark>oes&gt;!",
        )
    assert ids(reading.query(sift.Autocomplete("katten runni"))) == ["book"]
    assert ids(reading.query("katten", prefix_last=True)) == ["book"]
    assert ids(reading.query(sift.Autocomplete("katten"))) == []


def test_typo_rules_and_spelling_see_words_not_stems(
    reading: sift.Search[ReadingIndex],
) -> None:
    assert ids(reading.query(sift.Fuzzy("runnign"))) == ["book"]
    assert ids(reading.query(sift.Fuzzy("run", typos=sift.Typos(exact=["run"])))) == []
    correction = reading.suggest("runnign")
    assert correction is not None and correction.text == "running"


def test_writes_replace_both_forms_of_the_text(
    reading: sift.Search[ReadingIndex],
) -> None:
    backend = reading.get_backend()
    changed = ReadingIndex.prepare({**BOOK, "english": "Studies"})
    backend.upsert(ReadingIndex, [changed])
    assert not ids(reading.query("run"))
    assert [hit.id for hit in asyncio.run(reading.query("study").aexecute())] == [
        "book"
    ]
    backend.delete(ReadingIndex, ["book"])
    assert not ids(reading.query("study"))
    rebuild = backend.start_rebuild(ReadingIndex)
    rebuild.upsert([changed])
    rebuild.promote()
    assert ids(reading.query("study")) == ["book"]


def test_sqlite_porter_stems_english_natively_and_keeps_dutch_word_forms(
    search_backends: dict[str, Any],
) -> None:
    search_backends["porter"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": "sqlite://", "tokenize": "porter unicode61"},
    }
    search = ReadingIndex.search().using("porter")
    backend = search.get_backend()
    assert backend.features.support(sift.Feature.TEXT_STEMMING) is sift.Support.NATIVE
    assert backend.features.support(sift.Feature.TEXT_LANGUAGE) is sift.Support.EMULATED
    backend.setup(ReadingIndex)
    backend.upsert(ReadingIndex, [ReadingIndex.prepare(BOOK)])
    assert ids(search.query("stories")) == ["book"]
    assert ids(search.query("run")) == ["book"]
    assert ids(search.query("katten")) == ["book"]


@pytest.mark.parametrize(
    ("path", "options"),
    [
        ("python_sift.backends.memory.MemoryBackend", {}),
        ("python_sift.backends.sqlite.SQLiteBackend", {"url": "sqlite://"}),
        (
            "python_sift.backends.sqlite.SQLiteBackend",
            {"url": "sqlite://", "tokenize": "porter unicode61"},
        ),
    ],
)
def test_a_stand_in_for_an_engine_without_stemming_matches_words_as_written(
    search_backends: dict[str, Any], path: str, options: dict[str, str]
) -> None:
    search_backends["stand_in"] = {
        "BACKEND": path,
        "OPTIONS": {
            **options,
            "behave_like": "python_sift.backends.meilisearch.MeilisearchBackend",
        },
    }
    search = ReadingIndex.search().using("stand_in")
    backend = search.get_backend()
    assert not backend.features.has(sift.Feature.TEXT_STEMMING)
    backend.setup(ReadingIndex)
    backend.upsert(ReadingIndex, [ReadingIndex.prepare(BOOK)])
    assert not ids(search.query("katten"))
    assert not ids(search.query("run"))
    assert ids(search.query("running")) == ["book"]


@pytest.fixture
def sqlite(search_backends: dict[str, Any]) -> SQLiteBackend:
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": "sqlite://"},
    }
    backend = sift.search_backends["sqlite"]
    assert isinstance(backend, SQLiteBackend)
    backend.setup(ReadingIndex)
    return backend


def test_sqlite_finds_original_words_with_or_without_stem_rows(
    sqlite: SQLiteBackend,
) -> None:
    sqlite.upsert(
        ReadingIndex, [ReadingIndex.prepare({**BOOK, "portuguese": "Informação"})]
    )
    search = ReadingIndex.search().using(sqlite.alias)
    (hit,) = search.query("informacao").highlight(ReadingIndex.portuguese).execute()
    assert hit.highlights["portuguese"] == ("<mark>Informação</mark>",)
    # An index built without stems only has positive rowids.
    sqlite.run(sa.delete(sqlite.fts).where(sqlite.fts.c.rowid < 0))
    assert ids(search.query("running")) == ["book"]
    assert ids(search.query(sift.Phrase("running shoes"))) == ["book"]
    assert ids(search.query(sift.Autocomplete("running sho"))) == ["book"]
    assert not ids(search.query("runs"))


def test_sqlite_counts_an_original_word_and_its_stem_only_once(
    sqlite: SQLiteBackend,
) -> None:
    sqlite.upsert(
        ReadingIndex,
        [
            ReadingIndex.prepare({**BOOK, "id": word, "english": word})
            for word in ("cat", "cats")
        ],
    )
    found = ReadingIndex.search().using(sqlite.alias).query("cat").execute()
    assert {hit.id for hit in found} == {"cat", "cats"}
    assert found.hits[0].score == found.hits[1].score


def test_sqlite_maps_stems_and_prefixes_back_across_underscores(
    sqlite: SQLiteBackend,
) -> None:
    sqlite.upsert(
        ReadingIndex, [ReadingIndex.prepare({**BOOK, "english": "cats_dogs running"})]
    )
    search = ReadingIndex.search().using(sqlite.alias).highlight(ReadingIndex.english)
    for words in ("running cats", "runs cats"):
        (hit,) = search.query(sift.Match(words, prefix_last=True)).execute()
        assert hit.highlights["english"] == (
            "<mark>cats</mark>_dogs <mark>running</mark>",
        )
    (hit,) = search.query(sift.Phrase("dogs running")).execute()
    assert hit.highlights["english"] == ("cats_<mark>dogs running</mark>",)
