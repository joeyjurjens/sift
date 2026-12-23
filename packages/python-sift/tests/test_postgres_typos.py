"""Typos counted among an index's words, on PostgreSQL without extensions."""

import random
import threading
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa

from python_sift.backends.base.features import Feature, Support
from python_sift.backends.base.handler import backends
from python_sift.backends.postgres import PostgresBackend
from python_sift.query import spelling
from python_sift.query.nodes import FieldBoost, Fuzzy, Match
from python_sift.query.search import Search
from python_sift.query.typos import Typos
from python_sift.schema.fields import TextField
from python_sift.schema.index import Index

TYPO_FEATURES = {
    Feature.TEXT_FUZZY,
    Feature.TEXT_SUGGEST,
    Feature.TEXT_TYPO_RULES,
    Feature.TEXT_TYPO_PER_SEARCH,
    Feature.TEXT_TYPO_EXACT_WORDS,
}
ONE_TYPO = Typos(one_from=3, two_from=None)


class NoteIndex(Index):
    title = TextField(boost=3)
    body = TextField()

    class Meta:
        name = "sift_typo_notes"


NOTES = [
    {"id": 1, "title": "Harbour walk", "body": "The lighthouse near the harbour"},
    {"id": 2, "title": "Mountain hut", "body": "A hut with a view of the lake"},
    {"id": 3, "title": "Lakes by bicycle", "body": "Cycling past the mountain"},
]


@pytest.fixture
def plain_url(postgres_url: str) -> sa.URL:
    """A schema of its own as the whole search path, so functions of the
    extensions other tests create in ``public`` can't be called."""
    url = sa.make_url(postgres_url).set(drivername="postgresql+psycopg")
    engine = sa.create_engine(url)
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE SCHEMA IF NOT EXISTS sift_typos"))
    engine.dispose()
    return url.update_query_dict({"options": "-csearch_path=sift_typos"})


def configure(
    search_backends: dict[str, Any], url: sa.URL, **options: Any
) -> PostgresBackend:
    search_backends["pg"] = {
        "BACKEND": "python_sift.backends.postgres.PostgresBackend",
        "OPTIONS": {"url": url, **options},
    }
    backends.close_all()
    backend = backends["pg"]
    assert isinstance(backend, PostgresBackend)
    return backend


@pytest.fixture
def backend(
    search_backends: dict[str, Any], plain_url: sa.URL
) -> Iterator[PostgresBackend]:
    backend = configure(search_backends, plain_url)
    backend.setup(NoteIndex)
    backend.clear(NoteIndex).wait()
    write(backend, *NOTES)
    yield backend
    backend.close()


def write(backend: PostgresBackend, *notes: dict[str, Any]) -> None:
    backend.upsert(NoteIndex, [NoteIndex.prepare(note) for note in notes]).wait()


def notes() -> Search[NoteIndex]:
    return NoteIndex.search().using("pg")


def found(
    text: str, rules: Typos | None = None, fields: tuple[FieldBoost, ...] = ()
) -> list[str]:
    search = notes().query(Fuzzy(text, fields=fields, typos=rules))
    return [hit.id for hit in search.execute()]


def listed(backend: PostgresBackend, name: str = NoteIndex._meta.name) -> set[str]:
    table = backend.words.table
    rows = backend.run(sa.select(table.c.word).where(table.c.index_name == name))
    return {word for (word,) in rows}


@pytest.mark.parametrize(
    ("options", "support"), [({}, Support.EMULATED), ({"fuzzy": True}, Support.NATIVE)]
)
def test_sift_does_typos_unless_pg_trgm_is_chosen(search_backends, options, support):
    url = sa.make_url("postgresql+psycopg://localhost/unused")
    backend = configure(search_backends, url, **options)
    assert all(backend.features.has(feature) for feature in TYPO_FEATURES)
    assert backend.features.support(Feature.TEXT_FUZZY) is support
    assert backend.features.support(Feature.TEXT_SUGGEST) is support
    assert backend.features.support(Feature.TEXT_TYPO_RULES) is Support.EMULATED
    assert backend.approximate_typos is (support is Support.NATIVE)


