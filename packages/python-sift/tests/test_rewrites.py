import asyncio
import threading
from dataclasses import replace

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.exceptions import InvalidRule
from python_sift.query import curation, rewrite
from python_sift.query.curation import Curation, MatchType
from python_sift.query.nodes import (
    And,
    DocumentIds,
    Everything,
    Match,
    Not,
    Operator,
    Or,
    Pinned,
    UserQuery,
)
from python_sift.query.synonyms import expand, parse
from python_sift.testing import PLACES, ConformancePlaceIndex

PlaceIndex = ConformancePlaceIndex


class Shelf(sift.Index):
    """A main profile matching words in one field and prefixes in another."""

    name = sift.TextField(searchable=True)
    name_typed = sift.TextField(variant_of="name", searchable=True)

    main = sift.Profile(
        sift.Searched(name, boost=2),
        sift.Searched(name_typed, match=sift.Matching.PREFIX),
    )

    class Meta:
        name = "rewrites_shelf"


SHELVES = [
    {"id": "1", "name": "Desk lamp"},
    {"id": "2", "name": "Floor lamp"},
    {"id": "3", "name": "Lampshade"},
]


class TestSynonyms:
    rules = parse(["tv, television, telly", "ipod, i-pod => ipod", "new york, nyc"])

    def test_equivalents_expand_both_ways(self):
        assert expand(Match("telly"), self.rules) == Match("tv television telly")
        assert expand(Match("cheap tv"), self.rules) == Match(
            "cheap tv television telly"
        )

    def test_one_way_rules_replace(self):
        assert expand(Match("i-pod"), self.rules) == Match("ipod")
        assert expand(Match("ipod"), self.rules) == Match("ipod")

    def test_synonyms_can_have_several_words(self):
        assert expand(Match("hotels nyc"), self.rules) == Match("hotels new york nyc")
        assert expand(Match("new york"), self.rules) == Match("new york nyc")

    def test_and_queries_keep_every_term_required(self):
        node = expand(Match("cheap tv", operator=Operator.AND), self.rules)
        assert node == And(
            (
                Match("cheap", operator=Operator.AND),
                Or(
                    tuple(
                        Match(term, operator=Operator.AND)
                        for term in ("tv", "television", "telly")
                    )
                ),
            )
        )

    def test_a_last_word_typed_as_a_prefix_stays_last_and_a_prefix(self):
        typed = expand(Match("telly", prefix_last=True), self.rules)
        assert typed == Match("tv television telly", prefix_last=True)
        replaced = expand(Match("i-pod", prefix_last=True), self.rules)
        assert replaced == Match("ipod"), "a one-way rule replaced the typed word"
        node = expand(
            Match("tv cheap", operator=Operator.AND, prefix_last=True), self.rules
        )
        assert isinstance(node, And)
        assert node.children[-1] == Match(
            "cheap", operator=Operator.AND, prefix_last=True
        )
        assert not any(
            child.prefix_last
            for child in node.children[0].walk()
            if isinstance(child, Match)
        )

    def test_other_text_queries_are_left_alone(self):
        assert expand(sift.Phrase("tv stand"), self.rules) == sift.Phrase("tv stand")
        unchanged = Match("radio")
        assert expand(unchanged, self.rules) is unchanged

    def test_a_rule_without_words_is_refused(self):
        with pytest.raises(InvalidRule):
            parse(["=> tv"])


