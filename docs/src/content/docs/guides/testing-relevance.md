---
title: Testing relevance
description: Check that searches put the right documents first, and compare two configurations before you switch.
---

This page covers testing the order of your results: which documents a search must show first, and which it mustn't. It also shows how to compare two configurations on the same queries, for example before you change a boost. For testing code that searches in general, see [Testing your search](testing.md).

Use `python_sift.relevance` from a test, script or shell. The functions work on every backend and need no test framework. They're also available from `python_sift.testing` with pytest installed.

## Check one search

`assert_relevant` checks the first results of a search:

```python
from python_sift.relevance import assert_relevant

from blog.search import ArticleIndex


def test_the_policy_guide_ranks_high():
    assert_relevant(
        ArticleIndex.search("climate"),
        expected="policy-guide",
        forbidden="office-air-conditioning",
        top=3,
    )
```

| Argument | Meaning |
|---|---|
| `expected` | One document id, or several. All of them must be in the first `top` results, in any order. |
| `forbidden` | One document id, or several. None of them may be in the first `top` results. They may still match further down. |
| `top` | How many results to look at. The default is 10. |

Give `expected`, `forbidden` or both. The search's filters, boosts and sorting apply as usual. Its page number and page size don't matter.

A failure shows what is wrong and what came back, with each document's first searchable text:

```text
AssertionError: search on articles: 'climate', top 3
  Missing: policy-guide (not in the first 3 of 4 results)
  Forbidden: office-air-conditioning at 1
  Results:
    1. office-air-conditioning  Climate control in the office
    2. climate-march  Climate march draws thousands
    3. climate-quiz  Climate quiz
```

"Not in the first 3 of 4 results" means the document may match but rank too low, so look at boosts and profiles. "Not in the results at all" means the search doesn't find it, so look at the fields, the language, synonyms or filters.

## Check a list of queries

Fixing one query often breaks another. Keep the queries that matter to you in a list of cases, and check them together:

```python title="tests/test_relevance.py"
from python_sift.relevance import RelevanceCase, evaluate_relevance

from blog.search import ArticleIndex

CASES = [
    RelevanceCase("broad topic", "climate", expected="policy-guide", top=3),
    RelevanceCase(
        "two guides",
        "gardening",
        expected=["spring-garden", "balcony-garden"],
        top=5,
    ),
    RelevanceCase(
        "not the office",
        "climate policy",
        forbidden="office-air-conditioning",
        top=1,
    ),
]


def test_relevance():
    evaluate_relevance(ArticleIndex.search, CASES).assert_passed()
```

Each case has a name of its own, a query, and the same arguments as `assert_relevant`. All cases run, so one failure lists every case that fails.

The first argument is the configuration to test: a function that takes the query's text and returns a search. `ArticleIndex.search` is one. So is the `query` method of a search you prepared:

```python
published = ArticleIndex.search().filter(ArticleIndex.status == "published")

evaluate_relevance(published.query, CASES)
```

Use a lambda for anything else:

```python
evaluate_relevance(
    lambda text: ArticleIndex.search().query(text, profile="lookup"), CASES
)
```

Test the search your visitors use, with the same filters and boosts as your search page.

### Read the report

`evaluate_relevance` returns a `RelevanceReport`. Printing it shows four numbers and the cases that failed:

```text
Cases passed               2 of 3
Expected documents found   2 of 3
Mean reciprocal rank       0.50
Forbidden documents shown  0

FAILED broad topic: 'climate', top 3
  Missing: policy-guide (not in the first 3 of 4 results)
  Results:
    1. office-air-conditioning  Climate control in the office
    2. climate-march  Climate march draws thousands
    3. climate-quiz  Climate quiz
```

| Property | Meaning |
|---|---|
| `pass_rate` | The share of cases that passed, from 0 to 1. |
| `recall` | The share of all expected documents that were in their case's top results, from 0 to 1. |
| `mean_reciprocal_rank` | How high the first expected document ranks, averaged over the cases. It is 1 when it always comes first, 0.5 when it always comes second, and 0 when it is never in the top. |
| `mean_ndcg` | The average ranking quality of cases with grades, or `None` if there are none. |
| `unwanted_count` | How many forbidden documents were shown. |
| `failures` | The outcomes of the cases that failed. |
| `outcomes` | The outcome of every case. |

`recall` and `mean_reciprocal_rank` only count cases with expected documents. They are `None` when there are none.

Each `RelevanceOutcome` has the `case`, the `hits`, and the ids that are `missing` or `unwanted`.

You may not get every query right. To accept some failures, set a minimum instead of calling `assert_passed()`:

```python
report = evaluate_relevance(ArticleIndex.search, CASES)

assert report.pass_rate >= 0.9, str(report)
```

## Catch searches that stop finding anything

Use `has_results=True` when the documents change often but a query should always return something. Use `False` for queries that should find nothing. Either change in the wrong direction counts as a regression. With `top=1`, the check needs only the first hit.

```python
RelevanceCase("in stock", "coffee", has_results=True, top=1)
RelevanceCase("retired product", "SKU-1729", has_results=False, top=1)
```

