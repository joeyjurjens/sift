"""Searches never fail because of the boosts sift added to them.

Ranking rules and popularity (``SearchSpec.lifts``) come from people who don't
see what an engine takes, and reach searches whose visitors never asked for
them. Most of what can't work is left out beforehand (``can_boost()``). When
the engine still refuses the search, it runs again without the rules, without
popularity or without both, and searches like it do so at once for a minute.

Rules also start and end between two pages of one visitor: ``resumed()``.
"""

import logging
import time
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from python_sift.backends.base.steps import Steps
from python_sift.exceptions import BackendError
from python_sift.query import cursor, positions, ranking
from python_sift.query.nodes import DocumentIds, Everything
from python_sift.query.ranking import AnyBoost, ConditionalBoost
from python_sift.query.sorting import by_score

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import SearchSpec
    from python_sift.results import Results
    from python_sift.schema.index import Index

logger = logging.getLogger(__name__)

REMEMBERED = 60.0
"""Seconds that searches leave out what the engine refused in one like them."""
MOST_REMEMBERED = 500
EQUAL = ConditionalBoost(DocumentIds(()), 1.0)
"""Scores every match 1 where nothing else does: it's met by no document."""


class Unfinished(BackendError):
    """The engine was too busy, ran out of time or answered in part. Asking
    again would only add to its load."""


def overloaded(status: int) -> bool:
    """Whether an HTTP status is about the engine's state, not the request."""
    return status in (408, 429) or status >= 500


@dataclass
class Memory:
    """What one backend refused lately, in this process."""

    kept: dict[Any, tuple[float, tuple[AnyBoost, ...]]] = field(default_factory=dict)
    said: set[tuple[str, ...]] = field(default_factory=set)

    def recall(self, key: Any) -> tuple[AnyBoost, ...] | None:
        """The lifts that worked, if some were refused in a search like it."""
        until, kept = self.kept.get(key, (0.0, ()))
        return kept if time.monotonic() < until else None

    def remember(self, key: Any, kept: tuple[AnyBoost, ...]) -> None:
        if len(self.kept) >= MOST_REMEMBERED:
            self.kept.clear()
        self.kept[key] = (time.monotonic() + REMEMBERED, kept)

    def say(
        self,
        index: type["Index"],
        alias: str,
        what: str,
        left_out: tuple[AnyBoost, ...],
        why: Exception,
    ) -> None:
        """Log once that these lifts are refused, whatever was searched: it
        comes back with every such search."""
        from python_sift.query.ranking_rules import loggable

        key = (index._meta.name, repr(left_out), type(why).__name__)
        if key in self.said:
            return
        if len(self.said) >= MOST_REMEMBERED:
            self.said.clear()
        self.said.add(key)
        logger.warning(
            "Searches of %s on %s are ranked without %s, which it refused: %s",
            index._meta.name,
            alias,
            what,
            loggable(index, why),
        )


def _own(spec: "SearchSpec") -> tuple[AnyBoost, ...]:
    return spec.boosts[: max(0, len(spec.boosts) - len(spec.lifts))]


def _alike(index: type["Index"], spec: "SearchSpec") -> Any:
    """What makes an engine refuse a search for its lifts: these themselves,
    and the kind of search it is, not what it looks for or which page."""
    nodes = spec.query.walk() if spec.query is not None else ()
    kinds = tuple((type(node).__name__, getattr(node, "k", None)) for node in nodes)
    boosts = repr((spec.lifts, _own(spec)))
    return index._meta.name, boosts, kinds, spec.sort, spec.collapse


def _fewer(lifts: tuple[AnyBoost, ...]) -> Iterator[tuple[str, tuple[AnyBoost, ...]]]:
    """What to leave out, one kind at a time, and the lifts left."""
    rules, popularity = ranking.by_condition(lifts), ranking.by_value(lifts)
    if rules and popularity:
        yield "ranking rules", popularity
        yield "popularity", rules
        yield "ranking rules and popularity", ()
    else:
        yield ("ranking rules" if rules else "popularity"), ()


def search[I: "Index"](
    backend: "BaseBackend", index: type[I], spec: "SearchSpec"
) -> Steps["Results[I]"]:
    """``spec`` with the lifts the engine takes: the whole search each time,
    so that its parts and pages share one order. The searches it's made of
    have no lifts to leave out themselves."""

    def ranked(lifts: tuple[AnyBoost, ...]) -> Steps["Results[I]"]:
        one = replace(spec, boosts=(*_own(spec), *lifts), lifts=lifts)
        one = resumed(backend, one)
        found = yield from backend._whole_search(index, replace(one, lifts=()))
        return replace(found, spec=replace(found.spec, lifts=one.lifts))

    key = _alike(index, spec)
    known = backend.lift_memory.recall(key)
    try:
        return (yield from ranked(spec.lifts if known is None else known))
    except Exception as error:
        if known is not None or not backend.refused(error):
            raise
        refusal = error
    for what, kept in _fewer(spec.lifts):
        try:
            found = yield from ranked(kept)
        except Exception as error:
            # Without any lifts, what fails is the search itself.
            if not kept or not backend.refused(error):
                raise
            continue
        backend.lift_memory.remember(key, kept)
        left_out = tuple(lift for lift in spec.lifts if lift not in kept)
        backend.lift_memory.say(index, backend.alias, what, left_out, refusal)
        return found
    raise refusal


def resumed(backend: "BaseBackend", spec: "SearchSpec") -> "SearchSpec":
    """``spec`` in a form that can continue after its cursor. A search without
    text has scores to continue from only while a rule, a curation or
    popularity gives it some, and any of these can start or end between two
    pages. The visitor asking for the next one did nothing wrong.

    Once they end, every match scores 1 from there on. Those that start are
    left to the next visitor, and so is a document pinned above the cursor.
    """
    if spec.after is None:
        return spec
    pins, query = ranking.without_pins(spec.query)
    if (
        pins
        and positions.position_of(spec.after) is None
        and positions.needed(backend, spec)
    ):
        spec = replace(spec, query=query)
    scored = by_score(spec)
    if spec.after_sort != cursor.sort_fingerprint(spec.sort, not scored):
        return spec
    if not scored:
        return spec.lifted(EQUAL)
    if pins and isinstance(query, Everything):
        query = None
    before = replace(spec, query=query, boosts=_own(spec), lifts=())
    return spec if by_score(before) else before
