"""How a search in the preview ran, for developers: the plan sift made of it
(``python_sift.explain``), read from the results it already gave."""

from dataclasses import dataclass, field
from typing import Any

from django.utils.translation import gettext as _

from django_sift.console.capabilities import engine_name
from python_sift.backends.base.features import Feature, Support
from python_sift.explain import explain_results
from python_sift.query.search import Search
from python_sift.results import Results


@dataclass(frozen=True)
class PlanRow:
    """One part of the search, as the page built it and as it ran."""

    label: str
    before: tuple[str, ...]
    after: tuple[str, ...]

    @property
    def changed(self) -> bool:
        return self.before != self.after


@dataclass(frozen=True)
class RunPlan:
    engine: str
    alias: str
    rows: list[PlanRow]
    notes: tuple[str, ...]
    by_engine: list[Feature] = field(default_factory=list)
    by_sift: list[Feature] = field(default_factory=list)


def run_plan(search: Search[Any], results: Results[Any]) -> RunPlan:
    """The plan of ``search``, which gave ``results``. It names every field:
    only for pages that may show them all (``access.PREVIEW``)."""
    index = search.index
    fields = [
        *index.public_fields().values(),
        *index.get_fields().values(),
        *(composite.bound for composite in index._objects.values()),
    ]
    found = explain_results(search, results, fields=fields)
    before, after = found.before, found.after
    rows = [
        PlanRow(_("Looks for"), (before.query,), (after.query,)),
        PlanRow(_("Filters"), before.filters, after.filters),
        PlanRow(_("Boosts"), before.boosts, after.boosts),
        PlanRow(_("Order"), before.sort, after.sort),
    ]
    support: dict[Support | None, list[Feature]] = {}
    for feature, by in found.features.items():
        support.setdefault(by, []).append(feature)
    return RunPlan(
        engine=engine_name(results.alias),
        alias=results.alias,
        rows=[row for row in rows if row.before or row.after],
        notes=found.notes,
        by_engine=support.get(Support.NATIVE, []),
        by_sift=support.get(Support.EMULATED, []),
    )