class TestCurations:
    def test_curations_match_exactly_or_by_containing(self):
        pin = Curation("cheap tv", pinned=("7",))
        assert pin.matches(("cheap", "tv")) and not pin.matches(
            ("cheap", "tv", "stand")
        )
        contains = Curation("tv", MatchType.CONTAINS, hidden=("9",))
        assert contains.matches(("cheap", "tv", "stand"))

    def test_apply_pins_and_hides(self):
        spec = PlaceIndex.search("sea").spec
        assert spec.query is not None
        applied = curation.apply(spec, [Curation("sea", pinned=("3",), hidden=("1",))])
        assert applied.query == Pinned(("3",), spec.query)
        assert applied.filters[-1] == Not(DocumentIds(("1",)))

    def test_apply_to_what_was_typed_when_the_profile_mixes_matching(self):
        spec = Shelf.search("desk lamp").spec
        assert isinstance(spec.query, Or)
        assert curation.typed_words(spec) == ("desk", "lamp")
        applied = curation.apply(spec, [Curation("desk lamp", pinned=("2",))])
        assert applied.query == Pinned(("2",), spec.query)

    def test_a_mixed_profile_search_pins_and_can_suggest(self):
        indexing.update(Shelf, SHELVES)
        curation.rules.use(lambda index, language: [Curation("lamp", pinned=("2",))])
        try:
            results = Shelf.search("lamp").execute()
            assert [hit.id for hit in results][0] == "2"
            assert results.query_text == "lamp"
        finally:
            curation.rules.source = None
            indexing.clear(Shelf)

    def test_text_matched_differently_in_each_part_is_not_typed_text(self):
        spec = replace(
            Shelf.search("lamp").spec, query=Match("lamp") | sift.Phrase("desk")
        )
        assert curation.typed_words(spec) is None


class TestPipeline:
    @pytest.fixture(autouse=True)
    def rules(self):
        synonyms = parse(["cabin, hut"])
        curations = [Curation("seaside", pinned=("3",), hidden=("2",))]

        def apply(index, spec, backend):
            spec = curation.apply(spec, curations)
            from dataclasses import replace

            return replace(spec, query=expand(spec.query, synonyms))

        sift.register_rewriter(apply)
        indexing.update(PlaceIndex, PLACES)
        yield
        rewrite.rewriters.remove(apply)

    def test_rewriters_apply_on_every_search(self):
        assert [hit.id for hit in PlaceIndex.search("hut").execute()] == ["3"]
        results = PlaceIndex.search("seaside").execute()
        assert [hit.id for hit in results][:2] == ["3", "1"]
        assert "2" not in [hit.id for hit in results]

    def test_without_rewrites_skips_the_rules(self):
        assert PlaceIndex.search("hut").without_rewrites().execute().total == 0


class TestStopwords:
    words = frozenset({"the", "a", "of"})

    def test_left_out_of_matches(self):
        from python_sift.query.stopwords import remove

        assert remove(Match("the house of a cat"), self.words) == Match("house cat")

    def test_phrases_and_stopword_only_queries_are_kept(self):
        from python_sift.query.stopwords import remove

        assert remove(sift.Phrase("the house"), self.words) == sift.Phrase("the house")
        only = Match("the a")
        assert remove(only, self.words) is only

    def test_a_last_word_that_is_a_stopword_is_no_prefix(self):
        from python_sift.query.stopwords import remove, rules

        typed = remove(Match("house of", prefix_last=True), self.words)
        assert typed == Match("house"), "the word before it was finished"
        kept = remove(Match("the cat", prefix_last=True), self.words)
        assert kept == Match("cat", prefix_last=True)
        # Engines with stopwords of their own only learn it's a whole word.
        assert rules.apply_native is not None
        spec = sift.SearchSpec(query=Match("house of", prefix_last=True))
        native = rules.apply_native(PlaceIndex, spec, self.words)
        assert native.query == Match("house of")

    def test_stopword_lists_split_on_commas_and_whitespace(self):
        from python_sift.query.stopwords import parse

        assert parse("The, a\nof  and") == frozenset({"the", "a", "of", "and"})


def test_use_rules_without_django():
    from python_sift.query import curation as curations
    from python_sift.query import stopwords, synonyms

    indexing.update(PlaceIndex, PLACES)
    rules = synonyms.parse(["hut, cabin"])
    synonyms.rules.use(lambda index, language: rules)
    stopwords.rules.use(lambda index, language: frozenset({"the"}))
    curations.rules.use(lambda index, language: [Curation("forest", pinned=("1",))])
    try:
        assert [hit.id for hit in PlaceIndex.search("hut").execute()] == ["3"]
        assert PlaceIndex.search("the hut").rewritten().query == Match("hut cabin")
        assert [hit.id for hit in PlaceIndex.search("forest").execute()][0] == "1"
    finally:
        synonyms.rules.source = None
        stopwords.rules.source = None
        curations.rules.source = None


