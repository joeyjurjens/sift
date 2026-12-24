"""Checking which documents a project's searches put in their first results.

``assert_relevant()`` checks one search. ``evaluate_relevance()`` runs a list
of named cases and reports on all of them at once, and
``compare_relevance()`` runs the same cases with two configurations, to see
what a change to boosts, profiles or a backend makes better and worse.

Only positions count, never scores: those aren't comparable between engines
or between configurations.
"""

import json
import math
import textwrap
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from uuid import UUID

from python_sift.query.nodes import typed_text
from python_sift.query.search import Search
from python_sift.results import Hit, Results

type DocumentId = str | int | UUID
type SearchFor = Callable[[str], Search[Any]]
"""A configuration under test: the search for a query, e.g.
``ArticleIndex.search``, or the ``query`` method of a prepared search."""

LABEL_WIDTH = 60


def _ids(given: DocumentId | Collection[DocumentId]) -> tuple[str, ...]:
    if isinstance(given, str | int | UUID):
        return (str(given),)
    return tuple(dict.fromkeys(str(item) for item in given))


@dataclass(frozen=True)
class RelevanceCase:
    """A query and what its first ``top`` results must and mustn't hold.

    ``expected`` and ``forbidden`` are one document id or several. The
    expected documents may be in any order within the first ``top``;
    forbidden ones may still match, as long as they rank below it.
    """

    name: str
    query: str
    expected: DocumentId | Collection[DocumentId] = ()
    forbidden: DocumentId | Collection[DocumentId] = ()
    top: int = 10
    grades: Mapping[Any, int] | tuple[tuple[DocumentId, int], ...] = ()
    min_ndcg: float = 1.0
    has_results: bool | None = None

    def __post_init__(self) -> None:
        expected, forbidden = _ids(self.expected), _ids(self.forbidden)
        object.__setattr__(self, "expected", expected)
        object.__setattr__(self, "forbidden", forbidden)
        if type(self.top) is not int or self.top < 1:
            raise ValueError(f"{self.name!r}: top must be at least 1.")
        grades: dict[str, int] = {}
        entries = (
            self.grades.items() if isinstance(self.grades, Mapping) else self.grades
        )
        for key, grade in entries:
            if not isinstance(key, str | int | UUID):
                raise ValueError(
                    f"{self.name!r}: grade documents by string, integer or UUID id."
                )
            if type(grade) is not int or not 1 <= grade <= 10:
                raise ValueError(f"{self.name!r}: give an integer grade from 1 to 10.")
            if str(key) in grades or str(key) in forbidden:
                raise ValueError(
                    f"{self.name!r}: duplicate or forbidden graded document {key}."
                )
            grades[str(key)] = grade
        object.__setattr__(self, "grades", tuple(grades.items()))
        if isinstance(self.min_ndcg, bool) or not 0 <= self.min_ndcg <= 1:
            raise ValueError(f"{self.name!r}: min_ndcg must be between 0 and 1.")
        if not grades and self.min_ndcg != 1:
            raise ValueError(f"{self.name!r}: min_ndcg requires grades.")
        if self.has_results is not None and type(self.has_results) is not bool:
            raise ValueError(f"{self.name!r}: has_results must be true or false.")
        if self.has_results is False and (expected or grades):
            raise ValueError(
                f"{self.name!r}: an empty search can't have expected or graded documents."
            )
        if not expected and not forbidden and not grades and self.has_results is None:
            raise ValueError(
                f"{self.name!r}: give expected or forbidden documents, grades or has_results."
            )
        if len(expected) > self.top:
            raise ValueError(
                f"{self.name!r}: {len(expected)} expected documents don't fit in "
                f"the top {self.top}; raise top."
            )
        if both := [doc_id for doc_id in expected if doc_id in forbidden]:
            raise ValueError(
                f"{self.name!r}: {', '.join(both)} can't be both expected and forbidden."
            )


@dataclass(frozen=True)
class SavedHit:
    """Only the document id is saved in a relevance baseline."""

    id: str


