from python_sift.display.highlight import END, START, Snippets, fragments, snippet


def marked(text: str, *words: str) -> str:
    for word in words:
        text = text.replace(word, f"{START}{word}{END}")
    return text


def test_short_text_stays_whole():
    text = marked("a cabin in the woods", "cabin")
    assert fragments(text, Snippets(size=150)) == ("a <mark>cabin</mark> in the woods",)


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
    (html,) = fragments(text, Snippets(size=30))
    assert "&lt;b&gt;" in html and "<mark>lake</mark>" in html
