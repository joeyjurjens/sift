"""The admin's ranking rules (``models.RankingRule``) as searches use them
(``python_sift.query.ranking_rules``).

A row keeps its conditions as plain data: a field, how it's compared, and
the values. They're checked against the index when saved and again on every
search, because fields change: a rule whose field is gone, or isn't built
yet, is left out and logged rather than failing a visitor's search. The
console says which and why (``problem()``).

Days are resolved when searching ("in the last 30 days"), to whole days:
the same search then keeps its place in the result cache until midnight.
"""

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from django.db import models
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from django_sift import clock
from django_sift.configuration.schedules import Scheduled
from python_sift.exceptions import SiftError
from python_sift.query import ranking_rules as core
from python_sift.query.curation import MatchType, declared_name
from python_sift.query.evaluate import PredicateCompiler
from python_sift.query.nodes import And, Node, Within
from python_sift.query.ranking import by_condition

if TYPE_CHECKING:
    from django_sift.models import RankingRule
    from python_sift.query.search import Search
    from python_sift.schema.fields import Field
    from python_sift.schema.index import Index

MAX_CONDITIONS = 5
MAX_VALUES = 50
MAX_DAYS = 3650
FIRST_YEAR, LAST_YEAR = 1900, 2200
"""The years a rule can be about. Near the ends of the calendar, the day
after a date or its start in another time zone doesn't exist."""


class Operator(StrEnum):
    IS = "is"
    IS_NOT = "is_not"
    AT_LEAST = "at_least"
    AT_MOST = "at_most"
    BETWEEN = "between"
    LAST_DAYS = "last_days"
    BEFORE = "before"
    AFTER = "after"
    EXISTS = "exists"


OPERATOR_LABELS = {
    Operator.IS: gettext_lazy("is"),
    Operator.IS_NOT: gettext_lazy("is not"),
    Operator.AT_LEAST: gettext_lazy("is at least"),
    Operator.AT_MOST: gettext_lazy("is at most"),
    Operator.BETWEEN: gettext_lazy("is between"),
    Operator.LAST_DAYS: gettext_lazy("is in the last"),
    Operator.BEFORE: gettext_lazy("is before"),
    Operator.AFTER: gettext_lazy("is after"),
    Operator.EXISTS: gettext_lazy("has a value"),
}


class Kind(StrEnum):
    """What a field holds, as far as comparing it goes."""

    CHOICE = "choice"
    YES_NO = "yes_no"
    NUMBER = "number"
    DATE = "date"


KINDS = {
    "keyword": Kind.CHOICE,
    "boolean": Kind.YES_NO,
    "integer": Kind.NUMBER,
    "float": Kind.NUMBER,
    "decimal": Kind.NUMBER,
    "date": Kind.DATE,
    "datetime": Kind.DATE,
}
"""Each field type a rule can look at."""

OPERATORS = {
    Kind.CHOICE: (Operator.IS, Operator.IS_NOT, Operator.EXISTS),
    Kind.YES_NO: (Operator.IS,),
    Kind.NUMBER: (
        Operator.AT_LEAST,
        Operator.AT_MOST,
        Operator.BETWEEN,
        Operator.EXISTS,
    ),
    Kind.DATE: (
        Operator.LAST_DAYS,
        Operator.BEFORE,
        Operator.AFTER,
        Operator.EXISTS,
    ),
}


class Effect(models.TextChoices):
    """How far a rule moves items, for people who don't think in factors."""

    MUCH_HIGHER = "much_higher", gettext_lazy("Much higher")
    HIGHER = "higher", gettext_lazy("Higher")
    LOWER = "lower", gettext_lazy("Lower")
    MUCH_LOWER = "much_lower", gettext_lazy("Much lower")

    @property
    def factor(self) -> float:
        return FACTORS[self]


FACTORS = {
    Effect.MUCH_HIGHER: 5.0,
    Effect.HIGHER: 2.0,
    Effect.LOWER: 0.5,
    Effect.MUCH_LOWER: 0.2,
}


def effect_of(factor: float) -> Effect | None:
    """The plain choice ``factor`` is, or None for one typed exactly."""
    return next((effect for effect, own in FACTORS.items() if own == factor), None)