@dataclass(frozen=True)
class RelevanceOutcome:
    """What a search returned for one case."""

    case: RelevanceCase
    hits: tuple[Hit[Any] | SavedHit, ...]
    """The first ``case.top`` hits."""
    total: int
    total_is_exact: bool = True

    @property
    def expected(self) -> dict[str, int | None]:
        """Each expected document's position, from 1; ``None`` when it isn't
        in the top."""
        return self._positions(self.case.expected)

    @property
    def forbidden(self) -> dict[str, int | None]:
        """Each forbidden document's position, from 1; ``None`` when it isn't
        in the top, as it should be."""
        return self._positions(self.case.forbidden)

    @property
    def missing(self) -> tuple[str, ...]:
        """The expected documents that aren't in the top."""
        return tuple(key for key, at in self.expected.items() if at is None)

    @property
    def unwanted(self) -> tuple[str, ...]:
        """The forbidden documents that are in the top."""
        return tuple(key for key, at in self.forbidden.items() if at is not None)

    @property
    def wrong_count(self) -> bool:
        return (
            self.case.has_results is not None
            and bool(self.hits) != self.case.has_results
        )

    @property
    def passed(self) -> bool:
        score = self.ndcg
        return (
            not self.missing
            and not self.unwanted
            and not self.wrong_count
            and (score is None or score >= self.case.min_ndcg)
        )

    @property
    def ndcg(self) -> float | None:
        """Normalized discounted cumulative gain at the case's cutoff."""
        if not self.case.grades:
            return None
        grades = dict(self.case.grades)

        def gain(values: Iterable[int]) -> float:
            return math.fsum(
                (2**grade - 1) / math.log2(rank + 1)
                for rank, grade in enumerate(values, 1)
            )

        ideal = sorted(grades.values(), reverse=True)[: self.case.top]
        return gain(grades.get(hit.id, 0) for hit in self.hits) / gain(ideal)

    @property
    def reciprocal_rank(self) -> float | None:
        """1 divided by the position of the first expected document, 0 when
        none is in the top; ``None`` when the case expects none."""
        positions = self.expected.values()
        if not positions:
            return None
        return max(1 / at if at is not None else 0.0 for at in positions)

    def _positions(
        self, wanted: DocumentId | Collection[DocumentId]
    ) -> dict[str, int | None]:
        found = {hit.id: at for at, hit in enumerate(self.hits, start=1)}
        return {doc_id: found.get(doc_id) for doc_id in _ids(wanted)}

    def __str__(self) -> str:
        lines = [_title(self.case)]
        if self.wrong_count:
            lines.append(
                "  Expected at least one result."
                if self.case.has_results
                else "  Expected no results."
            )
        if (score := self.ndcg) is not None:
            lines.append(f"  nDCG: {score:.4f} (minimum {self.case.min_ndcg:g})")
        if self.missing:
            lines.append(f"  Missing: {', '.join(self.missing)} ({self._searched()})")
        if self.unwanted:
            shown = ", ".join(
                f"{doc_id} at {self.forbidden[doc_id]}" for doc_id in self.unwanted
            )
            lines.append(f"  Forbidden: {shown}")
        return "\n".join([*lines, *self._results()])

    def _searched(self) -> str:
        """Whether a missing document may still match, further down."""
        if not self.total_is_exact:
            return f"not in the first {len(self.hits)} results; total is inexact"
        if self.total > len(self.hits):
            return f"not in the first {len(self.hits)} of {self.total} results"
        return "not in the results at all"

    def _results(self) -> list[str]:
        if not self.hits:
            return ["  Results: none"]
        return [
            "  Results:",
            *(
                f"    {at}. {hit.id}  {_label(hit)}".rstrip()
                for at, hit in enumerate(self.hits, start=1)
            ),
        ]