def test_rules_apply_in_their_own_order_whichever_is_used_first():
    from python_sift.query import curation as curations
    from python_sift.query import stopwords, synonyms

    def custom(index, spec, backend):
        return spec

    sift.register_rewriter(custom)
    synonyms.rules.use(lambda index, language: parse(["forest, woods"]))
    stopwords.rules.use(lambda index, language: frozenset({"the"}))
    curations.rules.use(lambda index, language: [Curation("the forest", pinned=("1",))])
    try:
        # The curation sees the words as typed, before stopwords and synonyms.
        query = PlaceIndex.search("the forest").rewritten().query
        assert isinstance(query, Pinned) and query.ids == ("1",)
        assert query.query == Match("forest woods")
        assert rewrite.rewriters[-3:] == [
            curations.rules,
            stopwords.rules,
            synonyms.rules,
        ]
        assert rewrite.rewriters.index(custom) < rewrite.rewriters.index(
            curations.rules
        )
    finally:
        synonyms.rules.source = None
        stopwords.rules.source = None
        curations.rules.source = None


class Shop(sift.Index):
    title = sift.TextField(searchable=True, source="title_{partition}")

    class Meta:
        name = "rewrites_language_shop"
        partitions = sift.Partitions(("en", "nl"), language=True)


class Catalogue(sift.Index):
    title = sift.TextField(searchable=True, translate=sift.Translate(("en", "nl")))

    class Meta:
        name = "rewrites_translated_catalogue"


def test_rules_are_asked_for_the_language_a_search_reads():
    from python_sift.query import synonyms

    by_language = {
        "nl": synonyms.parse(["fiets, rijwiel"]),
        "en": synonyms.parse(["bike, bicycle"]),
    }
    asked = []

    def source(index, language):
        asked.append((index._meta.name, language))
        return by_language.get(language or "", synonyms.Synonyms())

    synonyms.rules.use(source)
    try:
        dutch = Shop.search("fiets").language("nl").rewritten().query
        assert dutch == Match("fiets rijwiel"), "a language partition's own"
        assert Shop.search("bike").language("en").rewritten().query == Match(
            "bike bicycle"
        )
        translated = Catalogue.search("fiets").language("nl-BE").rewritten().query
        assert isinstance(translated, Match)
        assert translated.text == "fiets rijwiel", "translated: the search's language"
        assert PlaceIndex.search("hut").rewritten().query == Match("hut")
        assert asked[-1] == (PlaceIndex._meta.name, None), "no languages: None"
        # Engines holding the rules get a partition's language, else None.
        synonyms.rules.for_index(Shop.in_partition("nl"))
        assert asked[-1] == ("rewrites_language_shop__nl", "nl")
        synonyms.rules.for_index(Catalogue)
        assert asked[-1] == ("rewrites_translated_catalogue", None)
    finally:
        synonyms.rules.source = None


def test_using_rules_again_replaces_them_instead_of_applying_both():
    from python_sift.query import synonyms

    first = synonyms.parse(["hut, cabin"])
    second = synonyms.parse(["hut, shack"])
    synonyms.rules.use(lambda index, language: first)
    synonyms.rules.use(lambda index, language: second)
    try:
        assert PlaceIndex.search("hut").rewritten().query == Match("hut shack")
        assert asyncio.run(PlaceIndex.search("hut").arewritten()).query == Match(
            "hut shack"
        )
        assert rewrite.rewriters.count(synonyms.rules) == 1
    finally:
        synonyms.rules.source = None


def test_picked_facets_count_from_one_rewrite_however_many_facets():
    from python_sift.testing import PRODUCTS, ConformanceProductIndex

    indexing.update(ConformanceProductIndex, PRODUCTS)
    variants = ConformanceProductIndex.variants
    seen = []

    def counting(index, spec, backend):
        seen.append(spec)
        return spec

    sift.register_rewriter(counting)
    results = (
        ConformanceProductIndex.search()
        .pick_within(variants)
        .facet(
            variants.color.terms(multi=True).select("red"),
            variants.size.terms(multi=True).select("M"),
        )
        .execute()
    )
    assert [hit.id for hit in results] == ["1"]
    assert len(seen) == 2, "the main search and the count searches"