## Keep cases in a JSON file

`load_relevance_cases()` takes a path to a UTF-8 JSON array. Each object takes the same arguments as `RelevanceCase`. Use strings for UUIDs and for the keys of `grades`.

```json
[
  {"name": "overview", "query": "climate", "expected": "policy-guide", "top": 3},
  {"name": "ranking", "query": "policy", "grades": {"policy-guide": 3, "policy-faq": 1}}
]
```

```python
from python_sift.relevance import load_relevance_cases

cases = load_relevance_cases("cases.json")
evaluate_relevance(ArticleIndex.search, cases).assert_passed()
```

## When some results are better than others

Give documents grades when finding the right documents in the wrong order would still disappoint a visitor:

```python
case = RelevanceCase(
    "policy overview",
    "climate policy",
    grades={"policy-guide": 3, "policy-faq": 2, "news-archive": 1},
    top=2,
    min_ndcg=0.9,
)
report = evaluate_relevance(ArticleIndex.search, [case])
report.assert_passed()
```

Grades are integers from 1 to 10. Ungraded documents earn no credit. You can grade more documents than fit in `top`. Use `expected` as well for documents that must appear regardless of the score.

`outcome.ndcg` compares the order shown with the best possible order at `top`. Each hit earns `(2**grade - 1) / log2(position + 1)`, starting at position 1. The sum divided by the best possible sum is 1 for an ideal ranking and 0 if no graded document appears. `min_ndcg` defaults to 1. Set it to 0 to measure ranking quality without requiring a minimum.

## Compare two configurations

`compare_relevance` runs the same cases with the configuration you have, the baseline, and the one you consider, the candidate:

```python
from python_sift.relevance import compare_relevance

comparison = compare_relevance(
    ArticleIndex.search,
    lambda text: ArticleIndex.search(
        text, fields=[ArticleIndex.title, ArticleIndex.body.boosted(5)]
    ),
    CASES,
)
print(comparison)
```

```text
                           Baseline  Candidate
Cases passed               2 of 3    3 of 3
Expected documents found   2 of 3    3 of 3
Mean reciprocal rank       0.50      1.00
Forbidden documents shown  0         0

BETTER broad topic: 'climate', top 3
  Expected policy-guide: not in the top -> 1
```

Each case that changed is listed under one of these words:

| Word | Meaning |
|---|---|
| `WORSE` | An expected document dropped out of the top, a forbidden one came in, `has_results` stopped matching, or nDCG fell, even if it still meets the minimum. This counts even if another document in the same case improved. |
| `BETTER` | An expected document came into the top, a forbidden one left it, `has_results` started matching, or nDCG rose, and nothing got worse. |
| `MOVED` | Documents changed position within the top. |

To fail a test when the candidate makes a case worse, call `assert_no_regressions()`. A case that already failed with the baseline counts only if it gets worse:

```python
comparison.assert_no_regressions()
```

The comparison's `regressions` and `improvements` hold those cases, and `baseline` and `candidate` hold the two reports.

The configurations can differ in anything, as long as both use the same document ids. Compare two backends to prepare a move to another engine:

```python
compare_relevance(
    ArticleIndex.search().using("postgres").query,
    ArticleIndex.search().using("elasticsearch").query,
    CASES,
)
```

To compare settings that change how documents are indexed, such as a field's language or analyzer, define a second index with another name and load the same documents into both.

## Save a baseline

When only one index is available, save its ranking before a rebuild and compare it with the rebuilt index. Keep the corpus and document ids stable so changes reflect the ranking.

```python
from python_sift.relevance import (
    RelevanceComparison,
    RelevanceReport,
    evaluate_relevance,
)

evaluate_relevance(ArticleIndex.search, CASES).save("before.json")

# After rebuilding:
baseline = RelevanceReport.load("before.json", CASES)
candidate = evaluate_relevance(ArticleIndex.search, CASES)
comparison = RelevanceComparison(baseline, candidate)
comparison.assert_no_regressions()
```

`save()` creates a new file and refuses to overwrite an existing one. It stores case names, queries, cutoffs, ranked ids and totals, without document text or engine scores. Saved hits expose only `id`. `load()` matches cases by name, checks the query and cutoff, and scores the saved positions against the **current** expectations. You can reorder cases and revise grades without running the old configuration again.

## Async

`aassert_relevant`, `aevaluate_relevance` and `acompare_relevance` take the same arguments and are awaited:

```python
from python_sift.relevance import aevaluate_relevance

report = await aevaluate_relevance(ArticleIndex.search, CASES)
```

## Which backend and documents to use

Engines rank differently, and the memory backend only counts words. Run relevance tests on the engine you use in production, with the [engine fixtures](testing.md#testing-against-the-real-engine), and wait for the writes before you search.

Use documents that look like your real ones. Include some that match the words but aren't what people look for, because those are what a ranking has to get right.

Each case is one search, and a comparison runs two per case. The searches run one after another and don't use cached results.

## See also

- [Relevance](relevance.md), for the settings that change the ranking
- [Testing your search](testing.md)
- [Analytics](../django/analytics.md), to find the queries worth a case
