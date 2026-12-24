import asyncio
import json
import math
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import python_sift as sift
from python_sift import indexing
from python_sift.relevance import RelevanceComparison, RelevanceReport
from python_sift.testing import (
    RelevanceCase,
    aassert_relevant,
    acompare_relevance,
    aevaluate_relevance,
    assert_relevant,
    compare_relevance,
    evaluate_relevance,
    load_relevance_cases,
)


class RecipeIndex(sift.Index):
    title = sift.TextField()
    method = sift.TextField()
    cooked = sift.IntegerField(sortable=True)

    class Meta:
        name = "test_relevance_recipes"


RECIPES = [
    {
        "id": "soup",
        "title": "Tomato soup",
        "method": "Simmer the vegetables for an hour",
        "cooked": 0,
    },
    {
        "id": "stew",
        "title": "Winter stew",
        "method": "Add tomato, more tomato and tomato paste",
        "cooked": 5000,
    },
    {
        "id": "bread",
        "title": "Rye bread",
        "method": "Knead, rest and bake",
        "cooked": 10,
    },
]

CASES = [
    RelevanceCase("dish name", "tomato", expected="soup", top=1),
    RelevanceCase("other dishes stay out", "bread", expected="bread", forbidden="stew"),
]


@pytest.fixture(params=["memory", "sqlite"])
def recipes(
    request: pytest.FixtureRequest, search_backends: dict[str, Any], tmp_path: Path
) -> sift.Search[RecipeIndex]:
    search_backends["sqlite"] = {
        "BACKEND": "python_sift.backends.sqlite.SQLiteBackend",
        "OPTIONS": {"url": f"sqlite:///{tmp_path / 'recipes.db'}"},
    }
    alias = "default" if request.param == "memory" else "sqlite"
    search = RecipeIndex.search().using(alias)
    search.get_backend().setup(RecipeIndex)
    for result in indexing.update(RecipeIndex, RECIPES, using=[alias]):
        result.wait()
    return search


def by_title(search: sift.Search[RecipeIndex], text: str) -> sift.Search[RecipeIndex]:
    return search.query(
        text, fields=[RecipeIndex.title.boosted(50), RecipeIndex.method]
    )


def by_method(search: sift.Search[RecipeIndex], text: str) -> sift.Search[RecipeIndex]:
    return search.query(
        text, fields=[RecipeIndex.title, RecipeIndex.method.boosted(50)]
    )


def test_a_relevant_search_passes(recipes: sift.Search[RecipeIndex]) -> None:
    search = by_title(recipes, "tomato")

    assert_relevant(search, expected="soup", forbidden="stew", top=1)
    assert_relevant(search, expected=["stew", "soup"], forbidden=["bread"], top=2)
    asyncio.run(aassert_relevant(search, expected="soup", top=1))


def test_a_failure_names_the_documents_and_shows_the_results(
    recipes: sift.Search[RecipeIndex],
) -> None:
    search = by_method(recipes, "tomato")

    with pytest.raises(AssertionError) as failure:
        assert_relevant(search, expected="soup", forbidden="stew", top=1)

    assert str(failure.value) == (
        "search on test_relevance_recipes: 'tomato', top 1\n"
        "  Missing: soup (not in the first 1 of 2 results)\n"
        "  Forbidden: stew at 1\n"
        "  Results:\n"
        "    1. stew  Winter stew"
    )
    with pytest.raises(AssertionError) as awaited:
        asyncio.run(aassert_relevant(search, expected="soup", forbidden="stew", top=1))
    assert str(awaited.value) == str(failure.value)


def test_a_failure_tells_a_document_that_does_not_match_from_a_low_one(
    recipes: sift.Search[RecipeIndex],
) -> None:
    with pytest.raises(AssertionError, match="bread .not in the results at all"):
        assert_relevant(by_title(recipes, "tomato"), expected="bread")
    with pytest.raises(AssertionError, match="Results: none"):
        assert_relevant(by_title(recipes, "pancakes"), expected="bread")


def test_only_the_first_results_count_whatever_page_the_search_is_on(
    recipes: sift.Search[RecipeIndex],
) -> None:
    assert_relevant(by_title(recipes, "tomato").page(2, size=1), expected="soup", top=1)


