"""Ranking rules: documents that match a condition move up or down.

    ranking_rules.rules.use(
        lambda index, language: [
            RankingRule(ProductIndex.in_stock == True, factor=5),
            RankingRule(ProductIndex.on_sale == True, factor=0.5, query="gift"),
        ]
    )

Every rule that applies to a search counts: it becomes a ``boost_if()`` of
the search, and the factors of several rules multiply. A rule is for every
search, or for what was typed and where the search is narrowed, as a
curation is (``python_sift.query.curation``).

Rules only matter where relevance decides the order. A search sorted by a
field is left as it is.

The people who write rules often can't see what an engine or an index
allows, so a rule that can't work is left out of the search and logged,
never raised: ``problem()`` says why.
"""

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from python_sift.backends.base.features import Feature
from python_sift.exceptions import (
    BackendError,
    InvalidSearch,
    SiftError,
    UnsupportedFeature,
)
from python_sift.query import cursor, localize, ranking
from python_sift.query.curation import (
    MatchType,
    narrowed_to,
    typed_words,
    words_match,
)
from python_sift.query.nodes import Node
from python_sift.query.ranking import AnyBoost, checked_condition, checked_factor
from python_sift.query.rewrite import RuleSource, resolve
from python_sift.query.search import SearchSpec
from python_sift.query.sorting import SCORE, by_score
from python_sift.text.words import words

if TYPE_CHECKING:
    from python_sift.backends.base.base import BaseBackend
    from python_sift.schema.index import Index

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RankingRule:
    condition: Node
    """The documents it moves: a filter, e.g. ``ProductIndex.in_stock == True``."""
    factor: float
    """What their score is multiplied by: above 1 moves them up, below 1 down."""
    query: str = ""
    """The words it's for; empty: every search, with or without text."""
    match: MatchType = MatchType.EXACT
    when: tuple[str, str] | None = None
    """``(field, value)``: only where the search is narrowed to that value,
    as for a curation."""

    def __post_init__(self) -> None:
        checked_condition(self.condition)
        checked_factor(self.factor)

    def applies(
        self, typed: tuple[str, ...] | None, narrowed: set[tuple[str, str]]
    ) -> bool:
        """``typed`` is None for a query that is more than plain text, which
        only rules for every search apply to."""
        if words(self.query) and (
            typed is None or not words_match(self.query, self.match, typed)
        ):
            return False
        return self.when is None or self.when in narrowed


def ranks(spec: SearchSpec) -> bool:
    """Whether relevance decides the order of ``spec``, so rules matter."""
    if not spec.ranked or (spec.sort and spec.sort[0].field != SCORE):
        return False
    # The pages before this cursor came without a score to continue from.
    return (
        spec.after is None
        or by_score(spec)
        or spec.after_sort != cursor.sort_fingerprint(spec.sort, False)
    )


def applying[R: RankingRule](
    spec: SearchSpec, rules: Iterable[R], index: type["Index"] | None = None
) -> list[R]:
    """The ``rules`` that are for this search, by what was typed and where."""
    rules = list(rules)
    if not rules or not ranks(spec):
        return []
    typed = typed_words(spec)
    narrowed = narrowed_to(spec, index) if any(r.when for r in rules) else set()
    return [rule for rule in rules if rule.applies(typed, narrowed)]


def boosts(
    index: type["Index"], spec: SearchSpec, backend: "BaseBackend", rule: RankingRule
) -> tuple[AnyBoost, ...]:
    """``rule`` as boosts of ``spec``: its fields in the search's language,
    its values normalized as the index's are. Raises when the index or the
    engine can't do it."""
    backend.require(Feature.RANKING_BOOST_IF)
    checked = index.search().boost_if(rule.condition, factor=rule.factor)
    own = SearchSpec(
        boosts=checked.spec.boosts,
        language=spec.language,
        dimension_keys=spec.dimension_keys,
    )
    own = localize.normalize(index, localize.localize(index, own))
    own = resolve(index, own, backend)
    conditions = ranking.conditions(own.boosts)
    backend.require_nodes(conditions)
    if not all(backend.can_filter(index, condition) for condition in conditions):
        raise UnsupportedFeature("this ranking rule's condition", backend=backend.alias)
    return own.boosts


def problem(
    index: type["Index"],
    backend: "BaseBackend",
    rule: RankingRule,
    spec: SearchSpec | None = None,
) -> str:
    """Why searches of ``index`` on ``backend`` leave ``rule`` out, or why
    ``spec`` does; "" when they don't."""
    try:
        boosts(index, spec or SearchSpec(), backend, rule)
    except InvalidSearch as exc:
        # A field with a value per customer group, say: each search picks one.
        return str(exc) if spec is not None else ""
    except Exception as exc:  # noqa: BLE001 - whatever is wrong with it, say so
        return _reason(exc)
    return ""


