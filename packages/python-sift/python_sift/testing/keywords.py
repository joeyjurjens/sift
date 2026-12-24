"""Keyword fields in text searches: whole values, after their normalizer."""

import pytest

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature
from python_sift.query.search import Search
from python_sift.testing.base import (
    ConformanceBase,
    Loaded,
    aids,
    ids,
    requires,
    run_async,
)
from python_sift.testing.documents import CODED, ConformanceCodedIndex


class KeywordConformance(ConformanceBase):
    @pytest.fixture
    def coded(
        self, backend: BaseBackend, loaded: Loaded
    ) -> Search[ConformanceCodedIndex]:
        requires(backend, Feature.TEXT_KEYWORD_VALUES)
        return loaded.ensure(backend, ConformanceCodedIndex, CODED)

    @pytest.mark.parametrize("typed", ["221-2411", "2212411", "221 2411", "221/2411"])
    def test_a_code_is_found_however_its_separators_are_typed(
        self, coded: Search[ConformanceCodedIndex], typed: str
    ) -> None:
        found = ids(coded.query(typed))
        assert found[0] == "clamp", "the equal value ranks above words of a title"
        assert "long" not in found, "a keyword field matches its whole value"

    def test_a_keyword_field_does_not_match_part_of_its_value(
        self, coded: Search[ConformanceCodedIndex]
    ) -> None:
        assert ids(coded.query("221")) == ["kit"], "only the title's word"
        assert ids(coded.query("AB 12/3")) == ["bell"]
        assert ids(coded.query("ab123")) == ["bell"]

    def test_prefix_matching_finds_values_that_start_with_the_text(
        self, coded: Search[ConformanceCodedIndex]
    ) -> None:
        typing = ConformanceCodedIndex.typing
        found = ids(coded.query("221-24", profile=typing))
        assert {"clamp", "long"} <= set(found)
        assert "bell" not in found
        assert "long" in ids(coded.query("221 249", profile=typing))
        assert "clamp" not in ids(coded.query("221 249", profile=typing))
        found = ids(coded.query("221-2411", profile=typing))
        assert found[0] == "clamp", "an equal value ranks first"
        assert "long" not in found

    def test_an_exact_value_stays_exact_while_the_last_word_is_typed(
        self, coded: Search[ConformanceCodedIndex]
    ) -> None:
        assert "clamp" not in ids(coded.query("221-24", prefix_last=True))
        assert ids(coded.query("221-2411", prefix_last=True))[0] == "clamp"
        typing = ConformanceCodedIndex.typing
        found = ids(coded.query("221-24", profile=typing, prefix_last=True))
        assert {"clamp", "long"} <= set(found)

    def test_text_without_characters_to_match_finds_nothing(
        self, coded: Search[ConformanceCodedIndex]
    ) -> None:
        assert ids(coded.query("--/")) == []
        assert ids(coded.query("--/", profile=ConformanceCodedIndex.typing)) == []

    def test_keyword_values_match_in_async_searches(
        self, backend: BaseBackend, coded: Search[ConformanceCodedIndex]
    ) -> None:
        assert run_async(backend, aids(coded.query("221 2411")))[0] == "clamp"

    def test_a_code_can_match_without_returning_the_matching_field(
        self, coded: Search[ConformanceCodedIndex]
    ) -> None:
        index = ConformanceCodedIndex
        by_code = coded.query("AB 12/3", fields=[index.reference_match]).only(
            index.title
        )
        (hit,) = by_code.execute().hits
        assert hit.doc.title == "Bicycle bell"
        assert hit.doc.reference_match is None
