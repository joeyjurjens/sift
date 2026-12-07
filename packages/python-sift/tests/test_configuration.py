import datetime as dt
from decimal import Decimal

import pytest

import python_sift as sift
from python_sift import configuration
from python_sift.configuration import AddedField, FieldSettings, IndexSettings, coerce
from python_sift.exceptions import ConfigurationError
from python_sift.schema.attributes import Attributes, sample


class LampIndex(sift.Index):
    name = sift.TextField(boost=2)
    brand = sift.KeywordField(filterable=True)
    specs = Attributes("specs")
    computed = Attributes(
        lambda lamp: {"lumen": (lamp["specs"] or {}).get("watts", 0) * 10}
    )

    class Meta:
        name = "config_lamps"


LAMPS = [
    {
        "id": 1,
        "name": "Desk lamp",
        "brand": "Lumo",
        "specs": {"watts": 40, "color": "red"},
    },
    {
        "id": 2,
        "name": "Floor lamp",
        "brand": "Lumo",
        "specs": {"watts": "60", "dimmable": "true"},
    },
    {"id": 3, "name": "Clip lamp", "brand": "Nox", "specs": None},
]


@pytest.fixture(autouse=True)
def reset():
    previous = configuration.provider
    yield
    configuration.use(previous)


def configure(**settings):
    value = IndexSettings(**settings)
    configuration.use(lambda index: value if index is LampIndex else None)


def test_without_configuration_the_code_fields_are_used():
    assert LampIndex.get_fields() is LampIndex._fields


def test_overrides_apply_to_copies():
    configure(fields={"name": FieldSettings(boost=5, searchable=False, label="Title")})
    name = LampIndex.field("name")
    assert (name.boost, name.searchable, name.label) == (5, False, "Title")
    assert LampIndex.name.boost == 2, "the code's field is unchanged"
    assert LampIndex.searchable_fields() == ()


def test_added_fields_read_attributes_and_coerce_values():
    configure(
        added=(
            AddedField("watts", "integer", "specs", "watts", filterable=True),
            AddedField("dimmable", "boolean", "specs", "dimmable"),
            AddedField("lumen", "integer", "computed", "lumen"),
        )
    )
    docs = {doc.id: doc.data for doc in LampIndex.prepare_many(LAMPS)}
    assert (docs["1"]["watts"], docs["2"]["watts"], docs["3"]["watts"]) == (
        40,
        60,
        None,
    )
    assert docs["2"]["dimmable"] is True
    assert docs["1"]["lumen"] == 400


def test_invalid_configuration_is_refused():
    for added, message in [
        (AddedField("Bad Name", "keyword", "specs", "x"), "valid field name"),
        (AddedField("x", "keyword", "nowhere", "x"), "no attribute source"),
        (AddedField("x", "color", "specs", "x"), "Unknown field type"),
        (AddedField("brand", "keyword", "specs", "x"), "clashes"),
    ]:
        configure(added=(added,))
        with pytest.raises(ConfigurationError, match=message):
            LampIndex.get_fields()


def test_effective_fields_are_cached_per_configuration():
    configure(fields={"brand": FieldSettings(facetable=True)})
    assert LampIndex.get_fields() is LampIndex.get_fields()
    first = LampIndex.get_fields()
    configure(fields={"brand": FieldSettings(facetable=False)})
    assert LampIndex.get_fields() is not first


def test_schema_signature_changes_with_storage_relevant_settings():
    before = configuration.schema_signature(LampIndex)
    configure(fields={"name": FieldSettings(label="Title")})
    assert configuration.schema_signature(LampIndex) == before, (
        "labels don't touch storage"
    )
    configure(fields={"name": FieldSettings(language="nl")})
    assert configuration.schema_signature(LampIndex) != before


@pytest.mark.parametrize(
    ("type_", "value", "expected"),
    [
        ("integer", "42", 42),
        ("integer", "lots", None),
        ("float", "2.5", 2.5),
        ("decimal", 3, Decimal("3")),
        ("boolean", "false", False),
        ("date", "2026-12-02", dt.date(2026, 12, 2)),
        ("keyword", 7, "7"),
        ("keyword", "", None),
    ],
)
def test_settings_values_are_coerced_to_the_field_type(type_, value, expected):
    field = configuration.FIELD_TYPES[type_](null=True)
    assert coerce(field, value) == expected


def test_sample_lists_keys_with_examples_and_a_guessed_type():
    found = {s.key: s for s in sample(LampIndex._attributes["specs"], LAMPS)}
    assert found["watts"].count == 2
    assert found["watts"].type == "integer"
    assert found["color"].examples == ("red",)
    assert found["dimmable"].type == "keyword"


def test_text_searches_read_a_configured_main_profile():
    from python_sift.query.nodes import FieldBoost, Match
    from python_sift.query.profiles import Searched

    class NoteIndex(sift.Index):
        title = sift.TextField()
        body = sift.TextField()

        class Meta:
            name = "config_notes"

    settings = IndexSettings(
        profiles={"main": configuration.ProfileSettings((Searched("body", 4),))}
    )
    configuration.use(lambda index: settings if index is NoteIndex else None)
    query = NoteIndex.search("kettle").spec.query
    assert query == Match("kettle", fields=(FieldBoost("body", 4),))
