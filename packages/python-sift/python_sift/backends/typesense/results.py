"""Typesense's multi-search responses as sift results."""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.lifts import Unfinished, overloaded
from python_sift.backends.hosted import facets
from python_sift.backends.typesense.planning import Plan
from python_sift.backends.typesense.values import Json
from python_sift.display import highlight
from python_sift.exceptions import BackendError
from python_sift.query.facets import TermsFacet
from python_sift.results import FacetResult, FacetResults, Hit, Results
from python_sift.schema.index import Document

if TYPE_CHECKING:
    from python_sift.query.search import SearchSpec
    from python_sift.schema.index import Index


def checked(response: Any) -> list[Json]:
    """A multi-search response's results; Typesense reports a failed search
    in its result rather than with an error status."""
    results: list[Json] = list(response["results"])
    for result in results:
        if "error" in result:
            message = f"Typesense: {result['error']}"
            if "sift_tokens_" in message:
                message += (
                    " Rebuild the index (sift rebuild) after adding a custom analyzer."
                )
            busy = overloaded(int(result.get("code") or 0))
            raise (Unfinished if busy else BackendError)(message)
        if result.get("search_cutoff"):
            raise Unfinished("Typesense timed out before completing the search.")
    return results


def parse_results[I: "Index"](
    index: type[I],
    spec: "SearchSpec",
    search_plan: Plan,
    responses: Sequence[Json],
    *,
    numeric: dict[str, FacetResult],
    expanded_counts: dict[str, list[Json]] | None = None,
) -> "Results[I]":
    """``responses`` answer ``search_plan.queries()``."""
    main, *facet_responses = responses
    groups: int | None = None
    if search_plan.groups:
        counted, valued, *facet_responses = facet_responses
        (entry,) = counted["facet_counts"]
        # A document without a value is a group of its own.
        groups = entry["stats"]["total_values"] + counted["found"] - valued["found"]
    counts: dict[str, list[Json]] = {
        entry["field_name"]: entry["counts"] for entry in main.get("facet_counts", [])
    }
    for response in facet_responses:
        for entry in response.get("facet_counts", []):
            counts[entry["field_name"]] = entry["counts"]
    counts.update(expanded_counts or {})
    found: dict[str, FacetResult] = {}
    for facet in spec.facets:
        if isinstance(facet, TermsFacet):
            found[facet.field] = facets.terms_result(
                index.get_field(facet.field),
                facet,
                {
                    str(entry["value"]): entry["count"]
                    for entry in counts.get(facet.field, [])
                },
            )
        elif facet.field in numeric:
            found[facet.field] = numeric[facet.field]
    raws = (
        [group["hits"][0] for group in main.get("grouped_hits", [])]
        if spec.collapse is not None
        else main.get("hits", [])
    )
    return Results(
        index=index,
        spec=spec,
        hits=tuple(hit(index, spec, raw) for raw in raws),
        # Typesense only estimates how many groups it found.
        total=main.get("found", 0) if groups is None else groups,
        total_is_exact=spec.collapse is None or groups is not None,
        facets=FacetResults(found),
        raw=list(responses) if len(responses) > 1 else main,
    )


def hit[I: "Index"](index: type[I], spec: "SearchSpec", raw: Json) -> Hit[I]:
    document = raw["document"]
    data = {name: document.get(name) for name in index.get_fields()}
    highlights = {}
    typed = highlight.Typed.of(spec.query)
    for name in spec.highlight:
        entry = (raw.get("highlight") or {}).get(name)
        entries = entry if isinstance(entry, list) else [entry]
        marked = tuple(
            part
            for item in entries
            if isinstance(item, dict) and highlight.has_match(item.get("value"))
            for part in highlight.fragments(item["value"], spec.snippets, typed)
        )
        if marked:
            highlights[name] = marked
    score = raw.get("text_match") if spec.query is not None else None
    if "vector_distance" in raw:
        # Cosine/inner-product distance (lower is closer) as a similarity.
        score = 1 - raw["vector_distance"] / 2
    doc_id = str(document["id"])
    return Hit(
        id=doc_id,
        doc=index.from_document(Document(doc_id, index.from_json(data))),
        score=None if score is None else float(score),
        highlights=highlights,
    )


def matched_tokens(raw: Json) -> list[str]:
    """The words a hit matched (Typesense's ``matched_tokens``)."""
    tokens = []
    for entry in (raw.get("highlight") or {}).values():
        for item in entry if isinstance(entry, list) else [entry]:
            if not isinstance(item, dict):
                continue
            for token in item.get("matched_tokens", []):
                parts = token if isinstance(token, list) else [token]
                tokens += [str(part) for part in parts]
    return tokens