def _reason(exc: Exception) -> str:
    return str(exc) if isinstance(exc, SiftError) else f"{type(exc).__name__}: {exc}"


@dataclass(frozen=True)
class Applied[R: RankingRule]:
    """What the rules for one search come to."""

    kept: tuple[tuple[R, tuple[AnyBoost, ...]], ...] = ()
    """The rules that count, in order, with what each adds to the search."""
    left_out: tuple[tuple[R, Exception], ...] = ()

    @property
    def boosts(self) -> tuple[AnyBoost, ...]:
        return tuple(boost for _, added in self.kept for boost in added)


def apply[R: RankingRule](
    index: type["Index"], spec: SearchSpec, backend: "BaseBackend", rules: Iterable[R]
) -> Applied[R]:
    """Which of ``rules`` count for ``spec``. Engines that take a number of
    conditions per search get the first ones."""
    kept: list[tuple[R, tuple[AnyBoost, ...]]] = []
    left_out: list[tuple[R, Exception]] = []
    whole = spec
    for rule in applying(spec, rules, index):
        try:
            added = boosts(index, spec, backend, rule)
            grown = whole.lifted(*added)
            if not backend.can_boost(index, grown):
                raise UnsupportedFeature(
                    "another ranking rule in this search", backend=backend.alias
                )
        except Exception as exc:  # noqa: BLE001 - it mustn't take the search with it
            left_out.append((rule, exc))
        else:
            whole = grown
            kept.append((rule, added))
    return Applied(tuple(kept), tuple(left_out))


def as_run(index: type["Index"], spec: SearchSpec) -> SearchSpec:
    """``spec`` as rules meet it when the search runs, to ``apply()`` them
    without running it."""
    spec = replace(spec, boosts=ranking.resolve_input(spec.boosts, spec.query))
    return localize.normalize(index, localize.localize(index, spec))


MAX_REASON = 200
QUOTED = re.compile(r"[\"'`\[\]{}<]")
"""Where an engine begins to repeat what it was asked."""

_logged: set[tuple[str, str, str, str]] = set()
"""What was logged already: a rule is met again on every search."""


def loggable(index: type["Index"], reason: object) -> str:
    """``reason`` for a log. sift's own messages say what's wrong with a
    rule. An engine's can repeat the search, and so what a visitor typed:
    of those, the first line up to where it quotes anything but a field."""
    if isinstance(reason, str) or (
        isinstance(reason, SiftError) and not isinstance(reason, BackendError)
    ):
        return str(reason)
    line = str(reason).partition("\n")[0]
    end = 0
    while found := QUOTED.search(line, end):
        named = re.compile(r"[\w.]+").match(line, found.end())
        if named is None or named.group() not in index.get_fields():
            line = f"{line[: found.start()]}…"
            break
        end = named.end() + 1
    return f"{type(reason).__name__}: {line[:MAX_REASON]}"


def log_left_out(
    index: type["Index"], where: str, reason: object, rule: object = None
) -> None:
    """Say once why searches of ``index`` leave a rule out: once for each
    ``rule`` and kind of error, whatever was searched. ``where`` is the
    backend, or what else refused it."""
    kind = reason if isinstance(reason, str) else type(reason).__name__
    key = (index._meta.name, where, kind, repr(rule))
    if key in _logged:
        return
    if len(_logged) >= 1000:
        _logged.clear()
    _logged.add(key)
    logger.warning(
        "Searches of %s leave a ranking rule out (%s): %s",
        index._meta.name,
        where,
        loggable(index, reason),
    )


class RankingRules(RuleSource[Iterable[RankingRule]]):
    """The ranking rules' source. Unlike other rules, whether one works
    depends on the backend, so each is checked before it's added."""

    def __init__(self, *, order: int) -> None:
        super().__init__((), lambda index, spec, rules: spec, order=order)

    def applied(
        self, index: type["Index"], spec: SearchSpec, backend: "BaseBackend"
    ) -> Applied[RankingRule]:
        if self.source is None or not ranks(spec):
            return Applied()
        try:
            found = tuple(self.source(index, localize.search_language(index, spec)))
        except Exception as exc:  # noqa: BLE001 - results in another order beat none
            log_left_out(index, "every rule", exc)
            return Applied()
        return apply(index, spec, backend, found)

    def __call__(
        self, index: type["Index"], spec: SearchSpec, backend: "BaseBackend"
    ) -> SearchSpec:
        applied = self.applied(index, spec, backend)
        for rule, reason in applied.left_out:
            log_left_out(index, backend.alias, reason, rule)
        added = applied.boosts
        return spec.lifted(*added) if added else spec


rules = RankingRules(order=1)
"""Ranking rules for every search, without Django:
``ranking_rules.rules.use(lambda index, language: [RankingRule(...)])``."""
