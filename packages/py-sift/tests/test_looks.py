"""Looks: how facet values show, one aspect each, composed per facet."""

import pytest

from sift import looks
from sift.fields import KeywordField
from sift.params import Facet
from sift.query.facets import Bucket


def test_colour_names_read_colours_from_the_words():
    names = looks.ColourNames()
    assert names.of("Navy blue") == names.of("sky BLUE") == "#2563eb"
    assert names.of("Burgundy") == "#dc2626"
    assert names.of("Blueberry") is None, "whole words only"


def test_mapped_looks_match_the_value_or_its_text():
    labels = looks.Labels({"True": "In stock"})
    assert labels.of(True) == "In stock"
    with pytest.raises(ValueError, match="#1e40af"):
        looks.Colours({"red": "red"})


def test_a_facet_composes_its_looks_the_first_answer_winning():
    colour = KeywordField(facetable=True)
    colour.name = "colour"
    facet = Facet(
        colour, labels={"navy": "Navy"}, looks=[looks.ColourNames()]
    ).with_looks(looks.Colours({"navy": "#000080"}))
    assert facet.label("navy") == "Navy" and facet.label("teal") == "teal"
    assert facet.look("colour", "navy") == "#000080", "the admin's goes first"
    assert facet.look("colour", "sky blue") == "#2563eb"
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
