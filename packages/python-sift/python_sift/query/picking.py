"""Facets that pick within one element of a nested field: a red M variant,
not a red S next to a blue M.

    search = (
        ProductIndex.search("shirt")
        .pick_within(ProductIndex.variants)
        .facet(
            ProductIndex.variants.color.terms(multi=True).select("red"),
            ProductIndex.variants.size.terms(multi=True).select("M"),
        )
    )

Without ``pick_within``, each facet's selection is a filter of its own,
and a shirt with a red S and a blue M is found for "red" and "M". With
it, the selections on the field's facets hold for one element together:

- **Hits:** the selections become one ``match()`` filter, so hits are
  right on every engine that filters within an element
  (``Feature.FILTER_NESTED``), and ``hit.matched`` names the elements.
- **Counts:** within one element too. Each facet of the group is counted
  from the elements of the products the other facets' selections leave
  (its own left out, so values stay pickable together, red *and* blue):
  with "M" ticked, the colour facet counts products with an M variant of
  that colour. The elements come with the documents, so sift counts them
  itself, alike on every engine: exact up to ``FACET_SCAN`` (1,000) products a
  facet's count search finds (fewer where an engine pages less), and
  from those first ones beyond. One extra request per facet in a group
  with a selection.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from python_sift.query import facets
from python_sift.query.evaluate import element_test
from python_sift.query.facets import FACET_SCAN, TermsFacet
from python_sift.query.nodes import And, AnyOf, Node, Within
from python_sift.results import Bucket, FacetResult, FacetResults

if TYPE_CHECKING:
    from python_sift.query.search import Search, SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index


def facets_per_nested(index: type["Index"], faceted: Iterable[str]) -> dict[str, int]:
    """How many of the ``faceted`` fields are sub-fields of each nested
    field of ``index``: two or more is where picking within one matters."""
    nested = {name for name, composite in index._objects.items() if composite.nested}
    counts: dict[str, int] = {}
    for field in faceted:
        path, dot, _sub = field.partition(".")
        if dot and path in nested:
            counts[path] = counts.get(path, 0) + 1
    return counts


def _grouped(spec: "SearchSpec") -> dict[str, list[TermsFacet]]:
    """The facets each picked field groups, when one has a selection."""
    found: dict[str, list[TermsFacet]] = {}
    for path in spec.pick_within:
        group = [
            facet
            for facet in spec.facets
            if isinstance(facet, TermsFacet) and facet.field.startswith(f"{path}.")
        ]
        if any(facet.selected for facet in group):
            found[path] = group
    return found


def _within(path: str, group: Sequence[TermsFacet]) -> Node | None:
    """One element holding every selection of ``group``."""
    parts: list[Node] = [
        AnyOf(facet.field, tuple(facet.selected)) for facet in group if facet.selected
    ]
    if not parts:
        return None
    return Within(path, parts[0] if len(parts) == 1 else And(tuple(parts)))


def selection_filters(
    spec: "SearchSpec", *, leaving_out: TermsFacet | None = None
) -> tuple[Node, ...]:
    """Every facet selection of ``spec`` as filters, but ``leaving_out``'s:
    a picked field's as one element holding them all, the others each on
    their own. What a search without the facets filters by."""
    grouped = _grouped(spec)
    in_groups = {id(facet) for group in grouped.values() for facet in group}
    found = [
        node
        for path, group in grouped.items()
        if (node := _within(path, [f for f in group if f is not leaving_out]))
        is not None
    ]
    found += facets.selection_filters(f for f in spec.facets if id(f) not in in_groups)
    return tuple(found)


@dataclass(frozen=True)
class Count:
    """One grouped facet's count search."""

    facet: TermsFacet
    """As the search declared it: the key its result goes under."""
    counted: TermsFacet
    """As the backend reads it (rewritten: stored names, normalized values)."""
    others: Node | None
    """The other selections of its group, as one element."""
    spec: "SearchSpec"


@dataclass(frozen=True)
class Plan:
    """How a search with picked facets runs: ``main`` for the hits and the
    other facets, and one count search per grouped facet, all taken from
    ``counting`` rewritten once."""

    main: "Search[Any]"
    counting: "Search[Any]"
    """The search without paging, sorting or highlights, its facets kept so
    rewriting sees (and normalizes) their selections."""

    def counts(self, rewritten: "SearchSpec") -> tuple[Count, ...]:
        """The count searches, from ``counting``'s rewritten spec."""
        declared = dict(
            zip(
                (id(facet) for facet in rewritten.facets),
                self.counting.spec.facets,
                strict=True,
            )
        )
        found = []
        for path, group in _grouped(rewritten).items():
            for facet in group:
                spec = replace(
                    rewritten,
                    filters=(
                        *rewritten.filters,
                        *selection_filters(rewritten, leaving_out=facet),
                    ),
                    facets=(),
                    fields=(path,),
                )
                others = _within(path, [f for f in group if f is not facet])
                original = declared[id(facet)]
                assert isinstance(original, TermsFacet)
                found.append(Count(original, facet, others, spec))
        return tuple(found)


def plan(search: "Search[Any]") -> Plan | None:
    """How to run ``search``; None when nothing needs picking."""
    spec = search.spec
    grouped = _grouped(spec)
    if not grouped:
        return None
    grouped_facets = {id(facet) for group in grouped.values() for facet in group}
    within = [
        node
        for path, group in grouped.items()
        if (node := _within(path, group)) is not None
    ]
    main = replace(
        spec,
        filters=(*spec.filters, *within),
        facets=tuple(f for f in spec.facets if id(f) not in grouped_facets),
    )
    limit = search.get_backend().features.limits.max_page_size
    counting = replace(
        spec,
        sort=(),
        highlight=(),
        snippets=None,
        collapse=None,
        after=None,
        after_sort="",
        snapshot=None,
        page=1,
        page_size=FACET_SCAN if limit is None else min(limit, FACET_SCAN),
    )
    return Plan(replace(search, spec=main), replace(search, spec=counting))


def _count(count: Count, found: "Results[Any]") -> FacetResult:
    """The facet's values counted on the elements meeting the group's other
    selections: a product counts once per value one of its qualifying
    elements has."""
    facet, others = count.counted, count.others
    path, _dot, sub = facet.field.partition(".")
    test = (
        element_test(path, others.child)
        if isinstance(others, Within)
        else (lambda element: True)
    )
    tally: dict[Any, int] = {}
    for hit in found.hits:
        values: set[Any] = set()
        for element in hit.doc._data.get(path) or ():
            if test(element):
                value = element.get(sub)
                for item in value if isinstance(value, list) else [value]:
                    if item is not None:
                        values.add(item)
        for value in values:
            tally[value] = tally.get(value, 0) + 1
    chosen = set(facet.selected)
    ordered = sorted(tally.items(), key=lambda item: (-item[1], str(item[0])))
    buckets = [
        Bucket(value, tallied, value in chosen)
        for value, tallied in ordered[: facet.size]
    ]
    shown = {bucket.value for bucket in buckets}
    buckets += [
        Bucket(value, tally.get(value, 0), True)
        for value in facet.selected
        if value not in shown
    ]
    return FacetResult(count.facet.field, tuple(buckets))


def merge(
    results: "Results[Any]", counted: Iterable[tuple[Count, "Results[Any]"]]
) -> "Results[Any]":
    """``results`` with the grouped facets' counts, selections marked (a
    selected value with no count left still shows, at 0)."""
    merged = dict(results.facets.items())
    for count, found in counted:
        merged[count.facet.field] = _count(count, found)
    return replace(results, facets=FacetResults(merged))