@dataclass(frozen=True)
class RelevanceReport:
    """Every case's outcome with one configuration; ``str()`` explains it."""

    outcomes: tuple[RelevanceOutcome, ...]

    def save(self, path: str | Path) -> None:
        """Create a JSON baseline without storing documents, labels or scores."""
        _checked(item.case for item in self.outcomes)
        rankings = {
            item.case.name: {
                "query": item.case.query,
                "top": item.case.top,
                "ids": [hit.id for hit in item.hits],
                "total": item.total,
                "total_is_exact": item.total_is_exact,
            }
            for item in self.outcomes
        }
        data = json.dumps(
            {"version": 1, "rankings": rankings}, indent=2, ensure_ascii=False
        )
        with Path(path).open("x", encoding="utf-8") as file:
            file.write(data + "\n")

    @classmethod
    def load(
        cls, path: str | Path, cases: Iterable[RelevanceCase]
    ) -> "RelevanceReport":
        """Judge a saved ranking with the supplied cases, in their current order."""
        cases = _checked(cases)
        data = _read_json(path)
        if (
            not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
            or not isinstance(data.get("rankings"), dict)
        ):
            raise ValueError("Expected a version 1 relevance baseline.")
        rankings = data["rankings"]
        if set(rankings) != {case.name for case in cases}:
            raise ValueError("The baseline must contain the same named cases.")
        return cls(tuple(_saved(case, rankings[case.name]) for case in cases))

    @property
    def failures(self) -> tuple[RelevanceOutcome, ...]:
        return tuple(outcome for outcome in self.outcomes if not outcome.passed)

    @property
    def pass_rate(self) -> float:
        """The share of cases that passed, from 0 to 1."""
        return 1 - len(self.failures) / len(self.outcomes)

    @property
    def recall(self) -> float | None:
        """The share of all expected documents that were in their case's top;
        ``None`` when no case expects any."""
        positions = self._expected_positions()
        if not positions:
            return None
        return sum(at is not None for at in positions) / len(positions)

    @property
    def mean_reciprocal_rank(self) -> float | None:
        """How high the first expected document ranks: 1 when it always
        comes first, 0.5 when it always comes second, 0 when it's never in
        the top. ``None`` when no case expects any document."""
        ranks = [
            outcome.reciprocal_rank
            for outcome in self.outcomes
            if outcome.reciprocal_rank is not None
        ]
        return sum(ranks) / len(ranks) if ranks else None

    @property
    def mean_ndcg(self) -> float | None:
        scores = [
            score for outcome in self.outcomes if (score := outcome.ndcg) is not None
        ]
        return math.fsum(scores) / len(scores) if scores else None

    @property
    def unwanted_count(self) -> int:
        """How many forbidden documents were in their case's top."""
        return sum(len(outcome.unwanted) for outcome in self.outcomes)

    def assert_passed(self) -> None:
        """Fail with the report unless every case passed."""
        __tracebackhide__ = True
        if self.failures:
            raise AssertionError(str(self))

    def _expected_positions(self) -> list[int | None]:
        return [at for outcome in self.outcomes for at in outcome.expected.values()]

    def _metrics(self) -> dict[str, str]:
        positions = self._expected_positions()
        found = sum(at is not None for at in positions)
        rank = self.mean_reciprocal_rank
        passed = len(self.outcomes) - len(self.failures)
        return {
            "Cases passed": f"{passed} of {len(self.outcomes)}",
            "Expected documents found": f"{found} of {len(positions)}",
            "Mean reciprocal rank": "-" if rank is None else f"{rank:.2f}",
            **(
                {"Mean nDCG": f"{score:.4f}"}
                if (score := self.mean_ndcg) is not None
                else {}
            ),
            "Forbidden documents shown": str(self.unwanted_count),
        }

    def __str__(self) -> str:
        summary = _table([[name, value] for name, value in self._metrics().items()])
        return "\n\n".join(
            [summary, *(f"FAILED {outcome}" for outcome in self.failures)]
        )


