"""Variants: one value stored several ways. Declaring them wrong fails at
once, with what to do instead."""

import pytest

from python_sift.exceptions import ConfigurationError
from python_sift.schema.fields import KeywordField, ListField, TextField
from python_sift.schema.index import Index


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
    from python_sift.query.profiles import Matching, Profile, Searched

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
    from python_sift.query.profiles import Profile

    code = KeywordField()
    with pytest.raises(ConfigurationError, match=message):
        type("Broken", (Index,), {"code": code, name: Profile(code)})


def test_configured_profiles_replace_or_add_to_the_codes(monkeypatch):
    from python_sift import configuration
    from python_sift.query.profiles import Matching, Profile, Searched

    class Shop(Index):
        title = TextField(searchable=True)
        title_typed = TextField(variant_of="title", searchable=True)
        body = TextField(searchable=True)
        sku = KeywordField(filterable=True)

        main = Profile(Searched(title, boost=2), body)

        class Meta:
            name = "variants_configured"

    settings = configuration.IndexSettings(
        profiles={
            "main": configuration.ProfileSettings(
                (
                    Searched("title", 5),
                    Searched("title_typed", 1, Matching.PREFIX),
                    Searched("gone", 3),  # no longer a field: left out
                    Searched("sku", 2),  # not searched: left out
                ),
                label="Shop search",
            ),
            "autocomplete": configuration.ProfileSettings(
                (Searched("title_typed", 1, Matching.PREFIX),)
            ),
            "empty": configuration.ProfileSettings((Searched("gone", 1),)),
        }
    )
    monkeypatch.setattr(configuration, "provider", lambda index: settings)
    found = Shop.get_profiles()
    main = found["main"]
    assert [(e.name, e.boost) for e in main.entries] == [
        ("title", 5),
        ("title_typed", 1),
    ]
    assert main.label == "Shop search"
    assert "empty" not in found, "nothing left that fits: not a profile"
    assert [b.field for b in Shop.autocomplete_fields()] == ["title_typed"]
    assert Shop.search().query("kettle").spec.query is not None


def test_variants_added_by_configuration(monkeypatch):
    from python_sift import configuration

    class Shop(Index):
        title = TextField(searchable=True)
        tags = ListField(KeywordField(), filterable=True)

        class Meta:
            name = "variants_added"

    settings = configuration.IndexSettings(
        added=(
            configuration.AddedField(
                "title_exact",
                "keyword",
                variant_of="title",
                filterable=True,
                sortable=True,
            ),
            configuration.AddedField(
                "tag_words", "text", variant_of="tags", searchable=True
            ),
        )
    )
    monkeypatch.setattr(configuration, "provider", lambda index: settings)
    fields = Shop.get_fields()
    assert fields["title_exact"].variant_of == "title"
    assert isinstance(fields["tag_words"], ListField), "a list's variant holds a list"

    class Product:
        id = 1
        title = "Copper kettle"
        tags = ("steel", "kitchen")

    doc = Shop.prepare(Product())
    assert doc.data["title_exact"] == "Copper kettle"
    assert doc.data["tag_words"] == ["steel", "kitchen"]


def test_an_added_variant_needs_its_field():
    from python_sift import configuration

    class Shop(Index):
        title = TextField(searchable=True)

        class Meta:
            name = "variants_missing"

    with pytest.raises(ConfigurationError, match="isn't a field"):
        configuration.build(
            Shop, configuration.AddedField("x", "keyword", variant_of="nope")
        )
