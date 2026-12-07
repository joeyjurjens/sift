from python_sift.display.highlight import (
    END,
    START,
    Snippets,
    Typed,
    fragments,
    narrow,
    render,
    snippet,
)
from python_sift.query.nodes import Autocomplete, Match, Phrase, UserQuery


def marked(text: str, *words: str) -> str:
    for word in words:
        text = text.replace(word, f"{START}{word}{END}")
    return text


def test_short_text_stays_whole():
    text = marked("a cabin in the woods", "cabin")
    assert fragments(text, Snippets(size=150), Typed()) == (
        "a <mark>cabin</mark> in the woods",
    )


def test_fragments_around_matches_cut_at_words():
    text = marked("lorem ipsum " * 20 + "lake " + "dolor sit " * 20, "lake")
    (fragment,) = snippet(text, Snippets(size=40, count=3))
    assert fragment.startswith("…") and fragment.endswith("…")
    assert f"{START}lake{END}" in fragment
    words = fragment.strip("…").split()
    assert all(
        word in {"lorem", "ipsum", "dolor", "sit", f"{START}lake{END}"}
        for word in words
    )


def test_nearby_matches_share_a_fragment_and_count_limits():
    text = marked("x " * 100 + "sea and sea " + "y " * 100 + "sea " + "z " * 100, "sea")
    parts = snippet(text, Snippets(size=40, count=1))
    assert len(parts) == 1 and parts[0].count(START) == 2


def test_a_cut_phrase_match_stays_balanced():
    text = "w " * 50 + f"{START}sea view{END}" + " w" * 50
    for part in snippet(text, Snippets(size=8, count=1)):
        assert part.count(START) == part.count(END)


def test_markup_is_escaped():
    text = marked("<b>bold</b> lake " + "word " * 60, "lake")
    (html,) = fragments(text, Snippets(size=30), Typed())
    assert "&lt;b&gt;" in html and "<mark>lake</mark>" in html


def narrowed(text: str, query: Match | UserQuery | Autocomplete) -> str:
    return render(narrow(text, Typed.of(query)))


def test_a_word_matched_only_by_the_typed_prefix_marks_the_prefix():
    text = marked("Lars Henriksen", "Henriksen")
    hen = Match("hen", prefix_last=True)
    assert narrowed(text, hen) == "Lars <mark>Hen</mark>riksen"
    assert narrowed(text, Autocomplete("hen")) == "Lars <mark>Hen</mark>riksen"


def test_words_matched_whole_stay_marked_whole():
    text = marked("night train", "night", "train")
    typing = Match("night trai", prefix_last=True)
    assert narrowed(text, typing) == "<mark>night</mark> <mark>trai</mark>n"
    whole = Match("night train", prefix_last=True)
    assert narrowed(text, whole) == "<mark>night</mark> <mark>train</mark>"


def test_without_a_prefix_marks_stay_as_the_engine_made_them():
    text = marked("Lars Henriksen", "Henriksen")
    assert narrowed(text, Match("hen")) == "Lars <mark>Henriksen</mark>"


def test_the_prefix_is_measured_on_the_text_ignoring_case_and_accents():
    assert narrowed(marked("Zoë", "Zoë"), Match("zo", prefix_last=True)) == (
        "<mark>Zo</mark>ë"
    )
    zoella = marked("Zoëlla", "Zoëlla")
    assert narrowed(zoella, Match("zoe", prefix_last=True)) == "<mark>Zoë</mark>lla"
    combining = marked("Zoe\u0308lla", "Zoe\u0308lla")
    typed = Match("ZOË", prefix_last=True)
    assert narrowed(combining, typed) == "<mark>Zoe\u0308</mark>lla"
    assert narrowed(marked("Zoë", "Zoë"), typed) == "<mark>Zoë</mark>"


def test_a_stemmed_match_of_a_typed_word_stays_whole():
    run = Match("run", prefix_last=True)
    assert narrowed(marked("running fast", "running"), run) == (
        "<mark>running</mark> fast"
    )
    assert narrowed(marked("trains", "trains"), Match("train", prefix_last=True)) == (
        "<mark>trains</mark>"
    )


def test_a_mark_of_only_the_prefix_widens_to_a_word_matched_whole():
    """Meilisearch marks the typed start; a whole match is marked whole."""
    partial = f"{START}run{END}ning"
    assert narrowed(partial, Match("run", prefix_last=True)) == "<mark>running</mark>"
    started = f"{START}Hen{END}riksen"
    assert narrowed(started, Match("hen", prefix_last=True)) == (
        "<mark>Hen</mark>riksen"
    )


def test_typed_syntax_prefixes_only_a_last_plain_word():
    text = marked("Lars Henriksen", "Lars", "Henriksen")
    typed = UserQuery("lars -x hen", prefix_last=True)
    assert narrowed(text, typed) == "<mark>Lars</mark> <mark>Hen</mark>riksen"
    quoted = UserQuery('lars "hen"', prefix_last=True)
    assert narrowed(text, quoted) == "<mark>Lars</mark> <mark>Henriksen</mark>"


def test_phrase_marks_are_left_alone():
    text = f"{START}night train{END}"
    query = Match("tr", prefix_last=True) & Phrase("night train")
    assert render(narrow(text, Typed.of(query))) == "<mark>night train</mark>"
