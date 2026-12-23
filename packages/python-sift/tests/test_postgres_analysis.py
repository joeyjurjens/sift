"""Fields with a custom analyzer on PostgreSQL, analysed by sift."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa

import python_sift as sift
from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.backends.postgres import PostgresBackend
from python_sift.backends.sql.postgres_analysis import FieldAnalysis, quoted
from python_sift.query.typos import Typos
from python_sift.testing.base import ids
from python_sift.text.analysis import PRESETS, Analyzer, Step

CODES = Analyzer(
    "codes",
    tokenizer=Step("whitespace"),
    filters=(Step("word_parts"), Step("lowercase"), Step("unique")),
)
AS_WRITTEN = Analyzer("as_written", Step("whitespace"))


class LampIndex(sift.Index):
    summary = sift.TextField(analyzer=PRESETS["language"], language="nl")
    typed = sift.TextField(analyzer=PRESETS["search_as_you_type"])
    colour = sift.TextField(analyzer=PRESETS["exact_insensitive"])
    code = sift.TextField(analyzer=CODES)
    model = sift.TextField(analyzer=AS_WRITTEN)
    plain = sift.TextField()
    labels = sift.ListField(
        sift.TextField(analyzer=PRESETS["exact_insensitive"]), searchable=True
    )

    class Meta:
        name = "sift_analysis_lamps"


LAMP = {
    "id": "lamp",
    "summary": "The Lamps for a garden",
    "typed": "Café lighting",
    "colour": "Dark  Grey",
    "code": "DeskLamp-40W",
    "model": "AB-12/3 Rev ++",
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


def configure(
    search_backends: dict[str, Any], postgres_url: str, **options: Any
) -> PostgresBackend:
    url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
    search_backends["pg"] = {
        "BACKEND": "python_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": url, "table": "sift_analysis", **options},
    }
    backends.close_all()
    backend = backends["pg"]
    assert isinstance(backend, PostgresBackend)
    return backend


@pytest.fixture
def backend(
    search_backends: dict[str, Any], postgres_url: str
) -> Iterator[PostgresBackend]:
    backend = configure(search_backends, postgres_url)
    backend.setup(LampIndex)
    backend.clear(LampIndex).wait()
    write(backend, LAMP, CHAIR)
    yield backend
    backend.close()


@pytest.fixture
def lamps(backend: PostgresBackend) -> sift.Search[LampIndex]:
    return LampIndex.search().using("pg")


def write(backend: PostgresBackend, *rows: dict[str, Any]) -> None:
    backend.upsert(LampIndex, [LampIndex.prepare(row) for row in rows]).wait()


def every(text: str, *fields: Any, prefix_last: bool = False) -> sift.Match:
    return sift.Match(
        text,
        fields=tuple(field.boosted(1) for field in fields),
        operator=sift.Operator.AND,
        prefix_last=prefix_last,
    )


def marked(search: sift.Search[LampIndex], query: Any, field: Any) -> tuple[str, ...]:
    if isinstance(query, str):
        query = sift.Match(query, (field.boosted(1),))
    (hit,) = search.query(query).highlight(field).execute()
    return hit.highlights.get(field.name, ())


def test_sift_runs_the_analyzers():
    support = PostgresBackend.features.support(Feature.TEXT_ANALYZERS)
    assert support is Support.EMULATED


def test_lexemes_are_quoted_and_fit():
    assert quoted("it's a \\ | b:*\x00") == "'it''s a \\\\ | b:*'"
    long, other = quoted("é" * 3000), quoted("é" * 3001)
    assert len(long.encode()) <= 2048
    assert long != other


def test_prefixes_share_a_position_and_parts_follow_each_other():
    typed = FieldAnalysis("t", PRESETS["search_as_you_type"])
    tag = typed.tag
    assert typed.vector("Dea sea") == (
        f"'{tag}de':1 '{tag}dea':1 '{tag}se':2 '{tag}sea':2"
    )
    code = FieldAnalysis("c", CODES)
    tag = code.tag
    assert code.vector("X-1 y") == (
        f"'{tag}x-1':1 '{tag}\x010\x01x-1':1 '{tag}\x012\x01x-1':1 "
        f"'{tag}x1':1 '{tag}\x010\x01x1':1 '{tag}\x012\x01x1':1 "
        f"'{tag}x':1 '{tag}1':2 '{tag}y':3"
    )


@pytest.mark.containers
class TestAnalyzedFields:
    def test_an_analyzer_takes_the_place_of_the_language(self, lamps) -> None:
        assert ids(lamps.query("lamp", fields=[LampIndex.summary])) == ["lamp"]
        (hit,) = lamps.query("garden").execute()
        assert hit.doc._data == LampIndex.prepare(LAMP).data

    def test_a_whole_value_keeps_its_spaces(self, lamps) -> None:
        colour = LampIndex.colour
        assert ids(lamps.query("dark  grey", fields=[colour])) == ["lamp"]
        assert ids(lamps.query("dark grey", fields=[colour])) == []
        assert ids(lamps.query("grey", fields=[colour])) == ["chair"]
        assert ids(lamps.query("sea view", fields=[LampIndex.labels])) == ["lamp"]
        assert ids(lamps.query("view", fields=[LampIndex.labels])) == []
        assert ids(lamps.query(every("dark  grey", colour))) == ["lamp"]
        phrase = sift.Phrase("dark  grey", (colour.boosted(1),))
        assert ids(lamps.query(phrase)) == ["lamp"]
        typing = sift.Autocomplete("dark  gr", (colour.boosted(1),))
        assert ids(lamps.query(typing)) == ["lamp"]

    def test_case_and_signs_matter_unless_the_analyzer_drops_them(self, lamps) -> None:
        model = LampIndex.model
        assert ids(lamps.query("AB-12/3", fields=[model])) == ["lamp"]
        assert ids(lamps.query("ab-12/3", fields=[model])) == ["chair"]
        assert ids(lamps.query("12", fields=[model])) == []
        assert ids(lamps.query("rev")) == [], "nor does another field's analysis"
        assert ids(lamps.query("++")) == ["lamp"]
        assert ids(lamps.query(every("story ++"))) == ["lamp"]
        assert ids(lamps.query(every("lamp ++"))) == ["lamp"]
        assert ids(lamps.query(every("lamp --"))) == ["lamp"], "summary has no signs"
        typing = sift.Autocomplete("AB-1", (model.boosted(1),))
        assert ids(lamps.query(typing)) == ["lamp"]
        assert ids(lamps.query("AB-1", fields=[model], prefix_last=True)) == ["lamp"]

    def test_every_word_may_match_in_a_field_of_its_own(self, lamps) -> None:
        index = LampIndex
        summary, plain, model = index.summary, index.plain, index.model
        assert ids(lamps.query(every("lamps story", summary, plain))) == ["lamp"]
        assert ids(lamps.query(every("lamps tales", summary, plain))) == []
        assert ids(lamps.query(every("AB-12/3 story", model, plain))) == ["lamp"]
        assert ids(lamps.query(every("AB-12/3 tales", model, plain))) == []
        assert ids(lamps.query(every("AB-12/3 lamp story"))) == ["lamp"]
        assert ids(lamps.query(every("garden sto", summary, plain))) == []
        typing = every("garden sto", summary, plain, prefix_last=True)
        assert ids(lamps.query(typing)) == ["lamp"]

    def test_a_word_one_field_leaves_out_isnt_required_of_its_matches(
        self, backend, lamps
    ) -> None:
        index = LampIndex
        assert ids(lamps.query("the", fields=[index.summary])) == []
        both = (index.summary, index.typed)
        assert ids(lamps.query(every("the chair", *both))) == ["chair"]
        assert ids(lamps.query(every("the seats", *both))) == [], "typed keeps the"
        assert ids(lamps.query(every("the chair", index.summary, index.plain))) == [
            "chair"
        ]

    @pytest.mark.parametrize(
        ("text", "at_least", "expected"),
        [
            ("lamp garden story", 3, ["lamp"]),
            ("lamp garden tales", 3, []),
            ("lamp garden tales", 2, ["lamp"]),
            ("lamp chair stool", 0.7, []),
            ("chair tales stool", -1, ["chair"]),
        ],
    )
    def test_enough_words_count_across_fields(
        self, lamps, text, at_least, expected
    ) -> None:
        fields = (LampIndex.summary.boosted(1), LampIndex.plain.boosted(1))
        for chosen in ((), fields):
            query = sift.Match(text, chosen, at_least=at_least)
            assert ids(lamps.query(query)) == expected

    def test_enough_words_leaves_out_what_a_configuration_does(
        self, backend, lamps
    ) -> None:
        write(backend, {**CHAIR, "id": "plain", "plain": "garden", "typed": ""})
        fields = (LampIndex.plain.boosted(1), LampIndex.typed.boosted(1))
        for chosen in (fields, fields[:1]):
            query = sift.Match("the garden", chosen, at_least=2)
            assert ids(lamps.query(query)) == ["plain"]
            query = sift.Match("the garden shed", chosen, at_least=2)
            assert ids(lamps.query(query)) == []
            assert ids(lamps.query(sift.Match("the", chosen, at_least=1))) == []

    def test_a_whole_value_counts_for_each_of_its_words(self, lamps) -> None:
        colour = (LampIndex.colour.boosted(1),)
        assert ids(lamps.query(sift.Match("dark  grey", colour, at_least=2))) == [
            "lamp"
        ]
        assert ids(lamps.query(sift.Match("dark  grey sky", at_least=2))) == []
        assert ids(lamps.query(every("dark  gr", prefix_last=True))) == ["lamp"]

    def test_word_parts_match_together_and_in_order(self, lamps) -> None:
        code = LampIndex.code
        fields = (code.boosted(1),)
        for text in ("desk-lamp", "desklamp40w", "DeskLamp", "40W", "40 W", "lamp"):
            assert "lamp" in ids(lamps.query(every(text, code))), text
        assert ids(lamps.query(every("40W", code))) == ["lamp"], "not 40 cm W"
        assert ids(lamps.query(every("chair-40", code))) == ["chair"]
        assert ids(lamps.query(sift.Phrase("desk lamp 40w", fields))) == ["lamp"]
        assert ids(lamps.query(sift.Phrase("Chair-40 cm", fields))) == ["chair"]
        assert ids(lamps.query(sift.Phrase("lamp desk", fields))) == []
        assert ids(lamps.query(sift.Autocomplete("desk-la", fields))) == ["lamp"]

    def test_a_joined_word_is_as_wide_as_its_parts(self, backend, lamps) -> None:
        def found(query: Any) -> bool:
            return ids(lamps.query(query)) == ["wide"]

        fields = (LampIndex.code.boosted(1),)
        write(backend, {**CHAIR, "id": "wide", "code": "big desk-lamp shade xl"})
        for text in (
            "desklamp shade",
            "desk-lamp shade",
            "desk lamp shade",
            "big desklamp shade xl",
            "DeskLamp shade",
            "big desklamp",
        ):
            assert found(sift.Phrase(text, fields)), text
        for text in ("desklamp lamp", "desklamp xl", "big lamp", "desklamp-lamp"):
            assert not found(sift.Phrase(text, fields)), text
        assert found(every("desklamp-shade", LampIndex.code))
        assert not found(every("desklamp-lamp", LampIndex.code))
        write(backend, {**CHAIR, "id": "wide", "code": "DeskLamp-40W black"})
        for text in ("desklamp40w black", "desk lamp-40w black"):
            assert found(sift.Phrase(text, fields)), text

    def test_prefixes_of_a_split_word_are_as_wide_as_what_they_start(
        self, search_backends, postgres_url
    ) -> None:
        steps = (*CODES.filters, Step("prefixes", {"min": 2}))

        class PartIndex(sift.Index):
            code = sift.TextField(analyzer=Analyzer("p", Step("whitespace"), steps))

            class Meta:
                name = "sift_analysis_parts"

        backend = configure(search_backends, postgres_url)
        backend.setup(PartIndex)
        backend.clear(PartIndex).wait()
        row = PartIndex.prepare({"id": "1", "code": "desk-lamp shade"})
        backend.upsert(PartIndex, [row]).wait()
        search = PartIndex.search().using("pg")
        assert ids(search.query(sift.Phrase("des lam sha"))) == ["1"]
        assert ids(search.query(sift.Phrase("deskla sha"))) == ["1"]
        assert ids(search.query(sift.Phrase("deskla lam"))) == []

    def test_repeats_that_the_analyzer_removes_stay_in_phrases(
        self, backend, lamps
    ) -> None:
        fields = (LampIndex.code.boosted(1),)
        write(backend, {**CHAIR, "id": "twice", "code": "lamp lamp shade"})
        for text in ("lamp lamp shade", "lamp shade", "lamp lamp"):
            assert "twice" in ids(lamps.query(sift.Phrase(text, fields))), text
        assert ids(lamps.query(sift.Phrase("lamp shade lamp", fields))) == []

    @pytest.mark.parametrize("rank", ["ts_rank", "ts_rank_cd"])
    def test_repeats_that_the_analyzer_removes_dont_raise_a_score(
        self, search_backends, postgres_url, backend, rank
    ) -> None:
        backend = configure(search_backends, postgres_url, rank=rank)
        write(
            backend,
            {**CHAIR, "id": "once", "code": "bolt", "model": "bolt"},
            {**CHAIR, "id": "twice", "code": "bolt bolt", "model": "bolt bolt"},
        )
        search = LampIndex.search().using("pg")

        def scores(field: Any) -> dict[str, float | None]:
            hits = search.query("bolt", fields=[field]).execute()
            return {hit.id: hit.score for hit in hits}

        code, model = scores(LampIndex.code), scores(LampIndex.model)
        assert code["once"] and code["once"] == code["twice"]
        assert model["once"] and model["twice"]
        assert model["once"] < model["twice"]

    def test_phrases_keep_the_place_of_a_stopword_and_stay_in_a_value(
        self, backend, lamps
    ) -> None:
        fields = (LampIndex.summary.boosted(1),)
        assert ids(lamps.query(sift.Phrase("lamp for a garden", fields))) == ["lamp"]
        assert ids(lamps.query(sift.Phrase("the lamp", fields))) == ["lamp"]
        assert ids(lamps.query(sift.Phrase("lamp garden", fields))) == []
        typed = (LampIndex.typed.boosted(1),)
        assert ids(lamps.query(sift.Phrase("cafe lighting", typed))) == ["lamp"]
        labels = (LampIndex.labels.boosted(1),)
        assert ids(lamps.query(sift.Phrase("sea view new", labels))) == []

    def test_negation_and_typed_syntax(self, lamps) -> None:
        assert ids(lamps.query(~sift.Match("AB-12/3"))) == ["chair"]
        assert ids(lamps.query(sift.UserQuery('"lamp for a garden"'))) == ["lamp"]

    @pytest.mark.parametrize("rank", ["ts_rank", "ts_rank_cd"])
    @pytest.mark.parametrize("normalization", [0, 2])
    def test_scores_follow_boosts_and_whole_words(
        self, search_backends, postgres_url, backend, rank, normalization
    ) -> None:
        backend = configure(
            search_backends, postgres_url, rank=rank, rank_normalization=normalization
        )
        write(
            backend,
            {**CHAIR, "id": "prefix", "model": "bolted"},
            {**CHAIR, "id": "whole", "model": "bolt"},
            {**CHAIR, "id": "plain", "plain": "bolt", "model": ""},
        )
        search = LampIndex.search().using("pg")
        model, plain = LampIndex.model, LampIndex.plain
        typing = search.query("bolt", fields=[model], prefix_last=True)
        assert ids(typing) == ["whole", "prefix"]
        fields = (model.boosted(9), plain.boosted(1))
        assert ids(search.query(sift.Match("bolt", fields))) == ["whole", "plain"]
        fields = (model.boosted(1), plain.boosted(9))
        assert ids(search.query(sift.Match("bolt", fields))) == ["plain", "whole"]

    def test_only_the_fields_own_length_lowers_its_score(
        self, search_backends, postgres_url, backend
    ) -> None:
        backend = configure(search_backends, postgres_url, rank_normalization=2)
        write(
            backend,
            {**CHAIR, "id": "a", "model": "bolt", "plain": "long " * 50},
            {**CHAIR, "id": "b", "model": "bolt x", "plain": ""},
        )
        fields = [LampIndex.model]
        a, b = LampIndex.search().using("pg").query("bolt", fields=fields).execute()
        assert (a.id, b.id) == ("a", "b")
        assert a.score and b.score
        assert a.score == pytest.approx(2 * b.score)

    def test_highlights_mark_the_original_text(self, lamps) -> None:
        index = LampIndex
        assert marked(lamps, "lamp", index.summary) == (
            "The <mark>Lamps</mark> for a garden",
        )
        assert marked(lamps, "dark  grey", index.colour) == ("<mark>Dark  Grey</mark>",)
        assert marked(lamps, "sea view", index.labels) == ("<mark>Sea View</mark>",)
        assert marked(lamps, "AB-12/3", index.model) == ("<mark>AB-12/3</mark> Rev ++",)
        typing = sift.Autocomplete("caf", (index.typed.boosted(1),))
        assert marked(lamps, typing, index.typed) == ("<mark>Caf</mark>é lighting",)
        fuzzy = sift.Fuzzy("gardne", (index.summary.boosted(1),))
        assert marked(lamps, fuzzy, index.summary) == (
            "The Lamps for a <mark>garden</mark>",
        )
        unlike = sift.Match("AB-12/3") & ~sift.Match("Lamps", (index.plain.boosted(1),))
        assert marked(lamps, unlike, index.summary) == ()

    def test_typos_are_counted_in_the_fields_own_tokens(self, backend, lamps) -> None:
        def fuzzy(text: str, *fields: Any) -> list[str]:
            chosen = tuple(field.boosted(1) for field in fields)
            return ids(lamps.query(sift.Fuzzy(text, chosen, typos=Typos(3, None))))

        index = LampIndex
        assert fuzzy("gardne", index.summary) == ["lamp"]
        assert fuzzy("dark  gery", index.colour) == ["lamp"]
        assert fuzzy("Rve", index.model) == ["lamp"]
        assert fuzzy("rve", index.model) == [], "two typos: the case and the swap"
        assert fuzzy("lightnig", index.typed) == ["lamp"]
        assert fuzzy("lame", index.typed) == []
        assert fuzzy("desk-lmap", index.code) == ["lamp"]
        assert fuzzy("lmap desk", index.code) == ["lamp"], "any of two words"
        write(backend, {**CHAIR, "id": "alone", "code": "lamp"})
        assert fuzzy("desk-lmap", index.code) == ["lamp"], "not a lamp alone"
        assert fuzzy("lmap", index.code) == ["alone", "lamp"]
        write(backend, {**CHAIR, "id": "typo", "summary": "Gardan"})
        assert fuzzy("garden", index.summary) == ["lamp", "typo"]

    def test_suggestions_use_the_words_as_written(self, backend, lamps) -> None:
        assert str(lamps.suggest("lihgting")) == "lighting"
        assert str(lamps.suggest("gardne", fields=[LampIndex.summary])) == "garden"
        write(backend, {**CHAIR, "id": "rex", "model": "Rex", "plain": "rev"})
        assert lamps.suggest("Rex", fields=[LampIndex.model]) is None
        assert lamps.suggest("the garden") is None

    def test_a_typo_in_another_field_or_a_gone_document_is_still_corrected(
        self, backend, lamps
    ) -> None:
        typed = [LampIndex.typed]
        other = {**CHAIR, "id": "other", "typed": "Garden", "plain": "gardne"}
        write(backend, other)
        assert str(lamps.suggest("gardne", fields=typed)) == "garden"
        assert lamps.suggest("gardne") is None
        write(backend, {**CHAIR, "id": "case", "model": "Gardne"})
        assert lamps.suggest("gardne", fields=[LampIndex.model]) is None
        assert str(lamps.suggest("gardne", fields=typed)) == "garden"
        backend.delete(LampIndex, ["case"]).wait()
        both = [LampIndex.model, LampIndex.typed]
        assert str(lamps.suggest("gardne", fields=both)) == "garden"

    def test_analyze_gives_tokens_without_their_tag(self, backend) -> None:
        assert backend.analyze(LampIndex, "typed", "Café") == ["ca", "caf", "cafe"]

    def test_awkward_text_is_stored_and_found_as_it_is(self, backend, lamps) -> None:
        colour = LampIndex.colour
        texts = [
            "it's \\ 'quoted' \\",
            "a | !b & (c) <-> d:*",
            "100% %(x)s :name",
            "\x01\x01model\x01rev",
            "é" * 3000,
        ]
        for text in texts:
            write(backend, {**CHAIR, "id": "odd", "colour": text})
            assert ids(lamps.query(text, fields=[colour])) == ["odd"], text
            assert ids(lamps.query(every(text, colour))) == ["odd"], text
        assert ids(lamps.query("dark\x00  grey", fields=[colour])) == ["lamp"]
        assert ids(lamps.query(sift.Match(" "))) == []

    def test_long_texts_are_searched_too(self, backend, lamps) -> None:
        words = " ".join(f"w{n}" for n in range(1000))
        assert ids(lamps.query(f"{words} garden", fields=[LampIndex.summary])) == [
            "lamp"
        ]
        few = " ".join(f"w{n}" for n in range(400))
        assert ids(lamps.query(f"{few} story", fields=[LampIndex.plain])) == ["lamp"]
        assert ids(lamps.query(every(f"{few} story"))) == []
        counted = sift.Match(f"{few} garden story", at_least=2)
        assert ids(lamps.query(counted)) == ["lamp"]
        body = " ".join(["again"] * 20_000) + " last"
        write(backend, {**CHAIR, "id": "long", "summary": body})
        assert ids(lamps.query(every("again last", LampIndex.summary))) == ["long"]

    def test_writes_and_rebuilds_replace_the_tokens(self, backend, lamps) -> None:
        changed = LampIndex.prepare({**LAMP, "colour": "Pale Blue"})
        backend.upsert(LampIndex, [changed]).wait()
        search = lamps.query("pale blue", fields=[LampIndex.colour])
        assert [hit.id for hit in asyncio.run(search.aexecute())] == ["lamp"]
        assert ids(lamps.query("dark  grey", fields=[LampIndex.colour])) == []
        rebuild = backend.start_rebuild(LampIndex)
        rebuild.upsert([changed]).wait()
        rebuild.promote()
        assert ids(search) == ["lamp"]
        assert ids(lamps.query("chairs")) == []

    def test_filters_facets_paging_and_collapse_work_on_analysed_searches(
        self, search_backends, postgres_url
    ) -> None:
        class ToolIndex(sift.Index):
            name = sift.TextField(analyzer=PRESETS["names"])
            kind = sift.KeywordField(filterable=True, facetable=True)

            class Meta:
                name = "sift_analysis_tools"

        backend = configure(search_backends, postgres_url, rank_normalization=2)
        backend.setup(ToolIndex)
        backend.clear(ToolIndex).wait()
        rows = [{"id": str(n), "name": "Hämmer", "kind": "ab"[n % 2]} for n in range(6)]
        backend.upsert(ToolIndex, [ToolIndex.prepare(row) for row in rows]).wait()
        search = ToolIndex.search().using("pg").query("hammer")
        assert ids(search.filter(ToolIndex.kind == "a")) == ["0", "2", "4"]
        found = search.facet(ToolIndex.kind.terms()).page(2, size=4).execute()
        assert (found.total, len(found.hits)) == (6, 2)
        assert {b.value: b.count for b in found.facets["kind"].buckets} == {
            "a": 3,
            "b": 3,
        }
        assert len(search.collapse(ToolIndex.kind).execute().hits) == 2

    def test_pg_trgm_compares_the_original_text(
        self, search_backends, postgres_url, backend
    ) -> None:
        backend = configure(search_backends, postgres_url, fuzzy=True)
        backend.setup(LampIndex)
        search = LampIndex.search().using("pg")
        query = sift.Fuzzy("lihgting", (LampIndex.typed.boosted(1),))
        assert ids(search.query(query).highlight(LampIndex.typed)) in ([], ["lamp"])
        query = sift.Fuzzy("lightin", (LampIndex.typed.boosted(1),))
        assert ids(search.query(query)) == ["lamp"]