@pytest.mark.containers
class TestCountedTypos:
    @pytest.mark.parametrize("typed", ["harbor", "harbuor", "hharbour", "herbour"])
    def test_a_letter_less_swapped_more_or_other_is_one_typo(self, backend, typed):
        assert found(typed, ONE_TYPO) == ["1"]

    def test_two_typos_need_rules_that_forgive_two(self, backend) -> None:
        assert found("lihgthuose", ONE_TYPO) == []
        assert found("lihgthuose", Typos(one_from=3, two_from=8)) == ["1"]

    def test_the_words_near_a_typed_one_are_those_sift_counts_near(
        self, backend
    ) -> None:
        letters = random.Random(4)
        words = {
            "".join(letters.choices("abcdé", k=letters.randint(1, 8)))
            for _ in range(3000)
        }
        backend.words.clear("random")
        backend.words.add("random", words)
        typed = {
            word: spelling.max_distance(word)
            for word in letters.sample(sorted(words), 40)
        }
        assert backend.words.near("random", typed) == {
            word: {w for w in words if spelling.distance(word, w, edits) <= edits}
            for word, edits in typed.items()
        }

    def test_a_word_spelled_right_ranks_before_one_with_a_typo(self, backend) -> None:
        write(
            backend,
            {"id": 4, "title": "Red lamp", "body": ""},
            {"id": 5, "title": "Red damp", "body": ""},
        )
        assert found("lamp", ONE_TYPO) == ["4", "5"]
        assert found("damp", ONE_TYPO) == ["5", "4"]

    @pytest.mark.parametrize("rank", ["ts_rank", "ts_rank_cd"])
    def test_words_that_look_alike_dont_lower_a_score(
        self, search_backends, plain_url, backend, rank
    ) -> None:
        def score(query: Fuzzy | Match) -> float:
            hits = notes().query(query).execute().hits
            [score] = [hit.score for hit in hits if hit.id == "1"]
            assert score is not None
            return score

        backend = configure(search_backends, plain_url, rank=rank)
        alone = score(Fuzzy("harbour"))
        assert alone == pytest.approx(score(Match("harbour")))
        alike = {"id": 6, "title": "Harbours harbor arbour harbur", "body": ""}
        write(backend, alike)
        assert score(Fuzzy("harbour")) == pytest.approx(alone)

    def test_other_forms_of_a_corrected_word_match_too(self, backend) -> None:
        assert set(found("montain")) == {"2", "3"}
        assert set(found("lkae", ONE_TYPO)) == {"2", "3"}

    def test_only_the_chosen_fields_count(self, backend) -> None:
        assert found("montain", fields=(FieldBoost("title"),)) == ["2"]
        assert found("montain", fields=(FieldBoost("body"),)) == ["3"]

    def test_the_corrected_word_is_highlighted(self, backend) -> None:
        search = notes().query(Fuzzy("lihgthouse")).highlight(NoteIndex.body)
        [hit] = search.execute().hits
        assert "lighthouse</" in str(hit.highlights["body"])

    def test_quotes_and_operators_are_never_query_syntax(self, backend) -> None:
        assert set(found("harbuor' | 'hut")) == {"1", "2"}
        assert found("harbuor') & !'harbour") == ["1"]
        assert found("!!! & |") == []
        assert str(notes().suggest("harbuor' | 'hut")) == "harbour' | 'hut"

    def test_a_long_text_is_searched_too(self, backend) -> None:
        text = " ".join(f"word{n}" for n in range(1500))
        assert found(f"{text} harbuor", ONE_TYPO) == ["1"]

    def test_new_words_are_found_and_words_of_gone_documents_find_nothing(
        self, backend
    ) -> None:
        assert found("windmil") == []
        write(backend, {"id": 2, "title": "Windmill", "body": ""})
        assert found("windmil") == ["2"]
        backend.delete(NoteIndex, ["2"]).wait()
        assert found("windmil") == []
        assert notes().suggest("windmil") is None

    def test_a_rebuild_lists_only_the_words_of_the_new_documents(self, backend) -> None:
        rebuild = backend.start_rebuild(NoteIndex)
        rebuild.upsert([NoteIndex.prepare({**NOTES[1], "body": "Quiet"})]).wait()
        assert found("harbuor") == ["1"], "the old documents stay meanwhile"
        rebuild.promote()
        assert listed(backend) == {"mountain", "hut", "quiet"}
        assert listed(backend, f"{NoteIndex._meta.name}#rebuild") == set()
        assert (found("harbuor"), found("montain")) == ([], ["2"])

    def test_an_aborted_rebuild_and_a_cleared_index_leave_no_words(
        self, backend
    ) -> None:
        before = listed(backend)
        rebuild = backend.start_rebuild(NoteIndex)
        rebuild.upsert([NoteIndex.prepare({**NOTES[0], "body": "Quiet"})]).wait()
        rebuild.abort()
        assert listed(backend) == before
        assert listed(backend, f"{NoteIndex._meta.name}#rebuild") == set()
        backend.clear(NoteIndex).wait()
        assert listed(backend) == set()

    def test_a_word_too_long_to_list_is_still_found_as_typed(self, backend) -> None:
        word = "".join(random.Random(5).choices("abcdefghij", k=1900))
        write(backend, {"id": 7, "title": word, "body": ""})
        assert found(word) == ["7"]
        assert word not in listed(backend)

    def test_writers_of_the_same_new_words_dont_wait_for_each_other(
        self, backend
    ) -> None:
        def write_in_opposite_order() -> None:
            with backend.connection.atomic():
                write(backend, {"id": 9, "title": "Zeppelin", "body": ""})
                write(backend, {"id": 10, "title": "Yacht", "body": ""})

        other = threading.Thread(target=write_in_opposite_order, daemon=True)
        with backend.connection.atomic():
            write(backend, {"id": 11, "title": "Yacht", "body": ""})
            other.start()
            other.join(timeout=10)
            assert not other.is_alive()
            write(backend, {"id": 12, "title": "Zeppelin", "body": ""})
        assert set(found("zepelin")) == {"9", "12"}
        assert set(found("yahct")) == {"10", "11"}

    def test_suggestions_correct_words_and_keep_stopwords(self, backend) -> None:
        suggestion = notes().suggest("the harbuor by a laek")
        assert suggestion is not None
        assert suggestion.corrections == {"harbuor": "harbour", "laek": "lake"}
        assert str(notes().suggest("teh harbour")) == "the harbour"

    def test_suggestions_keep_words_that_find_documents_in_another_form(
        self, backend
    ) -> None:
        assert "mountains" not in listed(backend)
        assert notes().suggest("mountains") is None

    def test_suggestions_come_from_the_chosen_fields(self, backend) -> None:
        assert notes().suggest("lighthose", fields=[NoteIndex.title]) is None
        in_body = notes().suggest("lighthose", fields=[NoteIndex.body])
        assert str(in_body) == "lighthouse"
