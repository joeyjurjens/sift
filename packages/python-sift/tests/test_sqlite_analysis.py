"""SQLite compares analyzed tokens without applying the FTS5 tokenizer again."""

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

import python_sift as sift
from python_sift.testing.base import ids
from python_sift.text.analysis import PRESETS, Analyzer, Step


class FixtureIndex(sift.Index):
    code = sift.TextField(analyzer=Analyzer("codes", Step("whitespace")))
    parts = sift.TextField(
        analyzer=Analyzer(
            "parts",
            Step("whitespace"),
            (Step("word_parts"), Step("lowercase"), Step("unique")),
        )
    )
    names = sift.ListField(
        sift.TextField(analyzer=PRESETS["exact_insensitive"]), searchable=True
    )
    description = sift.TextField(analyzer=PRESETS["language"], language="nl")
    typed = sift.TextField(analyzer=PRESETS["search_as_you_type"])
    plain = sift.TextField()

    class Meta:
        name = "test_sqlite_analysis"


LAMP = {
    "id": "lamp",
    "code": "AB-12/3 Rév C++",
    "parts": "PendantLamp-40W",
    "names": ["Dárk  Grey", '7"'],
    "description": "The <Lamps> for runners!",
    "typed": "Lighthouse",
    "plain": "story",
}


@pytest.fixture
def fixtures(search_backends: dict[str, Any]) -> sift.Search[FixtureIndex]:
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {
            "engine": sa.create_engine(
                "sqlite://",
                poolclass=StaticPool,
                connect_args={"check_same_thread": False},
            )
        },
    }
    search = FixtureIndex.search().using("sqlite")
    backend = search.get_backend()
    backend.setup(FixtureIndex)
    backend.upsert(FixtureIndex, [FixtureIndex.prepare(LAMP)])
    return search


def test_punctuation_case_and_accents_survive_fts5(fixtures):
    code = FixtureIndex.code
    for query in ("AB-12/3", "Rév", "C++"):
        assert ids(fixtures.query(query, fields=[code])) == ["lamp"]
    for query in ("ab-12/3", "AB", "12", "Rev", "C", "AB-12"):
        assert not ids(fixtures.query(query, fields=[code]))
    assert ids(fixtures.query("AB-12", fields=[code], prefix_last=True)) == ["lamp"]
    assert ids(fixtures.query(sift.Autocomplete("AB-12/3 Ré"))) == ["lamp"]
    assert not ids(fixtures.query(sift.Autocomplete("ab-12/3 Ré")))
    assert ids(fixtures.query(sift.Phrase("AB-12/3 Rév"))) == ["lamp"]
    assert not ids(fixtures.query(sift.Phrase("Rév AB-12/3")))


def test_a_keyword_is_one_value_even_in_a_list(fixtures):
    names = FixtureIndex.names
    assert ids(fixtures.query('7"', fields=[names])) == ["lamp"]
    assert not ids(fixtures.query("dark grey", fields=[names]))
    assert not ids(fixtures.query("grey", fields=[names]))
    (hit,) = fixtures.query("dark  grey", fields=[names]).highlight(names).execute()
    assert hit.doc.names == LAMP["names"]
    assert hit.highlights["names"] == ("<mark>Dárk  Grey</mark>\n7&quot;",)


def test_long_keywords_differ_beyond_the_fts5_word_limit(fixtures):
    start = "X" * 17_000
    fields = [FixtureIndex.names]
    fixtures.get_backend().upsert(
        FixtureIndex, [FixtureIndex.prepare({**LAMP, "names": [start + "A"]})]
    )
    assert ids(fixtures.query(start + "A", fields=fields)) == ["lamp"]
    assert not ids(fixtures.query(start + "B", fields=fields))
    assert ids(fixtures.query(start, fields=fields, prefix_last=True)) == ["lamp"]


def test_stopwords_do_not_count_toward_the_threshold(fixtures):
    fields = (FixtureIndex.description.boosted(1),)
    assert not ids(fixtures.query(sift.Match("the for", fields)))
    assert ids(fixtures.query(sift.Match("the lamp", fields, at_least=2))) == ["lamp"]
    assert not ids(fixtures.query(sift.Match("the lamp missing", fields, at_least=2)))
    every = sift.Match("the lamp runner", fields, operator=sift.Operator.AND)
    (hit,) = fixtures.query(every).highlight(FixtureIndex.description).execute()
    assert hit.doc.description == LAMP["description"]
    assert hit.highlights["description"] == (
        "The &lt;<mark>Lamps</mark>&gt; for <mark>runners</mark>!",
    )