def test_a_report_covers_every_case(recipes: sift.Search[RecipeIndex]) -> None:
    cases = [
        *CASES,
        RelevanceCase("both dishes", "tomato", expected=["soup", "stew"], top=2),
        RelevanceCase("no bread", "tomato", forbidden="bread"),
    ]

    report = evaluate_relevance(lambda text: by_method(recipes, text), cases)

    assert [outcome.case.name for outcome in report.failures] == ["dish name"]
    assert report.pass_rate == 0.75
    assert report.recall == 0.75
    assert report.mean_reciprocal_rank == pytest.approx(2 / 3)
    assert report.unwanted_count == 0
    assert str(report) == (
        "Cases passed               3 of 4\n"
        "Expected documents found   3 of 4\n"
        "Mean reciprocal rank       0.67\n"
        "Forbidden documents shown  0\n"
        "\n"
        "FAILED dish name: 'tomato', top 1\n"
        "  Missing: soup (not in the first 1 of 2 results)\n"
        "  Results:\n"
        "    1. stew  Winter stew"
    )
    with pytest.raises(AssertionError, match="FAILED dish name"):
        report.assert_passed()


def test_result_presence_cases_detect_new_misses_and_false_matches(recipes):
    cases = [
        RelevanceCase("find a dish", "tomato", has_results=True, top=1),
        RelevanceCase("unrelated", "absent", has_results=False, top=1),
    ]
    comparison = compare_relevance(
        recipes.query,
        lambda text: recipes.query("absent" if text == "tomato" else "tomato"),
        cases,
    )
    comparison.baseline.assert_passed()
    assert len(comparison.regressions) == 2
    assert "Results -> no results" in str(comparison)
    assert "No results -> results" in str(comparison)
    assert "Expected at least one result" in str(comparison.candidate)
    assert "Expected no results" in str(comparison.candidate)
    with pytest.raises(ValueError, match="empty search"):
        RelevanceCase("invalid", "x", has_results=False, expected="x")


def test_saved_rankings_can_be_rejudged_without_the_original_engine(tmp_path, recipes):
    path = tmp_path / "before.json"
    before = evaluate_relevance(lambda text: by_title(recipes, text), CASES)
    before.save(path)
    assert "Tomato soup" not in path.read_text()
    with pytest.raises(FileExistsError):
        before.save(path)

    cases = [CASES[1], replace(CASES[0], grades={"soup": 3, "stew": 1})]
    saved = RelevanceReport.load(path, cases)
    candidate = evaluate_relevance(lambda text: by_method(recipes, text), cases)
    comparison = RelevanceComparison(saved, candidate)
    live = compare_relevance(
        lambda text: by_title(recipes, text),
        lambda text: by_method(recipes, text),
        cases,
    )
    assert str(comparison) == str(live)
    assert saved.mean_ndcg == 1
    assert [change.case.name for change in comparison.regressions] == ["dish name"]
    with pytest.raises(ValueError, match="same order"):
        RelevanceComparison(before, candidate)
    with pytest.raises(ValueError, match="same named"):
        RelevanceReport.load(path, CASES[:1])
    with pytest.raises(ValueError, match="dish name"):
        RelevanceReport.load(path, [replace(CASES[0], query="different"), CASES[1]])


@pytest.mark.parametrize(
    "changes",
    [
        {"ids": []},
        {"ids": ["a", "a"]},
        {"ids": [1]},
        {"total": True},
        {"total_is_exact": "yes"},
        {"top": True},
        {"ids": ["a", "b"], "total": 2},
    ],
)
def test_saved_rankings_must_be_complete(tmp_path, recipes, changes):
    path = tmp_path / "before.json"
    evaluate_relevance(recipes.query, CASES).save(path)
    saved = json.loads(path.read_text())
    saved["rankings"]["dish name"].update(changes)
    path.write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="dish name"):
        RelevanceReport.load(path, CASES)


def test_load_cases_for_a_search(tmp_path, recipes):
    path = tmp_path / "cases.json"
    path.write_text(
        '[{"name":"entrée","query":"tomato","expected":["soup"],'
        '"forbidden":42,"grades":{"soup":3,"stew":1},"top":2}]',
        encoding="utf-8",
    )
    cases = load_relevance_cases(path)
    assert cases[0].name == "entrée"
    evaluate_relevance(lambda text: by_title(recipes, text), cases).assert_passed()


@pytest.mark.parametrize(
    "data",
    [
        "{}",
        "[]",
        "[false]",
        '[{"name":"a","query":"q","expected":true}]',
        '[{"name":"a","query":"q","expected":1,"typo":1}]',
        '[{"name":"a","query":"q","grades":{"1":1,"1":2}}]',
        '[{"name":"a","query":"q","expected":1},{"name":"a","query":"x","expected":2}]',
    ],
)
def test_invalid_case_files_are_refused(tmp_path, data):
    path = tmp_path / "cases.json"
    path.write_text(data)
    with pytest.raises(ValueError):
        load_relevance_cases(path)