@dataclass(frozen=True)
class RelevanceChange:
    """One case's outcome with the baseline and with the candidate."""

    baseline: RelevanceOutcome
    candidate: RelevanceOutcome

    @property
    def case(self) -> RelevanceCase:
        return self.baseline.case

    @property
    def regressed(self) -> bool:
        """Whether the candidate loses an expected document, shows a new
        forbidden one or lowers nDCG. Another gain doesn't make up for it."""
        return bool(
            set(self.candidate.missing) - set(self.baseline.missing)
            or set(self.candidate.unwanted) - set(self.baseline.unwanted)
            or self.ndcg_change < 0
            or (self.candidate.wrong_count and not self.baseline.wrong_count)
        )

    @property
    def improved(self) -> bool:
        """Whether the candidate has fewer problems, and no new ones."""
        return not self.regressed and (
            set(self.candidate.missing) != set(self.baseline.missing)
            or set(self.candidate.unwanted) != set(self.baseline.unwanted)
            or self.ndcg_change > 0
            or self.baseline.wrong_count != self.candidate.wrong_count
        )

    @property
    def ndcg_change(self) -> float:
        """Candidate minus baseline, zero for cases without grades."""
        return (self.candidate.ndcg or 0.0) - (self.baseline.ndcg or 0.0)

    @property
    def moved(self) -> bool:
        """Whether an expected or forbidden document changed position."""
        return (
            self.baseline.expected != self.candidate.expected
            or self.baseline.forbidden != self.candidate.forbidden
            or self.ndcg_change != 0
            or self.baseline.wrong_count != self.candidate.wrong_count
        )

    def __str__(self) -> str:
        lines = [_title(self.case)]
        if self.baseline.wrong_count != self.candidate.wrong_count:
            lines.append(
                "  No results -> results"
                if self.candidate.hits
                else "  Results -> no results"
            )
        if self.ndcg_change:
            lines.append(
                f"  nDCG: {self.baseline.ndcg:.4f} -> {self.candidate.ndcg:.4f}"
            )
        for kind, before, after in (
            ("Expected", self.baseline.expected, self.candidate.expected),
            ("Forbidden", self.baseline.forbidden, self.candidate.forbidden),
        ):
            lines += [
                f"  {kind} {doc_id}: {_place(before[doc_id])} -> {_place(at)}"
                for doc_id, at in after.items()
                if at != before[doc_id]
            ]
        if self.regressed:
            lines += self.candidate._results()
        return "\n".join(lines)


@dataclass(frozen=True)
class RelevanceComparison:
    """The same cases with two configurations; ``str()`` explains what changed."""

    baseline: RelevanceReport
    candidate: RelevanceReport

    def __post_init__(self) -> None:
        if tuple(item.case for item in self.baseline.outcomes) != tuple(
            item.case for item in self.candidate.outcomes
        ):
            raise ValueError("Compare the same relevance cases in the same order.")

    @property
    def changes(self) -> tuple[RelevanceChange, ...]:
        """Every case's two outcomes, in the order of the cases."""
        return tuple(
            RelevanceChange(before, after)
            for before, after in zip(
                self.baseline.outcomes, self.candidate.outcomes, strict=True
            )
        )

    @property
    def regressions(self) -> tuple[RelevanceChange, ...]:
        return tuple(change for change in self.changes if change.regressed)

    @property
    def improvements(self) -> tuple[RelevanceChange, ...]:
        return tuple(change for change in self.changes if change.improved)

    def assert_no_regressions(self) -> None:
        """Fail with the comparison if the candidate made any case worse."""
        __tracebackhide__ = True
        if self.regressions:
            raise AssertionError(str(self))

    def __str__(self) -> str:
        after = self.candidate._metrics()
        summary = _table(
            [
                ["", "Baseline", "Candidate"],
                *(
                    [name, value, after[name]]
                    for name, value in self.baseline._metrics().items()
                ),
            ]
        )
        moved = [
            change
            for change in self.changes
            if change.moved and not change.regressed and not change.improved
        ]
        blocks = [
            *(f"WORSE {change}" for change in self.regressions),
            *(f"BETTER {change}" for change in self.improvements),
            *(f"MOVED {change}" for change in moved),
        ]
        return "\n\n".join([summary, *(blocks or ["No case changed."])])


