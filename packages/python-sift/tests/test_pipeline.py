from python_sift.text.analysis import Analyzer, Step
from python_sift.text.pipeline import tokens


def test_codes_can_keep_punctuation_and_also_match_their_parts():
    codes = Analyzer(
        "codes",
        tokenizer=Step("whitespace"),
        filters=(Step("word_parts"), Step("lowercase"), Step("unique")),
    )
    assert tokens(codes, "DeskLamp-40W 40W", searching=False) == (
        "desklamp-40w",
        "desklamp40w",
        "desk",
        "lamp",
        "40",
        "w",
        "40w",
    )
    assert tokens(codes, "हिन्दी cafe\u0301", searching=False) == ("हिन्दी", "cafe\u0301")


def test_filters_run_in_order_and_prefixes_are_only_stored():
    dutch = Analyzer(
        "dutch",
        filters=(
            Step("lowercase"),
            Step("stop", {"language": "nl"}),
            Step("length", {"min": 2, "max": 7}),
            Step("stemmer", {"language": "nl"}),
            Step("prefixes", {"min": 2, "max": 3}),
        ),
    )
    text = "De katten in 't achterhuis"
    assert tokens(dutch, text, searching=True) == ("kat",)
    assert tokens(dutch, text, searching=False) == ("ka", "kat")