def effect_label(factor: float) -> str:
    """``Higher``, or ``Higher (×3)`` for a factor of its own."""
    effect = effect_of(factor)
    if effect is not None:
        return str(effect.label)
    direction = Effect.HIGHER if factor > 1 else Effect.LOWER
    return f"{direction.label} (×{factor:g})"


class ConditionError(ValueError):
    """A condition that doesn't fit the index, said so it can be fixed."""


@dataclass(frozen=True)
class Condition:
    """One condition with its values as Python values."""

    field: str
    op: Operator
    values: tuple[Any, ...] = ()


def usable_fields(index: type["Index"]) -> dict[str, "Field[Any]"]:
    """The fields a condition can look at, by the name code gives them."""
    return {
        name: declared
        for name, declared in index.public_fields().items()
        if declared.filterable
        and declared.element.type_name in KINDS
        and not declared.object_language
    }


def kind_of(declared: "Field[Any]") -> Kind:
    return KINDS[declared.element.type_name]


def _texts(raw: Any) -> list[str]:
    values = raw if isinstance(raw, list | tuple) else [raw]
    texts = ("" if value is None else str(value).strip() for value in values)
    return list(dict.fromkeys(text for text in texts if text))


GROUPED = re.compile(r"([+-]?)([1-9]\d{0,2})((?:[.,]\d{3})+)")
"""A number that may have thousands separators: "1,000", "12.500"."""


def in_full(number: str) -> str:
    """A fraction with three decimals written with four: ``_number()`` takes
    "1.125" for a thousand and some, perhaps."""
    grouped = GROUPED.fullmatch(number)
    return f"{number}0" if grouped and number.count(".") == 1 else number


def _number(declared: "Field[Any]", given: Any) -> Any:
    text = str(given).strip()
    grouped = GROUPED.fullmatch(text) if isinstance(given, str) else None
    if grouped is not None:
        _refuse_grouped(declared, text, *grouped.groups())
    try:
        return declared.element.parse(text.replace(",", "."))
    except ValueError:
        raise ConditionError(
            _("“%(value)s” isn't a number that “%(field)s” can have.")
            % {"value": text, "field": declared.display_label}
        ) from None


def _refuse_grouped(
    declared: "Field[Any]", text: str, sign: str, first: str, rest: str
) -> None:
    """A thousand to one person is one with three decimals to another."""
    said = {"typed": text, "whole": f"{sign}{first}{re.sub('[.,]', '', rest)}"}
    if len(rest) > 4 or declared.element.type_name == "integer":
        raise ConditionError(
            _("“%(typed)s”: Write %(whole)s without separators.") % said
        )
    said["fraction"] = in_full(f"{sign}{first}.{rest[1:]}")
    raise ConditionError(
        _(
            "“%(typed)s” can be read in two ways. Write %(whole)s without "
            "separators, or %(fraction)s for a fraction."
        )
        % said
    )


def checked_day(day: dt.date) -> dt.date:
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise ConditionError(
            _("Give a date between %(first)d and %(last)d.")
            % {"first": FIRST_YEAR, "last": LAST_YEAR}
        )
    return day


def _day(text: str) -> dt.date:
    try:
        day = dt.date.fromisoformat(text)
    except ValueError:
        raise ConditionError(_("“%(value)s” isn't a date.") % {"value": text}) from None
    return checked_day(day)


