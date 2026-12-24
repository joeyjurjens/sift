"""Text search: matching, phrases, autocomplete, suggestions, analysis and highlights."""

from collections.abc import Iterator

import pytest

from python_sift import configuration
from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Support
from python_sift.configuration import IndexSettings
from python_sift.display.highlight import Snippets
from python_sift.exceptions import UnsupportedFeature
from python_sift.query import rewrite, stopwords, synonyms, typos
from python_sift.query.nodes import (
    Autocomplete,
    Fuzzy,
    Match,
    Node,
    Operator,
    Phrase,
    Pinned,
    UserQuery,
)
from python_sift.query.search import Search
from python_sift.query.typos import Typos
from python_sift.schema.fields import KeywordField, TextField
from python_sift.schema.index import Index
from python_sift.testing.base import (
    ConformanceBase,
    Loaded,
    aids,
    ids,
    requires,
    run_async,
)
from python_sift.testing.configured import configured
from python_sift.testing.documents import (
    DUTCH,
    PLACES,
    ROUTES,
    TYPED,
    ConformanceDutchIndex,
    ConformancePlaceIndex,
    ConformanceRouteIndex,
    ConformanceTitledIndex,
    ConformanceTypingIndex,
)
from python_sift.text.analysis import PRESETS, Analyzer, Step