def assert_relevant(
    search: Search[Any],
    *,
    expected: DocumentId | Collection[DocumentId] = (),
    forbidden: DocumentId | Collection[DocumentId] = (),
    top: int = 10,
) -> None:
    """Fail unless every ``expected`` document, and no ``forbidden`` one, is
    in the search's first ``top`` results. The search's own page and page
    size don't matter."""
    __tracebackhide__ = True
    case = _case_of(search, expected, forbidden, top)
    _require(_outcome(case, _first(search, top).execute()))


async def aassert_relevant(
    search: Search[Any],
    *,
    expected: DocumentId | Collection[DocumentId] = (),
    forbidden: DocumentId | Collection[DocumentId] = (),
    top: int = 10,
) -> None:
    __tracebackhide__ = True
    case = _case_of(search, expected, forbidden, top)
    _require(_outcome(case, await _first(search, top).aexecute()))


def evaluate_relevance(
    search_for: SearchFor, cases: Iterable[RelevanceCase]
) -> RelevanceReport:
    """Run every case's query through ``search_for`` and report on them all.

    One search per case, one after another, past the result cache.
    """
    outcomes = []
    for case in _checked(cases):
        with _naming(case):
            results = _first(search_for(case.query), case.top).execute()
        outcomes.append(_outcome(case, results))
    return RelevanceReport(tuple(outcomes))


async def aevaluate_relevance(
    search_for: SearchFor, cases: Iterable[RelevanceCase]
) -> RelevanceReport:
    outcomes = []
    for case in _checked(cases):
        with _naming(case):
            results = await _first(search_for(case.query), case.top).aexecute()
        outcomes.append(_outcome(case, results))
    return RelevanceReport(tuple(outcomes))


def compare_relevance(
    baseline: SearchFor, candidate: SearchFor, cases: Iterable[RelevanceCase]
) -> RelevanceComparison:
    """Run every case with both configurations and report what changed.

    They may differ in anything a search can: fields, profile, boosts, index
    or backend, as long as the document ids are the same.
    """
    cases = _checked(cases)
    return RelevanceComparison(
        evaluate_relevance(baseline, cases), evaluate_relevance(candidate, cases)
    )


async def acompare_relevance(
    baseline: SearchFor, candidate: SearchFor, cases: Iterable[RelevanceCase]
) -> RelevanceComparison:
    cases = _checked(cases)
    return RelevanceComparison(
        await aevaluate_relevance(baseline, cases),
        await aevaluate_relevance(candidate, cases),
    )


def _read_json(path: str | Path) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        values = dict(pairs)
        if len(values) != len(pairs):
            raise ValueError("Duplicate key in relevance cases.")
        return values

    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def _saved(case: RelevanceCase, row: Any) -> RelevanceOutcome:
    if (
        not isinstance(row, dict)
        or row.get("query") != case.query
        or type(row.get("top")) is not int
        or row["top"] != case.top
    ):
        raise ValueError(f"{case.name!r}: baseline query or cutoff differs.")
    ids, total, exact = row.get("ids"), row.get("total"), row.get("total_is_exact")
    if (
        not isinstance(ids, list)
        or not all(isinstance(key, str) for key in ids)
        or len(set(ids)) != len(ids)
        or type(total) is not int
        or total < 0
        or type(exact) is not bool
        or len(ids) != (min(total, case.top) if exact else case.top)
    ):
        raise ValueError(f"{case.name!r}: invalid or incomplete baseline ranking.")
    return RelevanceOutcome(case, tuple(SavedHit(key) for key in ids), total, exact)