def _values(declared: "Field[Any]", op: Operator, raw: Any) -> tuple[Any, ...]:
    kind = kind_of(declared)
    label = {"field": declared.display_label}
    if op is Operator.EXISTS:
        return ()
    if op is Operator.BETWEEN:
        # Both kept, equal or not: "between 5 and 5" is exactly 5.
        ends = raw if isinstance(raw, list) else []
        if len(ends) != 2 or not all(_texts([end]) for end in ends):
            raise ConditionError(
                _("Give both the lowest and the highest “%(field)s”.") % label
            )
        low, high = (_number(declared, end) for end in ends)
        if low > high:
            raise ConditionError(
                _("The lowest “%(field)s” comes first, then the highest.") % label
            )
        return (low, high)
    texts = _texts(raw)
    if not texts:
        raise ConditionError(_("Give a value for “%(field)s”.") % label)
    if kind is Kind.YES_NO:
        return (texts[0].lower() in ("yes", "true"),)
    if kind is Kind.CHOICE:
        if len(texts) > MAX_VALUES:
            raise ConditionError(
                _("At most %(limit)d values of “%(field)s”.")
                % {**label, "limit": MAX_VALUES}
            )
        return tuple(texts)
    if kind is Kind.NUMBER:
        return (_number(declared, next(value for value in raw if _texts([value]))),)
    if op is not Operator.LAST_DAYS:
        return (_day(texts[0]),)
    if (
        not texts[0].isdecimal()
        or len(texts[0]) > len(str(MAX_DAYS))
        or not 1 <= int(texts[0]) <= MAX_DAYS
    ):
        raise ConditionError(
            _("Give a number of days from 1 to %(limit)d.") % {"limit": MAX_DAYS}
        )
    return (int(texts[0]),)


def parse(index: type["Index"], raw: Any) -> Condition:
    """The condition ``raw`` (``{"field": …, "op": …, "values": […]}``) is on
    ``index`` as it is now; ``ConditionError`` when it doesn't fit."""
    if not isinstance(raw, dict) or not raw.get("field"):
        raise ConditionError(_("Pick a field."))
    name = str(raw["field"])
    declared = usable_fields(index).get(name)
    if declared is None:
        known = index.public_fields().get(name)
        if known is None:
            raise ConditionError(
                _("This search index has no field “%(field)s” any more.")
                % {"field": name}
            )
        raise ConditionError(
            _("“%(field)s” can't be used: visitors can't narrow results by it.")
            % {"field": known.display_label}
        )
    op = str(raw.get("op", ""))
    if op not in OPERATORS[kind_of(declared)]:
        raise ConditionError(
            _("Say how to compare “%(field)s”.") % {"field": declared.display_label}
        )
    values = raw.get("values")
    return Condition(
        name,
        Operator(op),
        _values(declared, Operator(op), values if isinstance(values, list) else []),
    )


def _kept(value: Any, declared: "Field[Any]") -> Any:
    decimal = kind_of(declared) is Kind.NUMBER and isinstance(value, str)
    return in_full(value) if decimal else value


def as_json(index: type["Index"], condition: Condition) -> dict[str, Any]:
    """The condition as rows keep it."""
    declared = usable_fields(index)[condition.field].element
    dated = kind_of(declared) is Kind.DATE
    return {
        "field": condition.field,
        "op": condition.op.value,
        "values": [
            (value.isoformat() if isinstance(value, dt.date) else value)
            if dated
            else _kept(declared.to_json(value), declared)
            for value in condition.values
        ],
    }


def parse_all(index: type["Index"], raw: Any) -> list[Condition]:
    if not isinstance(raw, list) or not raw:
        raise ConditionError(_("Say which items it moves: add a condition."))
    if len(raw) > MAX_CONDITIONS:
        raise ConditionError(
            _("At most %(limit)d conditions.") % {"limit": MAX_CONDITIONS}
        )
    return [parse(index, item) for item in raw]


def _bound(declared: "Field[Any]", day: dt.date) -> dt.date:
    """The start of ``day``, as the field's values compare with it."""
    if declared.element.type_name == "date":
        return day
    return clock.start_of(day)


def _node(declared: Any, condition: Condition, today: dt.date) -> Node:
    values = condition.values
    one_day = dt.timedelta(days=1)
    match condition.op:
        case Operator.IS:
            return (
                declared == values[0] if len(values) == 1 else declared.any_of(values)
            )
        case Operator.IS_NOT:
            return ~(
                declared == values[0] if len(values) == 1 else declared.any_of(values)
            )
        case Operator.AT_LEAST:
            return declared >= values[0]
        case Operator.AT_MOST:
            return declared <= values[0]
        case Operator.BETWEEN:
            return declared.range(*values)
        case Operator.LAST_DAYS:
            since = _bound(declared, today - values[0] * one_day)
            return (declared >= since) & (declared < _bound(declared, today + one_day))
        case Operator.BEFORE:
            return declared < _bound(declared, values[0])
        case Operator.AFTER:
            return declared >= _bound(declared, values[0] + one_day)
        case Operator.EXISTS:
            return declared.exists()


