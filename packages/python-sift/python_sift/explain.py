"""Describe a search without dumping its spec, engine request or documents."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from python_sift.backends.base.base import BaseBackend
from python_sift.backends.base.features import Feature, Limits, Support
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.backends.memory import MemoryBackend
from python_sift.exceptions import InvalidSearch
from python_sift.query import (
    hybrid,
    localize,
    minimum,
    nodes,
    picking,
    positions,
    ranking,
    relax,
    rerank,
    rewrite,
)
from python_sift.query.evaluate import condition_factor
from python_sift.query.facets import TermsFacet
from python_sift.query.search import Search, SearchSpec
from python_sift.query.sorting import SCORE, by_score
from python_sift.results import Hit, Results
from python_sift.schema.fields import Field
from python_sift.schema.index import Index
from python_sift.schema.objects import Object
from python_sift.text.words import words

__all__ = [
    "Explanation",
    "HitExplanation",
    "SearchPlan",
    "aexplain",
    "explain",
    "explain_results",
]


@dataclass(frozen=True)
class SearchPlan:
    query: str
    filters: tuple[str, ...]
    sort: tuple[str, ...]
    boosts: tuple[str, ...]
    page: int
    page_size: int


@dataclass(frozen=True)
class HitExplanation:
    """One position on the page, without the document or its id."""

    score: float | None
    highlighted: tuple[str, ...]
    matched_elements: dict[str, int]
    pinned: bool
    contributions: tuple[float | None, ...]
    """In boost order: additions to the value multiplier, or multipliers
    for conditions. None means unknown, withheld or not applicable."""


@dataclass(frozen=True)
class Explanation:
    backend: str
    before: SearchPlan
    after: SearchPlan
    features: dict[Feature, Support | None]
    limits: Limits
    notes: tuple[str, ...]
    hits: tuple[HitExplanation, ...] | None

    def __str__(self) -> str:
        lines = [f"Backend: {self.backend}"]
        for label, before, after in (
            ("Query", self.before.query, self.after.query),
            ("Filters", ", ".join(self.before.filters), ", ".join(self.after.filters)),
            ("Boosts", ", ".join(self.before.boosts), ", ".join(self.after.boosts)),
            ("Order", ", ".join(self.before.sort), ", ".join(self.after.sort)),
        ):
            if before != after:
                lines.append(f"{label}: {before or 'none'} → {after or 'none'}")
            elif after:
                lines.append(f"{label}: {after}")
        lines.append(f"Page {self.after.page}, size {self.after.page_size}")
        lines.extend(
            f"{key}: {value or 'unsupported'}" for key, value in self.features.items()
        )
        if self.limits != Limits():
            lines.append(str(self.limits))
        lines.extend(self.notes)
        if self.hits is not None:
            lines.append(f"Hits on page: {len(self.hits)}")
            lines.extend(f"{i}. {hit}" for i, hit in enumerate(self.hits, 1))
        return "\n".join(lines)


type _Fields = Sequence[Field[Any] | type[Object]]


class _Describe:
    """Labels agree across both plans. Only this temporary object sees the keys."""

    def __init__(self, index: type[Index], spec: SearchSpec, fields: _Fields) -> None:
        self.index = index
        declared = {
            field.name if isinstance(field, Field) else field._path for field in fields
        }
        found = localize.localized(index, spec.language, dict(spec.dimension_keys))
        if found:
            # A stored name can contain a customer's key. Only the logical
            # field can be allowed, and only for the key this search reads.
            declared.difference_update(found.languages)
        self.declared = declared
        self.visible = {name: name for name in declared}
        self.active: dict[str, str] = {}
        self.fallbacks: set[str] = set()
        if found:
            self.active = {
                stored: name for name, stored in found.names.items() if name in declared
            }
            self.visible.update(self.active)
            for name, (stored, _) in found.fallbacks.items():
                if name in declared:
                    self.visible[stored] = name
                    self.fallbacks.add(name)
        self.names: dict[str, str] = {}
        self.terms: dict[str, str] = {}

    def name(self, field: str) -> str:
        if field in self.visible:
            return self.visible[field]
        return self.names.setdefault(field, f"field#{len(self.names) + 1}")

    def node(self, node: nodes.Node | None) -> str:
        if node is None or isinstance(node, nodes.Everything):
            return "all"
        if node.family is not None:
            return "native (opaque)"
        if isinstance(node, nodes.And | nodes.Or):
            join = " AND " if isinstance(node, nodes.And) else " OR "
            return "(" + join.join(self.node(child) for child in node.children) + ")"
        if isinstance(node, nodes.Not):
            return f"NOT {self.node(node.child)}"
        if isinstance(node, nodes.Within):
            return f"within {self.name(node.path)}: {self.node(node.child)}"
        if isinstance(node, nodes.Pinned):
            return f"pin {len(node.ids)} over {self.node(node.query)}"
        if isinstance(node, nodes.Hybrid):
            return f"hybrid({self.node(node.text)}, {self.node(node.vector)}, semantic_ratio={node.semantic_ratio})"
        if isinstance(node, nodes.DocumentIds):
            return "document ids"
        if isinstance(node, nodes.TextNode | nodes.SimilarTo):
            fields = ", ".join(
                f"{self.name(item.field)}^{item.boost:g}"
                for item in node.fields or self.index.searchable_fields()
            )
            if isinstance(node, nodes.SimilarTo):
                return f"similar in {fields}"
            labels = " ".join(
                self.terms.setdefault(word, f"w{len(self.terms) + 1}")
                for word in words(node.text)
            )
            if isinstance(node, nodes.Match):
                mode = node.operator.value
                if node.at_least is not None:
                    mode += f" at_least={node.at_least}"
                if node.prefix_last:
                    mode += " prefix_last"
            else:
                mode = type(node).__name__
            return f"{mode} [{labels}] in {fields}"
        if isinstance(node, nodes.FieldNode):
            name = self.name(node.field)
            if isinstance(node, nodes.Compare):
                return f"{name} {node.op.value}"
            if isinstance(node, nodes.ValueMatch):
                mode = "prefix" if node.prefix else "exact"
                return f"{mode} {name}^{node.boost:g}"
            if isinstance(node, nodes.Nearest | nodes.NearestText):
                return f"nearest {node.k} in {name}"
            return f"{name} {type(node).__name__}"
        return "custom (opaque)"

    def boost(self, boost: ranking.AnyBoost) -> str:
        if isinstance(boost, ranking.ConditionalBoost):
            return f"multiply by {boost.factor:g} if {self.node(boost.condition)}"
        if isinstance(boost, ranking.ExactBoost):
            return f"multiply by {boost.factor:g} if exact in {self.name(boost.field)}"
        if isinstance(boost, ranking.ProximityBoost):
            return f"proximity({self.name(boost.field)}) weight={boost.weight:g}"
        if isinstance(boost, ranking.DistanceBoost):
            return (
                f"distance({self.name(boost.field)}) weight={boost.weight:g} "
                f"half_life={boost.half_life_km:g}km"
            )
        label = f"{self.name(boost.field)} weight={boost.weight:g}"
        if boost.half_life is not None:
            return f"{label} half_life={boost.half_life:g}s"
        return label

    def plan(self, spec: SearchSpec) -> SearchPlan:
        query = self.node(spec.query)
        filters = (*spec.filters, *picking.selection_filters(spec))
        order = []
        for item in spec.sort:
            name = "score" if item.field == SCORE else self.name(item.field)
            if item.origin is not None:
                name = f"distance({name})"
            order.append(f"{name} {'desc' if item.descending else 'asc'}")
        return SearchPlan(
            query,
            tuple(self.node(node) for node in filters),
            tuple(order) or (("score desc",) if by_score(spec) else ()),
            tuple(self.boost(boost) for boost in spec.boosts),
            spec.page,
            spec.page_size,
        )

    def values(self, hit: Hit[Any]) -> dict[str, Any]:
        data = hit.doc._data
        allowed = {name: data[name] for name in self.declared if name in data}
        # A fallback in only() hides whether the chosen language has a value.
        for stored, name in self.active.items():
            if stored in data:
                allowed[stored] = data[stored]
            elif name in allowed and name not in self.fallbacks:
                allowed[stored] = allowed[name]
        return allowed

    @staticmethod
    def contribution(boost: ranking.AnyBoost, data: dict[str, Any]) -> float | None:
        if (
            isinstance(boost, ranking.ProximityBoost)
            and boost.fallback
            and not data.get(boost.field)
        ):
            return None
        if isinstance(
            boost, ranking.Boost | ranking.DistanceBoost | ranking.ProximityBoost
        ):
            # Recomputing age at a different instant would give a different lift.
            if isinstance(boost, ranking.Boost) and boost.half_life is not None:
                return None
            return boost.factor(data[boost.field]) if boost.field in data else None
        if not isinstance(boost, ranking.ConditionalBoost):
            return None
        for node in boost.condition.walk():
            if isinstance(node, nodes.And | nodes.Or | nodes.Not):
                continue
            if not isinstance(node, nodes.FieldNode) or node.field not in data:
                return None
        return condition_factor((boost,))(data)

    def hit(self, spec: SearchSpec, hit: Hit[Any], local: bool) -> HitExplanation:
        pins, _ = ranking.without_pins(spec.query)
        pinned = hit.id in pins
        data = self.values(hit) if local and not pinned and spec.boosts else {}
        highlighted = dict.fromkeys(
            self.visible[name]
            for name, parts in hit.highlights.items()
            if parts and name in self.visible
        )
        return HitExplanation(
            hit.score,
            tuple(highlighted),
            {
                self.visible[name]: len(items)
                for name, items in hit.matched_positions.items()
                if name in self.visible
            },
            pinned,
            tuple(
                self.contribution(boost, data) if data else None
                for boost in spec.boosts
            ),
        )


def _features(
    backend: BaseBackend, index: type[Index], before: SearchSpec, spec: SearchSpec
) -> dict[Feature, Support | None]:
    roots = [*spec.filters, *ranking.conditions(spec.boosts)]
    if spec.query is not None:
        roots.append(spec.query)
    needed = {
        feature for root in roots for node in root.walk() for feature in node.features()
    }
    # These can disappear in the rewrite itself.
    for query in (before.query, spec.query):
        for node in query.walk() if query else ():
            if isinstance(node, nodes.UserQuery):
                needed.add(Feature.TEXT_USER_SYNTAX)
            if isinstance(node, nodes.SimilarTo):
                needed.add(Feature.TEXT_MORE_LIKE_THIS)
            if isinstance(node, nodes.Match) and node.split_join:
                needed.add(Feature.TEXT_SPLIT_JOIN)
    if relax.relaxing(before) or relax.relaxing(spec):
        needed.add(Feature.TEXT_RELAX)
    if before.rewrite and before.query is not None:
        needed.update(
            rule.native
            for rule in rewrite.rewriters
            if isinstance(rule, rewrite.RuleSource)
            and rule.source is not None
            and rule.native is not None
        )
    for facet in spec.facets:
        needed.add(facet.requires)
        if isinstance(facet, TermsFacet) and facet.multi:
            needed.add(Feature.FACET_DISJUNCTIVE)
    if spec.native:
        needed.add(Feature.REQUEST_HOOKS)
    if spec.boosts:
        needed.add(Feature.RANKING_BOOST)
    if spec.highlight:
        needed.add(Feature.RESULTS_HIGHLIGHT)
    if spec.collapse:
        needed.add(Feature.RESULTS_COLLAPSE)
    if any(item.origin is not None for item in spec.sort):
        needed.add(Feature.SORT_GEO_DISTANCE)
    if spec.snapshot:
        needed.add(Feature.PAGINATION_SNAPSHOT)
    if spec.after is not None:
        needed.add(Feature.PAGINATION_CURSOR)
        if (not spec.sort and by_score(spec)) or any(
            s.field == SCORE for s in spec.sort
        ):
            needed.add(Feature.PAGINATION_CURSOR_BY_RELEVANCE)
    if hybrid.find_hybrid(spec):
        needed.add(Feature.VECTOR_HYBRID)
    support = {key: backend.features.support(key) for key in sorted(needed)}
    if positions.position_of(spec.after) is not None:
        support[Feature.PAGINATION_CURSOR] = Support.EMULATED
    if ranking.proximity(spec.boosts):
        support[Feature.RANKING_BOOST] = Support.EMULATED
        if Feature.PAGINATION_CURSOR_BY_RELEVANCE in support:
            support[Feature.PAGINATION_CURSOR_BY_RELEVANCE] = Support.EMULATED
    counting = minimum.needed(backend, spec)
    if counting:
        for feature in (
            Feature.TEXT_RELAX,
            Feature.TEXT_SPLIT_JOIN,
            Feature.TEXT_USER_SYNTAX,
        ):
            if feature in support:
                support[feature] = Support.EMULATED
    if support.get(Feature.VECTOR_HYBRID) is Support.NATIVE and (
        counting or not backend.native_hybrid(index, spec)
    ):
        support[Feature.VECTOR_HYBRID] = Support.EMULATED
    return support


def _explain(search: Search[Any], fields: _Fields, hits: bool) -> Steps[Explanation]:
    backend = search.get_backend()
    results: Results[Any] | None = None
    if hits:
        if search.spec.snapshot and search.spec.snapshot.id is not None:
            raise InvalidSearch("Use hits=False to avoid advancing an open snapshot.")
        results = yield Call(search.execute, search.aexecute)
        spec = results.spec
        if snapshot := spec.snapshot:
            yield backend.blocking(lambda: backend.close_snapshot(snapshot))
    else:
        picked = picking.plan(search)
        main = picked.main if picked else search
        spec = yield Call(main.rewritten, main.arewritten)
    return _report(search, spec, results, fields)


def _report(
    search: Search[Any],
    spec: SearchSpec,
    results: Results[Any] | None,
    fields: _Fields,
) -> Explanation:
    backend = search.get_backend()
    index = results.index if results is not None else search.stored_index()
    describe = _Describe(index, search.spec, fields)
    spec = hybrid.single_side(spec)
    features = _features(backend, index, search.spec, spec)
    limits = backend.features.limits
    notes: list[str] = []
    if type(backend) is not MemoryBackend:
        notes.append("Native scoring is opaque.")
    elif Feature.TEXT_MATCH in features:
        notes.append("Memory scores Match queries by weighted word counts.")
    if spec.highlight:
        notes.append("Highlights are evidence, not score components.")
    if spec.native:
        notes.append("Native hooks may change the request after this plan.")
    if not search.spec.rewrite:
        notes.append("Registered rewriters disabled; resolvers still run.")
    if spec.sort and all(item.field != SCORE for item in spec.sort):
        notes.append("The explicit sort does not use relevance.")
    if limits.max_page_size is not None and spec.page_size > limits.max_page_size:
        notes.append("Requested page size exceeds the backend limit.")
    if (
        limits.max_total_hits is not None
        and spec.page * spec.page_size > limits.max_total_hits
    ):
        notes.append("Requested page extends beyond the backend result window.")
    if features.get(Feature.VECTOR_HYBRID) is Support.EMULATED:
        notes.append("sift fuses text and vector rankings by reciprocal rank.")
    if minimum.needed(backend, spec):
        notes.append("sift combines separate match sets before sorting and paging.")
    # A position cursor reads ordinary numbered pages, each reranked in full.
    page = (
        replace(spec, after=None, after_sort="")
        if positions.position_of(spec.after) is not None
        else spec
    )
    reranked = (
        not hybrid.find_hybrid(spec)
        and features.get(Feature.RANKING_BOOST) is Support.EMULATED
        and rerank.reranking(backend, page)
    )
    if reranked:
        limit = min(rerank.MAX_HITS, limits.max_total_hits or rerank.MAX_HITS)
        notes.append(
            f"sift reranks all matches, up to {limit}; an exact total is required."
        )
    local = (type(backend) is MemoryBackend or reranked) and not (
        spec.native or hybrid.find_hybrid(spec)
    )
    return Explanation(
        backend.family,
        describe.plan(search.spec),
        describe.plan(spec),
        features,
        limits,
        tuple(notes),
        tuple(describe.hit(spec, hit, local) for hit in results)
        if results is not None
        else None,
    )


def explain(
    search: Search[Any], *, fields: _Fields = (), hits: bool = False
) -> Explanation:
    """Rewrite without searching, or run the search once with ``hits=True``.

    Only ``fields`` may be named and used for per-hit evidence. Words and
    other field names have anonymous labels local to this report.
    """
    return run(_explain(search, fields, hits))


async def aexplain(
    search: Search[Any], *, fields: _Fields = (), hits: bool = False
) -> Explanation:
    return await arun(_explain(search, fields, hits))


def explain_results(
    search: Search[Any], results: Results[Any], *, fields: _Fields = ()
) -> Explanation:
    """What ``explain(search, hits=True)`` reports, for the ``results`` that
    ``search`` already gave: nothing is rewritten or searched again, and a
    snapshot stays open."""
    return _report(search, results.spec, results, fields)
