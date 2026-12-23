"""Matching by sound: the keys, the field that stores them and the filter
that compares them, on every engine."""

import asyncio
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

import python_sift as sift
from python_sift.backends.base.variants import native_variants
from python_sift.backends.esfamily.compiler import FilterCompiler as EsFilters
from python_sift.backends.meilisearch.compiler import FilterCompiler as MeiliFilters
from python_sift.backends.solr.compiler import FilterCompiler as SolrFilters
from python_sift.backends.typesense.compiler import FilterCompiler as TypesenseFilters
from python_sift.schema import dimensions
from python_sift.testing.base import aids, ids
from python_sift.testing.fixtures import ENGINES
from python_sift.text.phonetics import phonetic_key, phonetic_keys


class PersonIndex(sift.Index):
    name = sift.TextField(null=True)
    name_sounds = sift.PhoneticField(variant_of="name")
    aliases = sift.ListField(sift.KeywordField())
    alias_sounds = sift.PhoneticField(variant_of="aliases")

    class Meta:
        name = "test_phonetics_people"


PEOPLE = [
    {"id": "smith", "name": "John Smith", "aliases": ["Steven Knight", "Phil"]},
    {"id": "smyth", "name": "Catherine Smyth", "aliases": []},
    {"id": "obrien", "name": "Séan O'Brien", "aliases": ["Философ"]},
    {"id": "unnamed", "name": None, "aliases": []},
]


@pytest.fixture(
    params=[
        "memory",
        "sqlite",
        *(pytest.param(name, marks=pytest.mark.containers) for name in ENGINES),
    ]
)
def people(
    request: pytest.FixtureRequest, search_backends: dict[str, Any]
) -> sift.Search[PersonIndex]:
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
    alias = "default" if request.param == "memory" else request.param
    if alias in ENGINES:
        request.getfixturevalue(f"{alias}_backend")
    search = PersonIndex.search().using(alias)
    backend = search.get_backend()
    backend.setup(PersonIndex)
    backend.upsert(PersonIndex, PersonIndex.prepare_many(PEOPLE)).wait()
    return search


@pytest.mark.parametrize(
    "spellings",
    [
        "Smith Smyth SMITHE",
        "Schmidt Schmitt Schmid",
        "Catherine Katherine Kathryn",
        "Stephen Steven Stefan",
        "John Jon",
        "Phillip Philip Filip",
        "Knight Night Nite",
        "Wright Right",
        "Meyer Meier Maier",
        "Thomas Tomas",
        "Marcia Marsha",
        "Geoff Jeff",
        "Leigh Lee",
        "White Whyte",
        "Hyde Hide",
        "Chris Kris",
        "Yvonne Ivonne",
        "Müller Muller Møller",
        "Łukasz Lukasz",
        "Strasse Straße",
        "O'Brien O’Brien Obrien",
    ],
)
def test_spellings_that_sound_alike_share_a_key(spellings: str):
    assert len(phonetic_keys(spellings)) == 1


@pytest.mark.parametrize(
    ("word", "key"),
    [
        ("Smith", "SM0"),
        ("judge", "JJ"),
        ("Watch", "WX"),
        ("lamb", "LM"),
        ("Maggie", "MK"),
        ("Bacchus", "BKS"),
        ("accident", "AKSTNT"),
        ("science", "SNS"),
        ("school", "SKL"),
        ("signed", "SNT"),
        ("nation", "NXN"),
        ("Xavier", "SFR"),
        ("taxi", "TKS"),
    ],
)
def test_a_word_is_read_by_its_sounds(word: str, key: str):
    assert phonetic_key(word) == key


@pytest.mark.parametrize(
    ("word", "key"),
    [
        ("AB12", "zab12"),
        ("Иван", "zиван"),
        ("हिन्दी", "zहिन्दी"),
        ("W", "zw"),
        ("42", "z42"),
    ],
)
def test_a_word_that_cannot_be_read_is_its_own_key(word: str, key: str):
    assert phonetic_key(word) == key


def test_text_has_the_key_of_each_word_once():
    assert phonetic_keys("Jon, John & Smith!") == ("JN", "SM0")
    assert phonetic_keys(" -- ") == ()


def test_stored_text_also_has_the_words_around_an_apostrophe():
    assert phonetic_keys("O'Brien") == ("OBRN",)
    assert phonetic_keys("O'Brien", parts=True) == ("OBRN", "O", "BRN")
    assert phonetic_keys("John's", parts=True) == ("JNS", "JN")
    for apostrophe in "’ʼ":
        typed = f"O{apostrophe}Brien"
        assert phonetic_keys(typed) == ("OBRN",)
        assert phonetic_keys(typed, parts=True) == ("OBRN", "O", "BRN")


@pytest.mark.parametrize(
    ("spelled", "sounding"), [("0", "Thai"), ("SM0", "Smith"), ("sm0", "Smith")]
)
def test_a_code_never_has_the_key_of_a_sound(spelled: str, sounding: str):
    # Meilisearch and Typesense compare keywords without case.
    assert phonetic_key(spelled).lower() != phonetic_key(sounding).lower()


def test_marks_without_a_letter_or_digit_are_no_words():
    assert phonetic_keys("❤\ufe0f \u0301 _") == ()
    assert phonetic_keys("I ❤\ufe0f Smith", parts=True) == ("I", "SM0")


@pytest.mark.parametrize(
    ("word", "key"), [("signed", "SNT"), ("signedly", "SKNTL"), ("magnet", "MKNT")]
)
def test_a_silent_g_depends_on_the_end_of_the_word(word: str, key: str):
    assert phonetic_key(word) == key