def _all(nodes: Sequence[Node]) -> Node:
    return nodes[0] if len(nodes) == 1 else And(tuple(nodes))


def as_node(
    index: type["Index"], conditions: Iterable[Condition], today: dt.date
) -> Node:
    """The items every condition is true of. Several conditions on one
    nested field hold for the same element: a red variant in size M."""
    fields = usable_fields(index)
    nested = index.nested_fields()
    nodes: list[Node] = []
    elements: dict[str, list[Node]] = defaultdict(list)
    for condition in conditions:
        node = _node(fields[condition.field], condition, today)
        path = condition.field.partition(".")[0]
        (elements[path] if path in nested else nodes).append(node)
    for path, parts in elements.items():
        nodes.append(parts[0] if len(parts) == 1 else Within(path, And(tuple(parts))))
    return _all(nodes)


@dataclass(frozen=True)
class SavedRule(core.RankingRule):
    """A core rule that remembers the row it came from."""

    pk: int | None = None
    conditions: tuple[Any, ...] = ()


@dataclass
class ScheduledRankingRule(Scheduled):
    """A row as loaded, made into a rule for the day it's searched."""

    conditions: tuple[Any, ...]
    factor: float
    query: str = ""
    match: str = MatchType.EXACT
    when: tuple[str, str] | None = None
    pk: int | None = None

    @classmethod
    def of(cls, row: "RankingRule") -> "ScheduledRankingRule":
        return cls(
            tuple(listed(row.conditions)),
            row.factor,
            row.query,
            row.match_type,
            (row.when_field, row.when_value) if row.when_field else None,
            row.pk,
            active_from=row.active_from,
            active_until=row.active_until,
        )

    def rule(self, index: type["Index"]) -> SavedRule:
        """Raises ``ConditionError``, and nothing else, when it can't be."""
        try:
            parsed = parse_all(index, list(self.conditions))
            return SavedRule(
                as_node(index, parsed, clock.today()),
                self.factor,
                self.query,
                MatchType(self.match),
                self.when,
                self.pk,
                self.conditions,
            )
        except ConditionError:
            raise
        except Exception as exc:
            # Rows outlive the checks they were saved with, and a rule nobody
            # can read mustn't fail a search or the page that mends it.
            raise ConditionError(
                _("Its conditions don't fit this search index any more.")
            ) from exc


def unbuilt_fields(
    index: type["Index"],
    applied: Mapping[tuple[str, str], dict[str, Any]] | None = None,
) -> frozenset[str]:
    """Fields an engine can't filter by until a rebuild: added, or made
    something visitors can narrow by, since the items were stored. Takes a
    query, unless ``applied`` holds ``drift.applied_signatures()``."""
    from django_sift.configuration import drift

    return frozenset(
        declared_name(index, name)
        for changes in drift.pending_by_backend(index, applied).values()
        for name in drift.not_stored(changes, "filterable")
    )


def moves(search: "Search[Any]", rule: core.RankingRule) -> Callable[[Any], bool]:
    """Whether ``rule`` moves a result of ``search``, by its stored data. A
    result it can't be compared with isn't moved, as far as anyone can say."""
    index, backend = search.stored_index(), search.get_backend()
    compiler = PredicateCompiler()
    tests = [
        compiler.compile(boost.condition)
        for boost in by_condition(core.boosts(index, search.spec, backend, rule))
    ]

    def moved(data: Any) -> bool:
        try:
            return all(test(data) for test in tests)
        except Exception:  # noqa: BLE001 - the results are shown all the same
            return False

    return moved


def listed(conditions: Any) -> list[Any] | tuple[Any, ...]:
    """What a row keeps as its conditions, which can be any JSON."""
    return conditions if isinstance(conditions, list | tuple) else ()


def fields_of(conditions: Any) -> set[str]:
    return {
        str(item.get("field", ""))
        for item in listed(conditions)
        if isinstance(item, dict)
    }