def load_relevance_cases(path: str | Path) -> tuple[RelevanceCase, ...]:
    """Read and validate a JSON array of cases before sending any searches."""
    rows = _read_json(path)
    if not isinstance(rows, list):
        raise ValueError("Give a JSON array of relevance cases.")
    cases = []
    for number, row in enumerate(rows, 1):
        try:
            if not isinstance(row, dict):
                raise ValueError("Give a JSON object.")
            if not isinstance(row.get("name"), str) or not row["name"].strip():
                raise ValueError("Give a non-empty name.")
            if not isinstance(row.get("query"), str):
                raise ValueError("Give a query string.")
            for key in ("expected", "forbidden"):
                ids = row.get(key, [])
                if not isinstance(ids, list):
                    ids = [ids]
                if any(type(value) not in (str, int) for value in ids):
                    raise ValueError(f"Give string or integer ids for {key}.")
            if not isinstance(row.get("grades", {}), dict):
                raise ValueError("Give grades as a JSON object.")
            cases.append(RelevanceCase(**row))
        except (ValueError, TypeError) as error:
            raise ValueError(f"Case {number}: {error}") from error
    return _checked(cases)


def _checked(cases: Iterable[RelevanceCase]) -> tuple[RelevanceCase, ...]:
    cases = tuple(cases)
    if not cases:
        raise ValueError("Give at least one relevance case.")
    names = Counter(case.name for case in cases)
    if repeated := sorted(name for name, count in names.items() if count > 1):
        raise ValueError(
            f"Give each relevance case its own name; used twice: {', '.join(repeated)}."
        )
    return cases


def _case_of(
    search: Search[Any],
    expected: DocumentId | Collection[DocumentId],
    forbidden: DocumentId | Collection[DocumentId],
    top: int,
) -> RelevanceCase:
    return RelevanceCase(
        name=f"search on {search.index._meta.name}",
        query=typed_text(search.spec.query) or "",
        expected=expected,
        forbidden=forbidden,
        top=top,
    )


def _first(search: Search[Any], top: int) -> Search[Any]:
    # Rules such as synonyms can change without the cached results changing.
    first = search.after(None).page(1, size=top).cache(False)
    return replace(first, spec=replace(first.spec, snapshot=None))


def _outcome(case: RelevanceCase, results: Results[Any]) -> RelevanceOutcome:
    if len({hit.id for hit in results.hits[: case.top]}) != len(
        results.hits[: case.top]
    ):
        raise ValueError(f"{_title(case)}: the backend returned duplicate documents.")
    if len(results.hits) < case.top and (
        not results.total_is_exact or len(results.hits) < results.total
    ):
        raise ValueError(
            f"{_title(case)}: the backend did not return a complete top {case.top}."
        )
    return RelevanceOutcome(
        case, results.hits[: case.top], results.total, results.total_is_exact
    )


def _require(outcome: RelevanceOutcome) -> None:
    __tracebackhide__ = True
    if not outcome.passed:
        raise AssertionError(str(outcome))


@contextmanager
def _naming(case: RelevanceCase) -> Generator[None]:
    """Say which case a search error came from."""
    try:
        yield
    except Exception as error:
        error.add_note(f"In relevance case {_title(case)}")
        raise


def _title(case: RelevanceCase) -> str:
    return f"{case.name}: {case.query!r}, top {case.top}"


def _place(at: int | None) -> str:
    return "not in the top" if at is None else str(at)


def _label(hit: Hit[Any] | SavedHit) -> str:
    """The document's first text, to recognise it by next to its id."""
    if isinstance(hit, SavedHit):
        return ""
    for boost in type(hit.doc).searchable_fields():
        value = hit.doc._data.get(boost.field)
        if isinstance(value, str) and value:
            return textwrap.shorten(value, LABEL_WIDTH, placeholder="...")
    return ""


def _table(rows: Sequence[Sequence[str]]) -> str:
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    return "\n".join(
        "  ".join(
            cell.ljust(width) for cell, width in zip(row, widths, strict=True)
        ).rstrip()
        for row in rows
    )