def test_graded_cases_weigh_early_hits_and_do_not_average_away_losses(recipes):
    grades = {"soup": 3, "stew": 1}
    cases = [
        RelevanceCase("dish", "tomato", top=2, grades=grades, min_ndcg=0.5),
        RelevanceCase("method", "tomato", top=2, grades={"stew": 3, "soup": 1}),
        RelevanceCase("not a dish", "tomato", forbidden="bread"),
    ]
    grades.clear()

    def title(text):
        return by_title(recipes, text)

    def method(text):
        return by_method(recipes, text)

    comparison = compare_relevance(title, method, cases)
    discounted = (1 + 7 / math.log2(3)) / (7 + 1 / math.log2(3))
    assert comparison.candidate.mean_ndcg == pytest.approx((1 + discounted) / 2)
    assert comparison.baseline.mean_ndcg == comparison.candidate.mean_ndcg
    assert comparison.candidate.recall is None
    comparison.candidate.assert_passed()
    with pytest.raises(AssertionError, match="FAILED method"):
        comparison.baseline.assert_passed()
    with pytest.raises(AssertionError, match="WORSE dish"):
        comparison.assert_no_regressions()
    assert [change.case.name for change in comparison.improvements] == ["method"]
    assert comparison.regressions[0].ndcg_change == pytest.approx(discounted - 1)
    assert "nDCG: 1.0000 ->" in str(comparison)
    assert str(asyncio.run(acompare_relevance(title, method, cases))) == str(comparison)


def test_grades_are_cut_off_at_top_and_unjudged_hits_earn_nothing(recipes):
    case = RelevanceCase("best", "tomato", grades={"soup": 3, "stew": 1}, top=1)
    for query, score in (("soup", 1), ("stew", 1 / 7), ("bread", 0), ("absent", 0)):
        report = evaluate_relevance(recipes.query, [replace(case, query=query)])
        assert report.outcomes[0].ndcg == pytest.approx(score)
        assert report.outcomes[0].passed == (score == 1)


def test_grades_reject_conflicts_and_invalid_thresholds():
    for grades in ({"a": 0}, {"a": True}, {"a": 11}, {1: 1, "1": 2}):
        with pytest.raises(ValueError, match="grade"):
            RelevanceCase("invalid", "x", grades=grades)
    with pytest.raises(ValueError, match="forbidden"):
        RelevanceCase("invalid", "x", forbidden=1, grades={"1": 2})
    for minimum in (-1, 1.1, float("nan"), True):
        with pytest.raises(ValueError, match="min_ndcg"):
            RelevanceCase("invalid", "x", grades={"1": 1}, min_ndcg=minimum)


def test_a_prepared_search_is_a_configuration(
    recipes: sift.Search[RecipeIndex],
) -> None:
    report = evaluate_relevance(recipes.order_by(RecipeIndex.cooked.asc()).query, CASES)

    report.assert_passed()
    assert report.pass_rate == report.recall == report.mean_reciprocal_rank == 1


def test_a_comparison_shows_what_gets_worse_and_better(
    recipes: sift.Search[RecipeIndex],
) -> None:
    cases = [
        CASES[0],
        RelevanceCase("filling dish", "tomato", expected="stew", top=1),
        RelevanceCase("both dishes", "tomato", expected=["soup", "stew"], top=2),
        CASES[1],
    ]

    comparison = compare_relevance(
        lambda text: by_title(recipes, text),
        lambda text: by_method(recipes, text),
        cases,
    )

    assert [change.case.name for change in comparison.regressions] == ["dish name"]
    assert [change.case.name for change in comparison.improvements] == ["filling dish"]
    assert str(comparison) == (
        "                           Baseline  Candidate\n"
        "Cases passed               3 of 4    3 of 4\n"
        "Expected documents found   4 of 5    4 of 5\n"
        "Mean reciprocal rank       0.75      0.75\n"
        "Forbidden documents shown  0         0\n"
        "\n"
        "WORSE dish name: 'tomato', top 1\n"
        "  Expected soup: 1 -> not in the top\n"
        "  Results:\n"
        "    1. stew  Winter stew\n"
        "\n"
        "BETTER filling dish: 'tomato', top 1\n"
        "  Expected stew: not in the top -> 1\n"
        "\n"
        "MOVED both dishes: 'tomato', top 2\n"
        "  Expected soup: 1 -> 2\n"
        "  Expected stew: 2 -> 1"
    )
    with pytest.raises(AssertionError, match="WORSE dish name"):
        comparison.assert_no_regressions()