class TextConformance(ConformanceBase):
    def test_words_past_the_tenth_still_affect_matches(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        if backend.family != "meilisearch":
            return

        class LongTitles(Index):
            title = TextField(autocomplete=True)

            class Meta:
                name = "sift_long_titles"

        first = "amber blue crimson denim ebony forest gold hazel indigo jade"
        full = f"{first} magenta"
        search = loaded.ensure(
            backend,
            LongTitles,
            [
                {"id": 1, "title": first},
                {"id": 2, "title": full},
                {"id": 3, "title": "magenta"},
            ],
        )
        assert ids(search.query(Phrase(full))) == ["2"]
        assert ids(search.query(Match(full, operator=Operator.AND))) == ["2"]
        assert ids(search.query(Autocomplete(f"{first} magen"))) == ["2"]
        assert sorted(ids(search.query(full))) == ["1", "2", "3"]
        assert ids(search.query(UserQuery(full))) == ["2"]
        assert sorted(ids(search.similar_to("2"))) == ["1", "3"]
        assert ids(search.similar_to("2", terms=10)) == ["1"]

    def test_infixes_find_compound_parts_and_keep_whole_words(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.TEXT_ANALYZERS)

        class Compounds(Index):
            name = TextField(
                analyzer=Analyzer(
                    "inside", filters=(Step("lowercase"), Step("infixes"))
                )
            )

            class Meta:
                name = "sift_conformance_compounds"

        search = loaded.ensure(
            backend,
            Compounds,
            [
                {"id": "1", "name": "Boekenkast"},
                {"id": "2", "name": "Fietsenrek"},
            ],
        )
        assert ids(search.query("kast")) == ["1"]
        assert ids(search.query("ietse")) == ["2"]
        assert ids(search.query("boekenkast")) == ["1"]
        assert not ids(search.query("as"))

    @pytest.fixture
    def synonym_rules(self, backend: BaseBackend) -> Iterator[None]:
        """ "flat" a synonym of "apartment", "quiet" a stopword; then the
        rules as they were, set up again."""
        previous = synonyms.rules.source, stopwords.rules.source
        registered = list(rewrite.rewriters)
        parsed = synonyms.parse(["flat, apartment"])
        synonyms.rules.use(lambda index, language: parsed)
        stopwords.rules.use(lambda index, language: frozenset({"quiet"}))
        try:
            yield
        finally:
            synonyms.rules.source, stopwords.rules.source = previous
            rewrite.rewriters[:] = registered
            backend.setup(ConformancePlaceIndex)

    def test_split_join_finds_a_missing_or_extra_space(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.TEXT_SPLIT_JOIN)

        class Dessert(Index):
            name = TextField()

            class Meta:
                name = "sift_conformance_dessert"

        search = loaded.ensure(
            backend,
            Dessert,
            [
                {"id": "1", "name": "ice cream"},
                {"id": "2", "name": "milkshake"},
                {"id": "3", "name": "cream"},
            ],
        )
        assert ids(search.query(Match("icecream", split_join=True))) == ["1"]
        spaced = Match("milk shake", operator=Operator.AND, split_join=True)
        assert ids(search.query(spaced)) == ["2"]
        assert ids(search.query(Match("milk shake", at_least=2, split_join=True))) == [
            "2"
        ]
        if backend.features.support(Feature.TEXT_SPLIT_JOIN) is Support.EMULATED:
            relaxed = Match(
                "icecream vanilla", operator=Operator.AND, split_join=True, relax=True
            )
            assert ids(search.query(relaxed)) == ["1"]
            assert not ids(search.query("icecream"))
            assert not ids(
                search.query(
                    Match("icecream vanilla", operator=Operator.AND, split_join=True)
                )
            )

    def test_text_match_uses_field_boosts(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        found = ids(search.query("sea"))
        assert set(found) == {"1", "2", "4"}
        assert found[0] == "4", "a title match (boost 3) must outrank body matches"

    def test_text_match_limited_to_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        assert ids(search.query("sea", fields=[index.title])) == ["4"]

    def test_user_syntax_reads_words_phrases_and_exclusions(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)

        def found(text: str) -> list[str]:
            return sorted(ids(search.query(UserQuery(text))))

        assert found("sea garden") == ["1"], "all words"
        assert found("sea -apartment") == ["1", "2"], "-word excludes"
        assert found('"sea view"') == ["4"], "quotes make a phrase"
        assert found("cabin or loft") == ["2", "3"], "or joins neighbours"
        assert found("sea cabin or loft") == ["2"], "sea is still required"
        assert found('sea "sea view" or cottage -garden') == ["4"]

    def test_a_phrase_matches_its_words_in_order(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_PHRASE)
        assert ids(search.query(Phrase("sea view"))) == ["4"]

    def test_phrases_stay_within_one_field(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_PHRASE)
        index = ConformancePlaceIndex
        # "City loft" then "Modern loft in the city": "loft modern" spans both.
        assert ids(search.query(Phrase("loft modern"))) == []
        fields = (index.title.boosted(1), index.body.boosted(1))
        assert ids(search.query(Phrase("loft modern", fields=fields))) == []

    def test_all_words_may_be_in_different_fields(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        # "seaside" is only in a title, "garden" only in bodies.
        both = Match("seaside garden", operator=Operator.AND)
        assert ids(search.query(both)) == ["1"]
        fields = (index.title.boosted(1), index.body.boosted(1))
        explicit = Match("seaside garden", operator=Operator.AND, fields=fields)
        assert ids(search.query(explicit)) == ["1"]
        if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
            typed = Autocomplete("seaside gard", fields=fields)
            assert ids(search.query(typed)) == ["1"]

    def test_a_number_or_share_of_words_must_match(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        two = search.query(Match("sea garden cabin", at_least=2))
        if not backend.features.has(Feature.TEXT_MINIMUM_MATCH):
            with pytest.raises(UnsupportedFeature):
                ids(two)
            return
        # Only the cottage has two of the three: "sea" and "garden".
        assert ids(two) == ["1"]
        assert run_async(backend, aids(two)) == ["1"]
        # Two of "sea forest cabin" only in the cabin, as a share or all but one.
        assert ids(search.query(Match("sea forest cabin", at_least=0.67))) == ["3"]
        assert ids(search.query(Match("sea forest cabin", at_least=-1))) == ["3"]
        # More than there are words asks for all of them; one is any of them.
        assert ids(search.query(Match("forest cabin", at_least=5))) == ["3"]
        one = Match("forest cabin seaside", at_least=1)
        assert set(ids(search.query(one))) == {"1", "3"}

    def test_minimum_match_pages_only_places_with_enough_words(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.TEXT_MINIMUM_MATCH)
        # The cottage has "garden" and "sea", the apartment "sea" and "view";
        # the loft and cabin each have just one word.
        query = Match("garden forest sea view", at_least=2)
        ordered = search.query(query).order_by(ConformancePlaceIndex.price.asc())
        first = ordered.page(1, size=1).execute()
        second = ordered.page(2, size=1).execute()
        assert [hit.id for hit in first] == ["1"]
        assert [hit.id for hit in second] == ["4"]
        assert first.total == second.total == 2
        if backend.features.has(Feature.PAGINATION_CURSOR):
            assert first.next_cursor
            assert ids(ordered.page(1, size=1).after(first.next_cursor)) == ["4"]

    def test_minimum_match_counts_only_qualifying_hits_in_facets(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MINIMUM_MATCH, Feature.FACET_DISJUNCTIVE)
        kind = ConformancePlaceIndex.kind
        selected = kind.terms(multi=True).select("apartment")
        query = Match("garden forest sea view", at_least=2)
        result = search.query(query).facet(selected).execute()
        assert [hit.id for hit in result] == ["4"]
        assert {b.value: b.count for b in result.facets[kind].buckets} == {
            "apartment": 1,
            "cottage": 1,
        }
        if backend.features.has(Feature.FACET_SEARCH):
            values = search.query(query).facet_values(kind, "ap")
            assert [(b.value, b.count) for b in values] == [("apartment", 1)]

    def test_minimum_match_recounts_capped_facets_across_batches(
        self,
        backend: BaseBackend,
        search: Search[ConformancePlaceIndex],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from python_sift.query import minimum

        requires(backend, Feature.TEXT_MINIMUM_MATCH, Feature.FACET_DISJUNCTIVE)
        if backend.features.support(Feature.TEXT_MINIMUM_MATCH) is not Support.EMULATED:
            return
        monkeypatch.setattr(minimum, "MAX_IDS", 2)
        monkeypatch.setattr(minimum, "FACET_SCAN", 1)
        index = ConformancePlaceIndex
        chosen = index.kind.terms(multi=True).select("apartment")
        query = Match("garden forest sea view", at_least=1)
        result = search.query(query).only(index.title).facet(chosen).execute()
        assert result.total == 2
        assert {b.value: b.count for b in result.facets[index.kind].buckets} == {
            "apartment": 2,
            "cottage": 1,
            "cabin": 1,
        }

    def test_relaxing_recalculates_how_many_words_must_match(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.TEXT_MINIMUM_MATCH)
        text = "sea garden castle moat"
        assert ids(search.query(Match(text, at_least=-1))) == []
        # Dropping "moat" lowers the threshold from three words to two.
        relaxed = search.query(Match(text, at_least=-1, relax=True))
        assert ids(relaxed) == ["1"]
        assert run_async(backend, aids(relaxed)) == ["1"]

    def test_counting_words_before_choosing_the_best_in_a_group(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MINIMUM_MATCH, Feature.RESULTS_COLLAPSE)
        index = ConformancePlaceIndex
        query = search.query(Match("sea city loft view", at_least=2))
        ranked = ids(query)
        assert sorted(ranked) == ["2", "4"]
        # Native scores can give a rarer word more weight than two others.
        if backend.features.support(Feature.TEXT_MINIMUM_MATCH) is Support.EMULATED:
            assert ranked[0] == "2"
        best = query.only(index.title).collapse(index.kind).execute()
        assert [hit.id for hit in best] == ranked[:1]
        assert best.total == 1

    def test_a_typed_last_word_still_counts_towards_the_words_needed(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.TEXT_MINIMUM_MATCH)
        typed = Match("sea forest cab", at_least=2, prefix_last=True)
        assert ids(search.query(typed)) == ["3"]

    def test_words_are_dropped_from_the_end_until_something_is_found(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        strict = Match("seaside cottage castle", operator=Operator.AND)
        assert ids(search.query(strict)) == [], "no place has a castle"
        relaxed = Match("seaside cottage castle", operator=Operator.AND, relax=True)
        assert ids(search.query(relaxed)) == ["1"]
        assert run_async(backend, aids(search.query(relaxed))) == ["1"]
        nothing = Match("castle moat", operator=Operator.AND, relax=True)
        assert ids(search.query(nothing)) == []

    def test_autocomplete_matches_prefixes_of_the_last_word(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_AUTOCOMPLETE)
        assert ids(search.query(Autocomplete("cott"))) == ["1"]
        assert ids(search.query(Autocomplete("fo"))) == ["3"]
        assert ids(search.query(Autocomplete("sea vi"))) == ["4"]
        assert ids(search.query(Autocomplete("cabin sea"))) == []

    def test_autocomplete_highlights_the_completed_word(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_AUTOCOMPLETE, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        hit = (
            search.query(Autocomplete("cott")).highlight(index.title).execute().hits[0]
        )
        (fragment,) = hit.highlights["title"]
        assert "<mark>cott" in fragment.lower()

    def test_the_last_word_matches_as_a_prefix_when_asked(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        assert ids(search.query("cott")) == [], "whole words by default"
        assert ids(search.query("cott", prefix_last=True)) == ["1"]
        assert run_async(backend, aids(search.query("cott", prefix_last=True))) == ["1"]
        assert ids(search.query(Match("fore", prefix_last=True))) == ["3"]
        assert ids(search.query("seasi", prefix_last=True)) == ["1"]

    def test_minimum_prefix_length_keeps_short_whole_words(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.TEXT_AUTOCOMPLETE)
        assert ids(search.query("co", prefix_last=True, min_prefix_length=3)) == []
        assert ids(search.query("cot", prefix_last=True, min_prefix_length=3)) == ["1"]
        assert ids(search.query(Autocomplete("forest ca"), min_prefix_length=3)) == []
        whole = search.query(Autocomplete("city loft"), min_prefix_length=5)
        assert run_async(backend, aids(whole)) == ["2"]

    def test_only_the_last_word_matches_as_a_prefix(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        every = Match("forest cab", operator=Operator.AND, prefix_last=True)
        assert ids(search.query(every)) == ["3"]
        early = Match("fore cabin", operator=Operator.AND, prefix_last=True)
        assert ids(search.query(early)) == [], "earlier words match whole"

    def test_a_whole_word_ranks_above_the_words_it_starts(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        routes = loaded.ensure(backend, ConformanceRouteIndex, ROUTES)
        started = ids(routes.query("trai", prefix_last=True))
        assert sorted(started) == ["trail", "train", "training"]
        # Engines that forgive typos also find "trail".
        found = ids(routes.query("train", prefix_last=True))
        assert found[0] == "train", "the whole word, in a longer title, first"
        assert "training" in found

    def test_highlights_mark_only_the_typed_start_of_a_word_matched_as_a_prefix(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        routes = loaded.ensure(backend, ConformanceRouteIndex, ROUTES)
        title = ConformanceRouteIndex.title

        def marked(query: str | UserQuery, found: str) -> str:
            typed = routes.query(query, prefix_last=not isinstance(query, UserQuery))
            hit = next(h for h in typed.highlight(title).execute() if h.id == found)
            (fragment,) = hit.highlights["title"]
            return fragment

        assert "Lars <mark>Hen</mark>riksen" in marked("hen", "walks")
        assert "<mark>Zo</mark>ë" in marked("zo", "walks"), "accents kept"
        typing = marked("night trai", "train")
        assert "<mark>night</mark> <mark>trai</mark>n" in typing, "mixed"
        assert "<mark>night</mark> <mark>train</mark>" in marked("night train", "train")
        assert "<mark>runs</mark>" in marked("run", "training"), "an ending is whole"
        syntax = UserQuery("lars hen", prefix_last=True)
        assert "<mark>Lars</mark> <mark>Hen</mark>riksen" in marked(syntax, "walks")

        async def amarked() -> str:
            typed = routes.query("hen", prefix_last=True).highlight(title)
            (fragment,) = (await typed.aexecute()).hits[0].highlights["title"]
            return fragment

        assert "Lars <mark>Hen</mark>riksen" in run_async(backend, amarked())

    def test_a_last_word_prefix_works_with_filters_facets_and_highlights(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        typed = search.query("sea", prefix_last=True)
        assert sorted(ids(typed)) == ["1", "2", "4"]
        assert ids(typed.filter(index.price <= 120)) == ["1"]
        if backend.features.has(Feature.FACET_TERMS):
            results = typed.facet(index.kind.terms()).execute()
            counts = {b.value: b.count for b in results.facets[index.kind].buckets}
            assert counts == {"cottage": 1, "apartment": 2}
        if backend.features.has(Feature.RESULTS_HIGHLIGHT):
            marked = search.query("cott", prefix_last=True).highlight(index.title)
            (fragment,) = marked.execute().hits[0].highlights["title"]
            assert "<mark>cott" in fragment.lower()

    def test_a_last_word_prefix_reaches_profiles_and_typed_syntax(
        self,
        backend: BaseBackend,
        search: Search[ConformancePlaceIndex],
        titled: Search[ConformanceTitledIndex],
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        typed = titled.query("cop", prefix_last=True)
        assert sorted(ids(typed)) == ["kettle", "pan"], "the main profile's words"

        def found(text: str) -> list[str]:
            return sorted(ids(search.query(UserQuery(text, prefix_last=True))))

        assert found("sea gard") == ["1"]
        assert found("sea -vie") == ["1", "2", "4"], "an exclusion stays whole"
        assert found('sea "gard"') == [], "a quoted word stays whole"

    def test_fuzzy_matches_misspellings(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_FUZZY)
        assert ids(search.query(Fuzzy("cotage")))[0] == "1"

    def test_an_index_says_how_long_a_word_is_before_a_typo_is_forgiven(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_FUZZY, Feature.TEXT_TYPO_RULES)
        # "cotage" has six letters and one typo of "cottage".
        strict = IndexSettings(typos=Typos(one_from=7))
        with configured(backend, ConformancePlaceIndex, strict):
            assert ids(search.query(Fuzzy("cotage"))) == []
        lenient = IndexSettings(typos=Typos(one_from=4))
        with configured(backend, ConformancePlaceIndex, lenient):
            assert ids(search.query(Fuzzy("cotage")))[0] == "1"

    def test_typo_rules_reach_the_engine_without_a_rebuild(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Rules changed in the admin are given to the engine as they are
        (``set_typos``), where it keeps them per index."""
        requires(backend, Feature.TEXT_FUZZY, Feature.TEXT_TYPO_RULES)
        index = ConformancePlaceIndex
        strict = IndexSettings(typos=Typos(one_from=7))
        previous = configuration.provider
        configuration.use(lambda configured: strict if configured is index else None)
        try:
            backend.set_typos(index, strict.typos)
            assert ids(search.query(Fuzzy("cotage"))) == []
        finally:
            configuration.use(previous)
            backend.set_typos(index, typos.for_index(index))
        assert ids(search.query(Fuzzy("cotage")))[0] == "1"

    def test_an_index_keeps_chosen_words_exact(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_FUZZY, Feature.TEXT_TYPO_EXACT_WORDS)
        kept = IndexSettings(typos=Typos(one_from=3, exact={"Cotage"}))
        with configured(backend, ConformancePlaceIndex, kept):
            assert ids(search.query(Fuzzy("cotage"))) == []
            assert ids(search.query(Fuzzy("cabn")))[0] == "3"

    def test_a_search_brings_its_own_typo_rules(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_FUZZY)
        strict = Fuzzy("cotage", typos=Typos(one_from=7))
        if not backend.features.has(Feature.TEXT_TYPO_PER_SEARCH):
            with pytest.raises(UnsupportedFeature):
                ids(search.query(strict))
            return
        assert ids(search.query(strict)) == []
        lenient = Fuzzy("cotage", typos=Typos(one_from=4))
        assert ids(search.query(lenient))[0] == "1"
        assert run_async(backend, aids(search.query(lenient)))[0] == "1"
        if not backend.approximate_typos:
            # "kottaje" is two typos from "cottage": one isn't enough.
            once = Fuzzy("kottaje", typos=Typos(one_from=3, two_from=None))
            assert ids(search.query(once)) == []
            twice = Fuzzy("kottaje", typos=Typos(one_from=3, two_from=7))
            assert ids(search.query(twice))[0] == "1"

    def test_spelling_suggestions_correct_unknown_words(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_SUGGEST)
        suggestion = search.suggest("cotage by the sea")
        assert suggestion is not None
        assert suggestion.text == "cottage by the sea"
        assert suggestion.corrections == {"cotage": "cottage"}
        assert str(search.suggest("Forrest cabin")) == "forest cabin"
        assert search.suggest("forest cabin") is None
        assert search.suggest("xyzzy") is None, "nothing close: no suggestion"

    def test_spelling_suggestions_run_async_too(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_SUGGEST)

        async def suggest() -> list[str | None]:
            texts = ["cotage by the sea", "forest cabin"]
            found = [await search.asuggest(text) for text in texts]
            results = await search.query("cotage by the sea").aexecute()
            found.append(await results.asuggest())
            return [str(suggestion) if suggestion else None for suggestion in found]

        assert run_async(backend, suggest()) == [
            "cottage by the sea",
            None,
            "cottage by the sea",
        ]

    def test_similar_documents_share_words_and_follow_filters(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH)
        index = ConformancePlaceIndex
        similar = ids(search.similar_to("4"))  # "Sea view apartment"
        assert similar and "4" not in similar
        assert set(similar) <= {"1", "2", "3"}
        assert "1" in similar or "2" in similar, "the other sea places"
        narrowed = ids(search.similar_to("4").filter(index.kind == "apartment"))
        assert narrowed == ["2"]

    def test_text_combinations_are_searched_or_refused(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """A backend that can't combine text queries refuses them rather
        than searching something else."""
        requires(backend, Feature.TEXT_MATCH, Feature.TEXT_PHRASE)
        sea, cabin, garden = Match("sea"), Match("cabin"), Match("garden")
        view = Phrase("sea view")
        cases: list[tuple[Node, list[str]]] = [
            (sea | cabin, ["1", "2", "3", "4"]),
            (cabin | view, ["3", "4"]),
            (sea & ~view, ["1", "2"]),
            (sea & Match("garden loft"), ["1", "2"]),
            (sea & ~Match("garden loft"), ["4"]),
            (~sea, ["3"]),
            (~(sea | cabin), []),
            (~(sea & garden), ["2", "3", "4"]),
            ((cabin | sea) & ~Match("garden loft"), ["3", "4"]),
            (sea & (~garden | Phrase("by the sea")), ["1", "2", "4"]),
            (Match("forest cabin", operator=Operator.AND) | garden, ["1", "3"]),
        ]
        if backend.features.has(Feature.TEXT_AUTOCOMPLETE):
            cases.append((Autocomplete("cott") | cabin, ["1", "3"]))
        if backend.features.has(Feature.TEXT_MINIMUM_MATCH):
            two = Match("sea garden cabin", at_least=2)
            cases.append((two & ~Match("forest"), ["1"]))
            cases.append((two | view, ["1", "4"]))
        try:
            ids(search.query(sea | cabin))
        except UnsupportedFeature:
            assert backend.family not in {"meilisearch", "typesense"}
            return
        for query, expected in cases:
            assert sorted(ids(search.query(query))) == expected, query
            assert search.query(query).execute().total == len(expected), query
        assert run_async(backend, aids(search.query(sea & ~view & ~garden))) == ["2"]

    def test_hosted_combinations_are_searched_as_a_whole(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        if backend.family not in {"meilisearch", "typesense"}:
            pytest.skip("Engines that take one query string only")
        index = ConformancePlaceIndex
        inland = Match("sea cabin") & ~Phrase("sea view")
        combined = search.query(inland)
        ordered = combined.order_by(index.price.asc())
        assert ids(ordered) == ["3", "1", "2"]
        second = ordered.page(2, size=2).execute()
        assert [hit.id for hit in second] == ["2"]
        assert second.total == 3 and second.total_is_exact
        first = ordered.page(1, size=2).execute()
        assert first.next_cursor
        assert ids(ordered.page(1, size=2).after(first.next_cursor)) == ["2"]
        assert ids(combined.filter(index.price > 150)) == ["2"]
        chosen = index.kind.terms(multi=True).select("cottage")
        faceted = combined.only(index.price).facet(chosen).execute()
        assert [hit.id for hit in faceted] == ["1"]
        assert {b.value: b.count for b in faceted.facets[index.kind].buckets} == {
            "apartment": 1,
            "cabin": 1,
            "cottage": 1,
        }
        values = combined.facet_values(index.kind, "ap")
        assert [(b.value, b.count) for b in values] == [("apartment", 1)]
        pinned = search.query(Pinned(("4",), inland)).execute()
        assert pinned.hits[0].id == "4" and pinned.total == 4
        assert ids(combined.boost_if(index.kind == "cabin", factor=100))[0] == "3"
        marked = search.query(Match("cabin") & ~Match("sea")).highlight(index.title)
        (hit,) = marked.execute().hits
        assert "<mark>cabin</mark>" in hit.highlights["title"][0].lower()
        typed = UserQuery('cabin or loft -"in the forest"')
        assert ids(search.query(typed & ~Match("garden"))) == ["2"]
        with pytest.raises(UnsupportedFeature, match="combined with other queries"):
            ids(search.query(Match("sea") | index.embedding.nearest((1, 0, 0))))

    def test_hosted_combinations_look_up_common_words_among_the_others(
        self,
        backend: BaseBackend,
        loaded: Loaded,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from python_sift.query import minimum

        if backend.family not in {"meilisearch", "typesense"}:
            pytest.skip("Engines that take one query string only")

        class Lamps(Index):
            name = TextField()
            code = KeywordField(searchable=True, filterable=True)
            style = TextField(analyzer=PRESETS["names"])

            class Meta:
                name = "sift_conformance_combined"

        search = loaded.ensure(
            backend,
            Lamps,
            [
                {"id": "1", "name": "orange lamps", "code": "A-1", "style": "Zoë"},
                {"id": "2", "name": "yellow lumps", "code": "A-2", "style": "Zoë"},
                {"id": "3", "name": "yellow lumps", "code": "B-1", "style": "Bram"},
                {"id": "4", "name": "yellow lumps", "code": "B-2", "style": "Zoë"},
                {"id": "5", "name": "purple stand", "code": "B-3", "style": "Bram"},
            ],
        )
        names = (Lamps.name.boosted(1),)
        codes = (Lamps.code.boosted(1),)
        styles = (Lamps.style.boosted(1),)

        def found(query: Node) -> list[str]:
            return sorted(ids(search.query(query)))

        yellow = Match("yellow", names)
        assert found(Match("A-1", codes) | Match("bram", styles)) == ["1", "3", "5"]
        assert found(yellow & ~Match("B-2", codes)) == ["2", "3"]
        assert found(yellow & Match("zoe", styles)) == ["2", "4"]
        assert found(~Autocomplete("B-", codes)) == ["1", "2"]

        monkeypatch.setattr(minimum, "MAX_HITS", 2)
        monkeypatch.setattr(minimum, "BATCH", 1)
        orange = Phrase("orange lamps", names)
        # Three have "yellow": more than fit, but few enough to ask about.
        assert found(orange & ~yellow) == ["1"]
        assert found(yellow & Match("A-2", codes)) == ["2"]
        assert found(Match("stand", names) & ~Match("zoe", styles)) == ["5"]
        if backend.family == "typesense":
            # "lumps" is a typo of "lamps", but not while a document has it.
            assert found(orange & ~Match("lumps", names)) == ["1"]
        for query in (yellow | orange, ~orange):
            with pytest.raises(UnsupportedFeature, match="(over|more than) 2"):
                ids(search.query(query))

    def test_synonyms_stored_in_the_engine_widen_searches(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_SYNONYMS, native=True)
        backend.set_synonyms(ConformancePlaceIndex, synonyms.parse(["hut, cabin"]))
        try:
            assert ids(search.query("hut")) == ["3"]
            strict = Match("forest hut", operator=Operator.AND)
            assert ids(search.query(strict)) == ["3"]
        finally:
            backend.set_synonyms(ConformancePlaceIndex, synonyms.parse([]))

    def test_stopwords_stored_in_the_engine_are_left_out(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_STOPWORDS, native=True)
        backend.set_stopwords(ConformancePlaceIndex, frozenset({"the", "in"}))
        try:
            assert ids(search.query("cabin in the")) == ["3"]
        finally:
            backend.set_stopwords(ConformancePlaceIndex, frozenset())

    @pytest.mark.usefixtures("synonym_rules")
    def test_synonyms_widen_and_stopwords_drop_words(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        """Native engines get the rules on setup; the others, rewritten queries."""
        backend.setup(ConformancePlaceIndex)  # pushes the rules to native engines
        assert ids(search.query("flat")) == ["4"], "flat finds apartments"
        both = Match("quiet cabin", operator=Operator.AND)
        assert ids(search.query(both)) == ["3"], "quiet is left out"
        assert ids(search.query("flat", prefix_last=True)) == ["4"]
        typing = Match("cabin quiet", operator=Operator.AND, prefix_last=True)
        assert ids(search.query(typing)) == ["3"], "a last stopword is left out"
        if backend.features.has(Feature.TEXT_MINIMUM_MATCH):
            counted = Match("quiet forest garden", at_least=-1)
            assert sorted(ids(search.query(counted))) == ["1", "3"]

    def test_profiles_choose_the_fields_a_search_reads(
        self, backend: BaseBackend, titled: Search[ConformanceTitledIndex]
    ) -> None:
        """Profiles choose what a kind of search reads: the main one the
        title and tag words, the typing one prefixes of the title."""
        requires(backend, Feature.TEXT_MATCH, Feature.TEXT_AUTOCOMPLETE)
        index = ConformanceTitledIndex
        steel = titled.query("steel").execute()
        assert [hit.id for hit in steel] == ["kettle"], "main reads tag words"
        assert not titled.query("cop").execute().total, "main: whole words"
        typed = titled.query("cop", profile=index.typing).execute()
        assert sorted(hit.id for hit in typed) == ["kettle", "pan"]
        by_name = titled.query("cop", profile="typing").execute()
        assert by_name.total == 2
        # Mixed: the title as words and its variant as you type, on every
        # engine (one query over both, where an engine takes one).
        either = titled.query("kettle", profile=index.either).execute()
        assert sorted(hit.id for hit in either) == ["kettle", "stand"]
        started = titled.query("cop", profile=index.either).execute()
        assert sorted(hit.id for hit in started) == ["kettle", "pan"]

    def test_text_is_stemmed_in_its_language(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        """Dutch stemming: "katten" (cats) finds "kat" (cat). (Stemmers
        differ per engine: PostgreSQL's keeps "fietsen" and "fiets" apart.)"""
        requires(backend, Feature.TEXT_LANGUAGE, Feature.TEXT_STEMMING)
        dutch = loaded.ensure(backend, ConformanceDutchIndex, DUTCH)
        assert [hit.id for hit in dutch.query("katten").execute()] == ["cat"]

    def test_custom_analyzers_store_prefixes_but_search_whole_words(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        """Prefixes are stored, not searched: "lam" finds lamp, not lantern."""
        requires(backend, Feature.TEXT_ANALYZERS)
        search = loaded.ensure(backend, ConformanceTypingIndex, TYPED)
        assert [hit.id for hit in search.query("lam").execute()] == ["lamp"]
        assert sorted(hit.id for hit in search.query("la").execute()) == [
            "lamp",
            "lantern",
        ]
        stages = backend.explain(PRESETS["search_as_you_type"], "Lamp")
        assert stages[-1].tokens == ("la", "lam", "lamp")
        searched = backend.explain(
            PRESETS["search_as_you_type"], "Lamp", searching=True
        )
        assert searched[-1].tokens == ("lamp",)

    def test_analyzed_values_keep_spaces_and_original_text(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        requires(backend, Feature.TEXT_ANALYZERS)

        class Paint(Index):
            shade = TextField(analyzer=PRESETS["exact_insensitive"])
            name = TextField(analyzer=PRESETS["names"])

            class Meta:
                name = "sift_conformance_paint"

        search = loaded.ensure(
            backend,
            Paint,
            [
                {"id": "1", "shade": "Dark Gréy", "name": "Zoë Smith"},
                {"id": "2", "shade": "Light grey", "name": "Smith Zoe"},
            ],
        )
        assert ids(search.query("grey", fields=[Paint.shade])) == []
        found = search.query("dark grey").only(Paint.name).execute()
        assert [hit.doc.name for hit in found] == ["Zoë Smith"]
        assert ids(search.query(Phrase("zoe smith")).only(Paint.shade)) == ["1"]
        assert sorted(run_async(backend, aids(search.query("zoe")))) == ["1", "2"]

    def test_preset_examples_hold(self, backend: BaseBackend) -> None:
        """The admin shows each preset's example; the engine must agree."""
        requires(backend, Feature.TEXT_ANALYZERS)
        for preset in PRESETS.values():
            assert preset.example is not None, f"{preset.name} has no example"
            stored, query = preset.example
            kept = set(backend.explain(preset, stored)[-1].tokens)
            searched = backend.explain(preset, query, searching=True)[-1].tokens
            assert set(searched) <= kept, (preset.name, searched, kept)

    def test_hosted_token_filters_keep_words_and_their_alternatives_together(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        if backend.family not in {"meilisearch", "typesense"}:
            pytest.skip("Hosted token filters only")

        class Bulbs(Index):
            code = TextField(
                analyzer=Analyzer(
                    "codes", Step("whitespace"), (Step("word_parts"), Step("lowercase"))
                )
            )
            name = TextField(analyzer=PRESETS["search_as_you_type"])

            class Meta:
                name = "sift_conformance_bulbs"

        search = loaded.ensure(
            backend,
            Bulbs,
            [
                {"id": "1", "code": "Bulb 40 W", "name": "Desk lamp"},
                {"id": "2", "code": "40 cm W", "name": "Lamp desk"},
            ],
        )
        codes = (Bulbs.code.boosted(1),)
        names = (Bulbs.name.boosted(1),)
        assert ids(search.query(Match("40W", codes, operator=Operator.AND))) == ["1"]
        assert ids(search.query(Phrase("desk lamp", names))) == ["1"]
        assert sorted(ids(search.query(Autocomplete("desk la", names)))) == ["1", "2"]
        relaxed = Match("desk lamp blue", names, operator=Operator.AND, relax=True)
        assert sorted(ids(search.query(relaxed))) == ["1", "2"]

    def test_hosted_search_keeps_reading_the_original_field_before_rebuild(
        self, backend: BaseBackend, loaded: Loaded
    ) -> None:
        if backend.family not in {"meilisearch", "typesense"}:
            pytest.skip("Hosted token filters only")

        class Before(Index):
            name = TextField()

            class Meta:
                name = "sift_conformance_pending_analyzer"

        class After(Index):
            name = TextField(analyzer=PRESETS["names"])

            class Meta:
                name = "sift_conformance_pending_analyzer"

        loaded.ensure(backend, Before, TYPED)
        search = After.search().using(backend.alias)
        assert ids(search.query("lamp")) == ["lamp"]

    def test_highlights_mark_the_matched_words(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        hit = search.query("cabin").highlight(index.title).execute().hits[0]
        assert any("<mark>cabin</mark>" in f.lower() for f in hit.highlights["title"])

    @pytest.mark.usefixtures("changes_places")
    def test_highlight_snippets_cut_long_text_around_the_match(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        body = "quiet words " * 40 + "a hidden lake nearby " + "more words " * 40
        backend.upsert(
            index, [index.prepare({**PLACES[2], "id": 6, "body": body})]
        ).wait()
        results = search.query("lake").highlight(
            index.body, snippets=Snippets(size=60, count=2)
        )
        hit = next(hit for hit in results.execute() if hit.id == "6")
        (fragment,) = hit.highlights["body"]
        assert "<mark>lake</mark>" in fragment.lower()
        assert fragment.startswith("…") and fragment.endswith("…")
        assert len(fragment) < 100

    @pytest.mark.usefixtures("changes_places")
    def test_highlights_escape_indexed_markup(
        self, backend: BaseBackend, search: Search[ConformancePlaceIndex]
    ) -> None:
        requires(backend, Feature.TEXT_MATCH, Feature.RESULTS_HIGHLIGHT)
        index = ConformancePlaceIndex
        hostile = {**PLACES[2], "id": 5, "title": "<img src=x onerror=alert(1)> cabin"}
        backend.upsert(index, [index.prepare(hostile)]).wait()
        results = search.query("cabin").filter(index.price == 90)
        hit = next(h for h in results.highlight(index.title).execute() if h.id == "5")
        (fragment,) = hit.highlights["title"]
        assert "<img" not in fragment
        assert "&lt;img" in fragment
        assert "<mark>cabin</mark>" in fragment.lower()
