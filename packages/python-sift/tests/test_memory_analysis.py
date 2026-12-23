"""Fields with an analyzer of their own in the memory backend."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

import python_sift as sift
from python_sift.backends.memory import MemoryBackend
from python_sift.testing.base import ids
from python_sift.text.analysis import PRESETS, Analyzer, Step

CODES = Analyzer(
    "codes",
    tokenizer=Step("whitespace"),
    filters=(Step("word_parts"), Step("lowercase"), Step("unique")),
)


class PartIndex(sift.Index):
    summary = sift.TextField(analyzer=PRESETS["language"], language="nl")
    typed = sift.TextField(analyzer=PRESETS["search_as_you_type"])
    colour = sift.TextField(analyzer=PRESETS["exact_insensitive"])
    code = sift.TextField(analyzer=CODES)
    model = sift.TextField(analyzer=Analyzer("as_written", Step("whitespace")))
    plain = sift.TextField()
    labels = sift.ListField(
        sift.TextField(analyzer=PRESETS["exact_insensitive"]), searchable=True
    )

    class Meta:
        name = "test_memory_analysis"


LAMP = {
    "id": "lamp",
    "summary": "The Lamps for a garden",
    "typed": "Café lighting",
    "colour": "Dark  Grey",
    "code": "DeskLamp-40W",
    "model": "AB-12/3 Rev",
    "plain": "The story",
    "labels": ["Sea View", "New"],
}
CHAIR = {
    "id": "chair",
    "summary": "Chairs",
    "typed": "Seats",
    "colour": "Grey",
    "code": "Chair 40 cm W",
    "model": "ab-12/3",
    "plain": "Dark tales",
    "labels": [],
}


@pytest.fixture
def parts() -> sift.Search[PartIndex]:
    search = PartIndex.search()
    search.get_backend().upsert(
        PartIndex, [PartIndex.prepare(row) for row in (LAMP, CHAIR)]
    )
    return search


def every(text: str, *fields: Any, prefix_last: bool = False) -> sift.Match:
    return sift.Match(
        text,
        fields=tuple(field.boosted(1) for field in fields),
        operator=sift.Operator.AND,
        prefix_last=prefix_last,
    )


def marked(search: sift.Search[PartIndex], query: Any, field: Any) -> tuple[str, ...]:
    if isinstance(query, str):
        query = sift.Match(query, (field.boosted(1),))
    (hit,) = search.query(query).highlight(field).execute()
    return hit.highlights[field.name]


def test_an_analyzer_is_emulated_and_takes_the_place_of_the_language(parts):
    features = parts.get_backend().features
    assert features.support(sift.Feature.TEXT_ANALYZERS) is sift.Support.EMULATED
    assert ids(parts.query("lamp", fields=[PartIndex.summary])) == ["lamp"]
    (hit,) = parts.query("garden").execute()
    assert hit.doc.summary == LAMP["summary"]
    assert hit.doc.colour == LAMP["colour"]


def test_a_whole_value_keeps_its_spaces(parts):
    colour = PartIndex.colour
    assert ids(parts.query("dark  grey", fields=[colour])) == ["lamp"]
    assert ids(parts.query("dark grey", fields=[colour])) == []
    assert ids(parts.query("dark", fields=[colour])) == []
    assert ids(parts.query("sea view", fields=[PartIndex.labels])) == ["lamp"]
    assert ids(parts.query(every("dark  grey", colour))) == ["lamp"]
    assert ids(parts.query(sift.Phrase("dark  grey", (colour.boosted(1),)))) == ["lamp"]
    typing = sift.Autocomplete("dark  gr", (colour.boosted(1),))
    assert ids(parts.query(typing)) == ["lamp"]


def test_case_matters_unless_the_analyzer_lowercases(parts):
    model = PartIndex.model
    assert ids(parts.query("AB-12/3", fields=[model])) == ["lamp"]
    assert ids(parts.query("ab-12/3", fields=[model])) == ["chair"]
    assert ids(parts.query("12", fields=[model])) == []
    assert ids(parts.query(sift.Autocomplete("AB-1", (model.boosted(1),)))) == ["lamp"]
    assert ids(parts.query("AB-1", fields=[model], prefix_last=True)) == ["lamp"]


def test_every_word_may_match_in_a_field_with_its_own_analyzer(parts):
    index = PartIndex
    assert ids(parts.query(every("dark tales grey", index.plain, index.summary))) == []
    assert ids(parts.query(every("lamps story", index.summary, index.plain))) == [
        "lamp"
    ]
    assert ids(parts.query(every("AB-12/3 story", index.model, index.plain))) == [
        "lamp"
    ]
    assert ids(parts.query(every("AB-12/3 tales", index.model, index.plain))) == []
    assert ids(parts.query(every("garden sto", index.summary, index.plain))) == []
    typing = every("garden sto", index.summary, index.plain, prefix_last=True)
    assert ids(parts.query(typing)) == ["lamp"]


def test_a_stopword_in_one_field_is_not_required_in_the_others(parts):
    index = PartIndex
    assert ids(parts.query("the", fields=[index.summary])) == []
    assert ids(parts.query("the", fields=[index.summary, index.plain])) == ["lamp"]
    assert ids(parts.query(every("the chair", index.summary, index.plain))) == ["chair"]
    assert ids(parts.query(every("the chair", index.plain))) == []
    fields = (index.summary.boosted(1), index.plain.boosted(1))
    two = sift.Match("lamp garden chair", fields, at_least=2)
    assert ids(parts.query(two)) == ["lamp"]


def test_word_parts_match_together_and_in_order(parts):
    code = PartIndex.code
    for text in ("desk-lamp", "desklamp40w", "DeskLamp", "40W", "lamp"):
        assert ids(parts.query(every(text, code))) == ["lamp"], text
    assert ids(parts.query(every("chair-40", code))) == ["chair"]
    assert ids(parts.query(sift.Phrase("desk lamp", (code.boosted(1),)))) == ["lamp"]
    assert ids(parts.query(sift.Phrase("lamp desk", (code.boosted(1),)))) == []
    assert ids(parts.query(sift.Autocomplete("desk-la", (code.boosted(1),)))) == [
        "lamp"
    ]


def test_phrases_keep_the_place_of_a_stopword(parts):
    fields = (PartIndex.summary.boosted(1),)
    assert ids(parts.query(sift.Phrase("lamp for a garden", fields))) == ["lamp"]
    assert ids(parts.query(sift.Phrase("the lamp", fields))) == ["lamp"]
    assert ids(parts.query(sift.Phrase("lamp garden", fields))) == []
    typed = (PartIndex.typed.boosted(1),)
    assert ids(parts.query(sift.Phrase("cafe lighting", typed))) == ["lamp"]


def test_highlights_mark_the_original_text(parts):
    index = PartIndex
    assert marked(parts, "lamp", index.summary) == (
        "The <mark>Lamps</mark> for a garden",
    )
    assert marked(parts, "dark  grey", index.colour) == ("<mark>Dark  Grey</mark>",)
    assert marked(parts, "AB-12/3", index.model) == ("<mark>AB-12/3</mark> Rev",)
    assert marked(parts, "chair-40", index.code) == (
        "<mark>Chair</mark> <mark>40</mark> cm W",
    )
    typing = sift.Autocomplete("caf", (index.typed.boosted(1),))
    assert marked(parts, typing, index.typed) == ("<mark>Caf</mark>é lighting",)


def test_repeats_count_once_only_where_the_analyzer_removes_them(parts):
    backend = parts.get_backend()
    twice = {**LAMP, "id": "twice", "code": "bolt bolt", "model": "bolt bolt"}
    backend.upsert(PartIndex, [PartIndex.prepare(twice)])
    (once,) = parts.query("bolt", fields=[PartIndex.code]).execute()
    (both,) = parts.query("bolt", fields=[PartIndex.model]).execute()
    assert (once.score, both.score) == (1.0, 2.0)


def test_writes_and_rebuilds_replace_the_analyzed_text(parts):
    backend = parts.get_backend()
    changed = PartIndex.prepare({**LAMP, "colour": "Pale Blue"})
    backend.upsert(PartIndex, [changed])
    search = parts.query("pale blue", fields=[PartIndex.colour])
    assert [hit.id for hit in asyncio.run(search.aexecute())] == ["lamp"]
    assert ids(parts.query("dark  grey", fields=[PartIndex.colour])) == []
    rebuild = backend.start_rebuild(PartIndex)
    rebuild.upsert([changed])
    rebuild.promote()
    assert ids(search) == ["lamp"]


class PlainWords(MemoryBackend):
    features = replace(
        MemoryBackend.features,
        emulated=MemoryBackend.features.emulated - {sift.Feature.TEXT_ANALYZERS},
    )


def test_a_stand_in_for_an_engine_without_analyzers_matches_plain_words(
    search_backends: dict[str, Any],
):
    search_backends["stand_in"] = {
        "BACKEND": "python_sift.backends.memory.MemoryBackend",
        "OPTIONS": {"behave_like": f"{__name__}.PlainWords"},
    }
    search = PartIndex.search().using("stand_in")
    search.get_backend().upsert(PartIndex, [PartIndex.prepare(LAMP)])
    assert ids(search.query("dark", fields=[PartIndex.colour])) == ["lamp"]
    assert ids(search.query("lamps", fields=[PartIndex.summary])) == ["lamp"]
    assert ids(search.query("desk", fields=[PartIndex.code])) == []
