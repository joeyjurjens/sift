"""Looks: how facet values show, one aspect each, composed per facet."""

import pytest

from python_sift.display import looks
from python_sift.exceptions import ConfigurationError
from python_sift.params import Facet
from python_sift.results import Bucket
from python_sift.schema.fields import KeywordField


def test_colour_names_are_css_names_first():
    names = looks.ColourNames()
    spellings = ("Sky blue", "SKYBLUE", "sky-blue", "sky_blue", "Sky  Blue")
    assert {names.of(v) for v in spellings} == {"#87ceeb"}, (
        "CSS skyblue, however written"
    )
    assert names.of("Dark olive green") == "#556b2f"
    assert names.of("Navy blue") == "#000080", "the longest name in it: navy"
    assert names.of("Off-white") == "#ffffff"
    assert names.of("Burgundy") == "#dc2626", "not CSS: its colour family"
    assert names.of("Blueberry") is None, "whole words only"


def test_the_css_names_match_a_browsers():
    """The table is the CSS Color specification's; a browser knows it too."""
    from python_sift.display.colours import NAMED

    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - no browser installed here
            pytest.skip(f"No browser: {exc}")
        page = browser.new_page()
        found = page.evaluate(
            """names => names.map(name => {
                const context = document.createElement("canvas").getContext("2d");
                context.fillStyle = "#123456";
                context.fillStyle = name;
                return context.fillStyle;
            })""",
            list(NAMED),
        )
        browser.close()
    assert len(NAMED) == 148
    assert dict(zip(NAMED, found, strict=True)) == NAMED


def test_mapped_looks_match_the_value_or_its_text():
    labels = looks.Labels({"True": "In stock"})
    assert labels.of(True) == "In stock"
    with pytest.raises(ConfigurationError, match="#1e40af"):
        looks.Colours({"red": "red"})


def test_a_facet_composes_its_looks_the_first_answer_winning():
    colour = KeywordField(facetable=True)
    colour.name = "colour"
    facet = Facet(
        colour, labels={"navy": "Navy"}, looks=[looks.ColourNames()]
    ).with_looks(looks.Colours({"navy": "#000080"}))
    assert facet.label("navy") == "Navy" and facet.label("teal") == "teal"
    assert facet.look("colour", "navy") == "#000080", "the admin's goes first"
    assert facet.look("colour", "sky blue") == "#87ceeb"
    assert facet.kinds() == {"label", "colour"}
    described = facet.describe_buckets([Bucket("navy", 3), Bucket("plain", 1)])
    assert described[0] | {} == {
        "value": "navy",
        "label": "Navy",
        "count": 3,
        "selected": False,
        "colour": "#000080",
    }
    assert "colour" not in described[1]


def test_flags_from_country_or_language_codes():
    countries = looks.Flags()
    assert countries.of("NL") == "🇳🇱" and countries.of(" be ") == "🇧🇪"
    assert countries.of("sv") == "🇸🇻", "as a country, El Salvador"
    assert countries.of("xx") is None and countries.of("Netherlands") is None
    languages = looks.Flags(languages=True)
    assert languages.of("sv") == "🇸🇪", "as a language, Swedish"
    assert languages.of("en") == "🇬🇧" and languages.of("en-US") == "🇺🇸"
    assert languages.of("pt_BR") == "🇧🇷" and languages.of("ar") is None
    assert looks.Flags(languages={"en": "us"}).of("en") == "🇺🇸"
    assert looks.Flags.kind == looks.SYMBOL == looks.Symbols.kind