def usable(
    index: type["Index"],
    scheduled: Iterable[ScheduledRankingRule],
    unbuilt: frozenset[str],
) -> list[SavedRule]:
    """The rules that fit ``index`` as it is; the others are logged."""
    found = []
    for item in scheduled:
        if waiting := unbuilt & fields_of(item.conditions):
            reason = f"{', '.join(sorted(waiting))}: waits for a rebuild"
            core.log_left_out(index, "every backend", reason, item.pk)
            continue
        try:
            found.append(item.rule(index))
        except ConditionError as exc:
            core.log_left_out(index, "every backend", str(exc), item.pk)
    return found


def problem(
    index: type["Index"], row: "RankingRule", unbuilt: frozenset[str] | None = None
) -> str:
    """Why searches of ``index`` leave the rule out, for whoever saved it;
    "" when none of its backends does, or only some do. ``unbuilt`` are the
    index's ``unbuilt_fields()``, for a page about many rules."""
    from python_sift.backends.base.handler import backends

    try:
        rule = ScheduledRankingRule.of(row).rule(index)
    except ConditionError as exc:
        return str(exc)
    if row.when_field and row.when_field not in usable_fields(index):
        return _("Visitors can't narrow results by “%(field)s” any more.") % {
            "field": field_label(index, row.when_field)
        }
    if unbuilt is None:
        unbuilt = unbuilt_fields(index)
    if waiting := unbuilt & fields_of(row.conditions):
        return _(
            "It starts once the search index is rebuilt: “%(field)s” isn't stored "
            "for narrowing yet."
        ) % {"field": field_label(index, min(waiting))}
    for alias in index._meta.backends:
        try:
            if not core.problem(index, backends[alias], rule):
                return ""
        except SiftError:
            continue  # a backend that can't be made can't search either
    return _("The search engine can't move results by this.")


def field_label(index: type["Index"] | None, name: str) -> str:
    declared = index.public_fields().get(name) if index is not None else None
    return declared.display_label if declared is not None else name


def _listed(values: Iterable[Any], join: str) -> str:
    items = [str(value) for value in values]
    if len(items) < 2:
        return "".join(items)
    return f"{', '.join(items[:-1])} {join} {items[-1]}"


def _shown_day(value: Any) -> str:
    try:
        return date_format(dt.date.fromisoformat(str(value)), "DATE_FORMAT")
    except ValueError:
        return str(value)


def _spoken(op: str, values: list[Any]) -> str:
    """How one condition reads after its field's name."""
    first = values[0] if values else ""
    if values and isinstance(first, bool):
        return _("is yes") if first else _("is no")
    said: dict[str, Callable[[], str]] = {
        Operator.IS: lambda: _("is %(values)s") % {"values": _listed(values, _("or"))},
        Operator.IS_NOT: lambda: (
            _("is not %(values)s") % {"values": _listed(values, _("or"))}
        ),
        Operator.AT_LEAST: lambda: _("is at least %(value)s") % {"value": first},
        Operator.AT_MOST: lambda: _("is at most %(value)s") % {"value": first},
        Operator.BETWEEN: lambda: (
            _("is between %(low)s and %(high)s") % {"low": first, "high": values[-1]}
        ),
        Operator.LAST_DAYS: lambda: _("is in the last %(days)s days") % {"days": first},
        Operator.BEFORE: lambda: _("is before %(day)s") % {"day": _shown_day(first)},
        Operator.AFTER: lambda: _("is after %(day)s") % {"day": _shown_day(first)},
        Operator.EXISTS: lambda: _("has a value"),
    }
    return said[op]() if op in said else ""


def in_words(index: type["Index"] | None, conditions: Any) -> str:
    """The conditions as a sentence reads them: "In stock is yes and Brand
    is Acme or Own". Also for ones that no longer fit the index."""
    parts = []
    for item in listed(conditions):
        if not isinstance(item, dict):
            continue
        values = item.get("values")
        spoken = _spoken(
            str(item.get("op", "")), values if isinstance(values, list) else []
        )
        parts.append(f"{field_label(index, str(item.get('field', '')))} {spoken}")
    return f" {_('and')} ".join(part.strip() for part in parts)
