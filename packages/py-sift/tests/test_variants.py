"""Variants: one value stored several ways. Declaring them wrong fails at
once, with what to do instead."""

import pytest

from sift.exceptions import ConfigurationError
from sift.fields import KeywordField, ListField, TextField
from sift.index import Index


def test_a_variant_takes_its_fields_value():
    class Shop(Index):
        title = TextField()
        title_exact = KeywordField(variant_of="title", filterable=True)
        tags = ListField(KeywordField())
        tag_words = ListField(TextField(), variant_of="tags")

        class Meta:
            name = "variants_shop"

    class Product:
        id = 1
        title = "Copper kettle"
        tags = ("steel", "kitchen")

    doc = Shop.prepare(Product())
    assert doc.data["title_exact"] == "Copper kettle"
    assert doc.data["tag_words"] == ["steel", "kitchen"]
    assert Shop.get_field("title_exact").variant_of == "title"
    assert Shop.get_field("title_exact").grouped_from is None


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"a": KeywordField(variant_of="missing")}, "isn't a field"),
        (
            {
                "a": TextField(),
                "b": KeywordField(variant_of="a"),
                "c": KeywordField(variant_of="b"),
            },
            "make it a variant of a",
        ),
        (
            {"a": ListField(KeywordField()), "b": KeywordField(variant_of="a")},
            "declare it as a ListField",
        ),
    ],
)
def test_wrong_variants_fail_at_once(fields, message):
    with pytest.raises(ConfigurationError, match=message):
        type("Broken", (Index,), {**fields, "__qualname__": "Broken"})


def test_a_variant_has_no_source_of_its_own():
    with pytest.raises(ConfigurationError, match="no source"):
        KeywordField(variant_of="title", source="other")


def test_profiles_read_what_they_name():
    from sift.profiles import Matching, Profile, Searched

    class Shop(Index):
        title = TextField()
        title_typed = TextField(variant_of="title", autocomplete=True)
        typing = Profile(Searched(title_typed, match=Matching.PREFIX))

        class Meta:
            name = "profiles_shop"

    assert set(Shop.get_profiles()) == {"main", "autocomplete", "typing"}
    assert Shop.typing.name == "typing"
    node = Shop.search().query("cop", profile="typing").spec.query
    assert type(node).__name__ == "Autocomplete"
    with pytest.raises(Exception, match="no search profile 'nope'"):
        Shop.search().query("x", profile="nope")


@pytest.mark.parametrize(
    ("name", "message"),
    [("search", "can't be named like Index's own"), ("main", "isn't searchable")],
)
def test_wrong_profiles_fail_at_once(name, message):
    from sift.profiles import Profile

    code = KeywordField()
    with pytest.raises(ConfigurationError, match=message):
        type("Broken", (Index,), {"code": code, name: Profile(code)})