def test_a_query_can_find_different_words_in_different_fields(fixtures):
    assert ids(fixtures.query(sift.Match("lamp story light", at_least=3))) == ["lamp"]
    assert not ids(fixtures.query(sift.Match("lamp story absent", at_least=3)))
    every = sift.Match("AB-12/3 story", operator=sift.Operator.AND)
    assert ids(fixtures.query(every)) == ["lamp"]
    mixed = (FixtureIndex.description.boosted(1), FixtureIndex.plain.boosted(1))
    every = sift.Match("the lamp story", mixed, operator=sift.Operator.AND)
    assert ids(fixtures.query(every)) == ["lamp"]
    assert not ids(
        fixtures.query(sift.Match("the story", mixed, operator=sift.Operator.AND))
    )
    assert not ids(
        fixtures.query(sift.Match("AB-12/3 absent", operator=sift.Operator.AND))
    )
    (hit,) = fixtures.query("light").highlight(FixtureIndex.typed).execute()
    assert hit.highlights["typed"] == ("<mark>Lighthouse</mark>",)


def test_word_parts_match_together_and_highlight_the_original(fixtures):
    parts = FixtureIndex.parts
    for query in ("pendant-lamp", "pendantlamp40w", "40-W"):
        (hit,) = fixtures.query(query, fields=[parts]).highlight(parts).execute()
        assert hit.highlights["parts"] == ("<mark>PendantLamp-40W</mark>",)
    assert not ids(fixtures.query("40-V", fields=[parts]))
    repeated = sift.Match("lamp lamp missing", (parts.boosted(1),), at_least=2)
    assert not ids(fixtures.query(repeated))


def test_phrases_count_words_not_their_prefixes(fixtures):
    fixtures.get_backend().upsert(
        FixtureIndex,
        [
            FixtureIndex.prepare({**LAMP, "id": title, "typed": title})
            for title in ("Desk lamp", "Lamp desk", "Desk reading lamp")
        ],
    )
    fields = (FixtureIndex.typed.boosted(1),)
    found = fixtures.query(sift.Phrase("desk lamp", fields))
    (hit,) = found.highlight(FixtureIndex.typed).execute()
    assert hit.id == "Desk lamp"
    assert hit.highlights["typed"] == ("<mark>Desk</mark> <mark>lamp</mark>",)
    assert ids(fixtures.query(sift.Phrase("des lam", fields))) == ["Desk lamp"]
    assert not ids(fixtures.query(sift.Phrase("de des", fields)))
    other = FixtureIndex.prepare({**LAMP, "typed": "Lamp desk", "plain": "Desk lamp"})
    fixtures.get_backend().upsert(FixtureIndex, [other])
    mixed = fixtures.query(sift.Phrase("desk lamp")).highlight(FixtureIndex.typed)
    assert {hit.id for hit in mixed.execute() if hit.highlights} == {"Desk lamp"}


def test_phrases_keep_word_parts_in_order_and_leave_room_for_stopwords(fixtures):
    parts = (FixtureIndex.parts.boosted(1),)
    assert ids(fixtures.query(sift.Phrase("pendant lamp 40W", parts))) == ["lamp"]
    assert not ids(fixtures.query(sift.Phrase("lamp pendant", parts)))
    description = (FixtureIndex.description.boosted(1),)
    assert ids(fixtures.query(sift.Phrase("lamp for runner", description))) == ["lamp"]
    assert not ids(fixtures.query(sift.Phrase("lamp runner", description)))


def test_joined_spellings_keep_combining_marks(fixtures):
    fixtures.get_backend().upsert(
        FixtureIndex, [FixtureIndex.prepare({**LAMP, "parts": "cafe\u0301lamp"})]
    )
    assert ids(fixtures.query("cafe\u0301-lamp", fields=[FixtureIndex.parts])) == [
        "lamp"
    ]
    assert not ids(fixtures.query("cafe-lamp", fields=[FixtureIndex.parts]))


def test_writes_replace_analyzed_rows_and_keep_the_original_for_spelling(fixtures):
    assert (
        fixtures.get_backend().features.support(sift.Feature.TEXT_ANALYZERS)
        is sift.Support.EMULATED
    )
    correction = fixtures.suggest("lighthosue")
    assert correction and correction.text == "lighthouse"
    backend = fixtures.get_backend()
    backend.upsert(FixtureIndex, [FixtureIndex.prepare({**LAMP, "typed": "Beacon"})])
    assert not ids(fixtures.query("light"))
    assert [hit.id for hit in asyncio.run(fixtures.query("bea").aexecute())] == ["lamp"]
    backend.delete(FixtureIndex, ["lamp"])
    assert not ids(fixtures.query("bea"))


@pytest.mark.parametrize("tokenize", ["porter unicode61", "trigram"])
def test_the_fts_tokenizer_does_not_change_analyzer_matches(search_backends, tokenize):
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": "sqlite://", "tokenize": tokenize},
    }
    search = FixtureIndex.search().using("sqlite")
    backend = search.get_backend()
    backend.setup(FixtureIndex)
    backend.upsert(FixtureIndex, [FixtureIndex.prepare({**LAMP, "code": "runners"})])
    assert not ids(search.query("run", fields=[FixtureIndex.code]))
    assert ids(search.query("run", fields=[FixtureIndex.code], prefix_last=True)) == [
        "lamp"
    ]