class TestCurationsWhere:
    """Curations for pages nobody typed into, and for one value's pages."""

    def test_an_empty_query_pins_on_pages_without_text(self):
        browse = PlaceIndex.search().spec
        applied = curation.apply(browse, [Curation("", pinned=("3",))])
        assert applied.query == Pinned(("3",), Everything())
        typed = PlaceIndex.search("sea").spec
        assert curation.apply(typed, [Curation("", pinned=("3",))]) is typed

    def test_when_applies_where_the_search_is_narrowed_to_the_value(self):
        pin = Curation("", pinned=("2",), when=("kind", "apartment"))
        apartments = PlaceIndex.search().filter(PlaceIndex.kind == "apartment").spec
        assert curation.apply(apartments, [pin], PlaceIndex).query == Pinned(
            ("2",), Everything()
        )
        ticked = (
            PlaceIndex.search()
            .facet(
                replace(
                    PlaceIndex.kind.terms(multi=True), selected=("cabin", "apartment")
                )
            )
            .spec
        )
        assert curation.apply(ticked, [pin], PlaceIndex).query is not None
        cabins = PlaceIndex.search().filter(PlaceIndex.kind.any_of(["cabin"])).spec
        assert curation.apply(cabins, [pin], PlaceIndex) is cabins
        excluded = PlaceIndex.search().exclude(PlaceIndex.kind == "apartment").spec
        assert curation.apply(excluded, [pin], PlaceIndex) is excluded

    def test_pins_lead_a_page_without_text(self):
        indexing.update(PlaceIndex, PLACES)
        spec = curation.apply(PlaceIndex.search().spec, [Curation("", pinned=("4",))])
        found = PlaceIndex.search().query(spec.query).execute()
        assert [hit.id for hit in found][0] == "4" and found.total == 4


class TestUserSyntax:
    @pytest.fixture(autouse=True)
    def places(self):
        indexing.update(PlaceIndex, PLACES)

    def found(self, node):
        return sorted(hit.id for hit in PlaceIndex.search().query(node).execute())

    def test_user_queries_inside_and_or_and_hybrid_are_parsed(self):
        sea = self.found(UserQuery("sea"))
        cabin = self.found(UserQuery("cabin"))
        assert self.found(Or((UserQuery("sea"), UserQuery("cabin")))) == sorted(
            set(sea) | set(cabin)
        )
        assert self.found(And((UserQuery("sea"), UserQuery("-apartment")))) == sorted(
            set(sea) - set(self.found(Match("apartment")))
        )
        hybrid = PlaceIndex.search().hybrid(
            UserQuery("sea"), PlaceIndex.embedding.nearest([1.0, 0.0, 0.0], k=4)
        )
        assert hybrid.execute().total >= len(sea)

    def test_a_plain_last_word_is_read_as_a_prefix_when_asked(self):
        from python_sift.query import syntax

        assert syntax.parse("sea gard").ends_in_word
        assert not syntax.parse('sea "gard"').ends_in_word
        assert not syntax.parse("sea -gard").ends_in_word
        assert not syntax.parse("sea or").ends_in_word
        assert syntax.to_string(syntax.parse("-loft sea gard")) == "-loft sea gard"
        assert syntax.to_string(syntax.parse("sea gard -loft")) == "-loft sea gard"
        assert self.found(UserQuery("sea gard", prefix_last=True)) == ["1"]
        assert self.found(UserQuery("sea gard")) == []

    def test_an_empty_user_query_under_pins_finds_everything_after_the_pins(self):
        results = PlaceIndex.search().query(Pinned(("3",), UserQuery("!!!"))).execute()
        assert results.hits[0].id == "3"
        assert results.total == len(PLACES)


def test_resolvers_run_off_the_event_loop():
    indexing.update(PlaceIndex, PLACES)
    threads = []

    def resolver(index, spec, backend):
        threads.append(threading.get_ident())
        return spec

    registered = list(rewrite.rewriters)
    rewrite.rewriters.clear()
    rewrite.register_resolver(resolver)
    try:
        asyncio.run(PlaceIndex.search().aexecute())
        asyncio.run(PlaceIndex.search().afacet_values(PlaceIndex.kind, "a"))
    finally:
        rewrite.resolvers.remove(resolver)
        rewrite.rewriters[:] = registered
    assert len(threads) == 2
    assert threading.get_ident() not in threads