class PlaceIndex(sift.Index):
    title = sift.TextField(
        translate=sift.Translate(languages=("en", "nl"), default="en")
    )
    title_sounds = sift.PhoneticField(variant_of="title")

    class Meta:
        name = "test_phonetics_places"


def test_a_translated_field_sounds_as_in_the_language_of_the_search():
    search = PlaceIndex.search()
    backend = search.get_backend()
    backend.setup(PlaceIndex)
    place = {"id": "1", "title_en": "Knight", "title_nl": "Ridder"}
    (doc,) = PlaceIndex.prepare_many([place])
    assert doc.data["title_sounds_en"] == ["NT"]
    assert doc.data["title_sounds_nl"] == ["RTR"]
    backend.upsert(PlaceIndex, [doc]).wait()

    night = search.filter(PlaceIndex.title_sounds.sounds_like("Night"))
    assert ids(night.language("en")) == ["1"]
    assert ids(night.language("nl")) == []
    rider = PlaceIndex.title_sounds.sounds_like("Rider", operator=sift.Operator.OR)
    assert ids(search.filter(rider).language("nl")) == ["1"]


def test_the_field_stores_the_keys_of_its_fields_words():
    smith, _, _, unnamed = PersonIndex.prepare_many(PEOPLE)
    assert smith.data["name"] == "John Smith"
    assert smith.data["name_sounds"] == ["JN", "SM0"]
    assert smith.data["alias_sounds"] == ["STFN", "NT", "FL"]
    assert unnamed.data["name_sounds"] == []


def test_engines_never_fill_the_field_themselves():
    assert native_variants(PersonIndex) == {}


def test_every_word_must_sound_like_one_in_the_document(people):
    sounds_like = PersonIndex.name_sounds.sounds_like
    assert set(ids(people.filter(sounds_like("Smithe")))) == {"smith", "smyth"}
    assert ids(people.filter(sounds_like("smyth jon"))) == ["smith"]
    assert ids(people.filter(sounds_like("Kathryn Jones"))) == []
    for typed in ("Obrian", "O’Brian", "O Brian", "Brian"):
        assert ids(people.filter(sounds_like(typed))) == ["obrien"]


def test_one_word_is_enough_with_or(people):
    node = PersonIndex.name_sounds.sounds_like(
        "Kathryn Obrien", operator=sift.Operator.OR
    )
    assert set(ids(people.filter(node))) == {"obrien", "smyth"}


def test_a_list_is_matched_by_the_words_of_all_its_values(people):
    sounds_like = PersonIndex.alias_sounds.sounds_like
    assert ids(people.filter(sounds_like("Stephen Nite"))) == ["smith"]
    assert ids(people.filter(sounds_like("ФИЛОСОФ"))) == ["obrien"]


@pytest.mark.parametrize("operator", list(sift.Operator))
def test_text_without_words_matches_nothing(people, operator: sift.Operator):
    nothing = PersonIndex.name_sounds.sounds_like(" -- ", operator=operator)
    assert ids(people.filter(nothing)) == []
    assert people.exclude(nothing).execute().total == len(PEOPLE)


def test_it_combines_with_text_searches_and_other_filters(people):
    sounds_like = PersonIndex.name_sounds.sounds_like
    assert ids(people.query("Catherine").filter(sounds_like("Smith"))) == ["smyth"]
    either = sounds_like("Jon") | sounds_like("Brian")
    assert set(ids(people.filter(either))) == {"obrien", "smith"}
    assert set(ids(people.exclude(sounds_like("Smith")))) == {"obrien", "unnamed"}


def test_keys_do_not_match_typed_text(people):
    assert ids(people.query("JN")) == []


def test_it_matches_in_async_searches(people):
    search = people.filter(PersonIndex.name_sounds.sounds_like("Jon"))
    assert asyncio.run(aids(search)) == ["smith"]


def test_engines_filter_on_the_keys_made_in_python():
    node = PersonIndex.name_sounds.sounds_like("Jon Smyth")
    assert EsFilters(PersonIndex).compile(node)["bool"]["filter"] == [
        {"term": {"name_sounds": "JN"}},
        {"term": {"name_sounds": "SM0"}},
    ]
    assert SolrFilters(PersonIndex).compile(node)["bool"]["must"] == [
        {"term": {"f": "name_sounds", "query": "JN"}},
        {"term": {"f": "name_sounds", "query": "SM0"}},
    ]
    for compiler in (MeiliFilters, TypesenseFilters):
        compiled = compiler(PersonIndex, "hosted").compile(node)
        assert "JN" in compiled
        assert "SM0" in compiled
        assert "Smyth" not in compiled


class SiteNames:
    def keys(self) -> list[str]:
        return ["north", "south"]

    def default_key(self) -> None:
        return None

    def varying_fields(self, cls: type) -> tuple[str, ...]:
        return ()

    def value(self, obj: Any, name: str, key: str) -> Any:
        return obj[name][key]


def test_a_varying_field_sounds_as_for_the_key_of_the_search():
    class ContactIndex(sift.Index):
        contact = sift.TextField(per="site")
        contact_sounds = sift.PhoneticField(variant_of="contact")

        class Meta:
            name = "test_phonetics_contacts"

    dimensions.register("site", SiteNames())
    try:
        search = ContactIndex.search()
        backend = search.get_backend()
        backend.setup(ContactIndex)
        contact = {"id": "1", "contact": {"north": "Smith", "south": "Meyer"}}
        backend.upsert(ContactIndex, ContactIndex.prepare_many([contact])).wait()
        found = search.filter(ContactIndex.contact_sounds.sounds_like("Smyth"))
        assert ids(found.for_keys(site="north")) == ["1"]
        assert ids(found.for_keys(site="south")) == []
    finally:
        dimensions.register("site", None)