def test_cases_that_already_failed_are_no_regressions(
    recipes: sift.Search[RecipeIndex],
) -> None:
    comparison = compare_relevance(
        lambda text: by_method(recipes, text),
        lambda text: by_method(recipes, text),
        CASES,
    )

    assert comparison.candidate.failures
    comparison.assert_no_regressions()
    assert str(comparison).endswith("No case changed.")


def test_a_gain_does_not_make_up_for_a_loss_in_the_same_case(
    recipes: sift.Search[RecipeIndex],
) -> None:
    comparison = compare_relevance(
        lambda text: by_title(recipes, "bread"),
        lambda text: by_title(recipes, "tomato"),
        [
            RelevanceCase("trade", "x", expected=["soup", "bread"], top=2),
            RelevanceCase("new unwanted", "x", forbidden="stew", top=2),
            RelevanceCase("found", "x", expected="soup", top=1),
        ],
    )

    names = [change.case.name for change in comparison.regressions]
    assert names == ["trade", "new unwanted"]
    assert [change.case.name for change in comparison.improvements] == ["found"]


def test_async_reports_match_the_sync_ones(
    recipes: sift.Search[RecipeIndex],
) -> None:
    def title(text: str) -> sift.Search[RecipeIndex]:
        return by_title(recipes, text)

    def method(text: str) -> sift.Search[RecipeIndex]:
        return by_method(recipes, text)

    report = asyncio.run(aevaluate_relevance(method, CASES))
    comparison = asyncio.run(acompare_relevance(title, method, CASES))

    assert str(report) == str(evaluate_relevance(method, CASES))
    assert str(comparison) == str(compare_relevance(title, method, CASES))


def test_configurations_can_be_different_backends(
    recipes: sift.Search[RecipeIndex],
) -> None:
    indexing.update(RecipeIndex, RECIPES, using=["secondary"])

    comparison = compare_relevance(
        recipes.query, RecipeIndex.search().using("secondary").query, CASES[1:]
    )

    comparison.assert_no_regressions()


def test_ids_that_are_not_text_match_the_documents(
    recipes: sift.Search[RecipeIndex],
) -> None:
    key = uuid.uuid4()
    rows = [{**RECIPES[0], "id": key}, {**RECIPES[1], "id": 7}]
    alias = recipes.backend_alias
    for result in indexing.update(RecipeIndex, rows, using=[alias]):
        result.wait()

    assert_relevant(recipes.query("tomato"), expected=[key, 7])
    assert_relevant(recipes.query("winter"), expected=7, forbidden=key)


def test_report_keeps_the_requested_cutoff_and_ids(recipes):
    @sift.register_rewriter
    def more(index, spec, backend):
        return replace(spec, page_size=2)

    ids = ["stew"]
    case = RelevanceCase("first", "tomato", expected=ids, top=1)
    report = evaluate_relevance(lambda text: by_title(recipes, text), [case])
    ids.clear()
    assert report.failures[0].missing == ("stew",)


def test_cached_results_are_not_used(search_backends: dict[str, Any]) -> None:
    indexing.update(RecipeIndex, RECIPES)
    read: list[bool] = []

    @sift.register_rewriter
    def record(
        index: type[sift.Index], spec: sift.SearchSpec, backend: sift.BaseBackend
    ) -> sift.SearchSpec:
        read.append(spec.cache)
        return spec

    evaluate_relevance(RecipeIndex.search, CASES)

    assert read == [False, False]


def test_a_search_error_names_its_case() -> None:
    def broken(text: str) -> sift.Search[RecipeIndex]:
        return RecipeIndex.search().query(text, profile="missing")

    with pytest.raises(sift.FieldError) as error:
        evaluate_relevance(broken, CASES)

    assert error.value.__notes__ == ["In relevance case dish name: 'tomato', top 1"]


def test_cases_that_cannot_mean_anything_are_refused() -> None:
    with pytest.raises(ValueError, match="expected or forbidden"):
        RelevanceCase("empty", "tomato")
    with pytest.raises(ValueError, match="at least 1"):
        RelevanceCase("no room", "tomato", forbidden="soup", top=0)
    with pytest.raises(ValueError, match="don't fit in the top 1"):
        RelevanceCase("too many", "tomato", expected=["soup", "stew"], top=1)
    with pytest.raises(ValueError, match="soup can't be both"):
        RelevanceCase("both", "tomato", expected="soup", forbidden=["soup"])
    with pytest.raises(ValueError, match="at least one relevance case"):
        evaluate_relevance(RecipeIndex.search, [])
    with pytest.raises(ValueError, match="used twice: dish name"):
        evaluate_relevance(RecipeIndex.search, [CASES[0], CASES[0]])
