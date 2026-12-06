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
  itself, alike on every engine: exact up to ``SCAN`` (1,000) products a
  facet's count search finds (fewer where an engine pages less), and
  from those first ones beyond. One extra request per facet in a group
  with a selection.
"""

from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from sift.backends.base.base import FACET_SCAN
from sift.query import facets
from sift.query.facets import Bucket, FacetResult, TermsFacet
from sift.query.nodes import And, AnyOf, Node, Within
from sift.results import FacetResults

if TYPE_CHECKING:
    from sift.query.search import Search, SearchSpec
    from sift.results import Results
    from sift.schema.index import Index


SCAN = FACET_SCAN
"""Products a grouped facet's counts are taken from, at most."""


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
    for path in spec.picks:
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


def plan(
    search: "Search[Any]",
) -> tuple["Search[Any]", list[tuple[TermsFacet, "Search[Any]", Node | None]]] | None:
    """The main search and a count search per grouped facet; None when
    nothing needs picking."""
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
    main = search._with(
        filters=(*spec.filters, *within),
        facets=tuple(f for f in spec.facets if id(f) not in grouped_facets),
    )
    counts = []
    for path, group in grouped.items():
        for facet in group:
            count = search._with(
                filters=(*spec.filters, *selection_filters(spec, leaving_out=facet)),
                facets=(),
                sort=(),
                highlight=(),
                snippets=None,
                collapse=None,
                after=None,
                after_sort="",
                snapshot=None,
                fields=(path,),
                page=1,
                page_size=SCAN,
            )
            limit = count.get_backend().features.limits.max_page_size
            if limit is not None and limit < SCAN:
                count = count._with(page_size=limit)
            others = _within(path, [f for f in group if f is not facet])
            counts.append((facet, count, others))
    return main, counts


def _count(
    facet: TermsFacet, others: Node | None, found: "Results[Any]"
) -> FacetResult:
    """``facet``'s values counted on the elements meeting ``others``: a
    product counts once per value one of its qualifying elements has."""
    from sift.backends.memory import FilterCompiler

    path = facet.field.split(".", 1)[0]
    sub = facet.field.split(".", 1)[1]
    test = (
        FilterCompiler().compile(others.child)
        if isinstance(others, Within)
        else (lambda data: True)
    )
    tally: dict[Any, int] = {}
    for hit in found.hits:
        values: set[Any] = set()
        for element in hit.doc._data.get(path) or ():
            if test({f"{path}.{key}": value for key, value in element.items()}):
                value = element.get(sub)
                for item in value if isinstance(value, list) else [value]:
                    if item is not None:
                        values.add(item)
        for value in values:
            tally[value] = tally.get(value, 0) + 1
    chosen = set(facet.selected)
    ordered = sorted(tally.items(), key=lambda item: (-item[1], str(item[0])))
    buckets = [
        Bucket(value, count, value in chosen) for value, count in ordered[: facet.size]
    ]
    shown = {bucket.value for bucket in buckets}
    buckets += [
        Bucket(value, tally.get(value, 0), True)
        for value in facet.selected
        if value not in shown
    ]
    return FacetResult(facet.field, tuple(buckets))


def merge(
    results: "Results[Any]",
    counted: list[tuple[TermsFacet, Node | None, "Results[Any]"]],
) -> "Results[Any]":
    """``results`` with the grouped facets' counts, selections marked (a
    selected value with no count left still shows, at 0)."""
    merged = dict(results.facets.items())
    for facet, others, found in counted:
        merged[facet.field] = _count(facet, others, found)
    return replace(results, facets=FacetResults(merged))
