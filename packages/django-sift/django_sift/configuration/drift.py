"""Where the admin's configuration and the documents in the engines drift apart.

Two kinds: the code changing under the admin's settings (``notices()``),
and settings changed since an index's documents were built
(``pending_changes()``), which a rebuild applies.
"""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from django.utils import timezone

from django_sift import configuration
from django_sift.configuration import ranking_rules
from django_sift.models import AppliedSchema, FieldConfig, RankingRule
from python_sift import configuration as sift_configuration
from python_sift.schema.index import Index

OVERRIDABLE = (
    "searchable",
    "filterable",
    "facetable",
    "sortable",
    "boost",
    "language",
    "label",
)


@dataclass(frozen=True)
class Change:
    """A field's change a rebuild would apply: the field ``added`` or
    ``removed``, or the signature keys (``schema_signature()``) that
    ``changed``. Pages name it in their own words; ``str()`` is for logs."""

    field: str
    kind: str
    settings: tuple[str, ...] = ()

    def __str__(self) -> str:
        if self.kind == "changed":
            return f"{self.field}: {', '.join(self.settings)} changed"
        return f"{self.field}: {self.kind}"


@dataclass(frozen=True)
class Notice:
    """Something about an index's configuration that needs a look."""

    kind: str
    """``removed`` (setting for a field the code no longer has), ``changed``
    (the code changed under an override), ``broken`` (an added field that no
    longer fits), or ``rule`` (a ranking rule that does nothing)."""
    subject: str
    message: str


def notices(index: type[Index]) -> list[Notice]:
    """Where the admin's configuration and the code have drifted apart."""
    found = []
    rows = list(
        FieldConfig.objects.filter(index_name=index._meta.name).select_related(
            "analyzer"
        )
    )
    for row in rows:
        if row.origin != FieldConfig.Origin.CODE:
            continue
        declared = index._fields.get(row.name)
        if declared is None:
            found.append(
                Notice(
                    "removed",
                    row.name,
                    "The code no longer has this field; its settings do nothing.",
                )
            )
            continue
        now = configuration.code_defaults(declared)
        for setting in OVERRIDABLE:
            mine = getattr(row, setting)
            if mine in (None, ""):
                continue  # not overridden: the code's new value applies
            before = (row.code_defaults or {}).get(setting)
            if setting in (row.code_defaults or {}) and before != now[setting]:
                found.append(
                    Notice(
                        "changed",
                        row.name,
                        f"The code changed {setting} from {before!r} to "
                        f"{now[setting]!r}; this setting still says {mine!r}.",
                    )
                )
    added = [
        row for row in rows if row.origin != FieldConfig.Origin.CODE and row.enabled
    ]
    attributes = {row.name for row in added if not row.variant_of}
    for row in added:
        problem = configuration.added_problem(
            index, configuration.added_field(row), attributes
        )
        if problem:
            found.append(
                Notice("broken", row.name, f"Left out of the index: {problem}.")
            )
    rules = list(RankingRule.objects.filter(index_name=index._meta.name, enabled=True))
    unbuilt = ranking_rules.unbuilt_fields(index) if rules else frozenset()
    for rule in rules:
        ended = rule.active_until and rule.active_until <= timezone.now()
        problem = "" if ended else ranking_rules.problem(index, rule, unbuilt)
        if problem:
            found.append(Notice("rule", rule.described, problem))
    return found


def record_applied(index: type[Index], alias: str, *, first_only: bool = False) -> None:
    """Remember the configuration documents on ``alias`` were just built with.

    ``first_only`` (after a setup, which doesn't rebuild documents) records
    a starting point only where nothing was recorded yet.
    """
    if first_only:
        AppliedSchema.objects.get_or_create(
            index_name=index._meta.name,
            backend=alias,
            defaults={"signature": sift_configuration.schema_signature(index)},
        )
        return
    AppliedSchema.objects.update_or_create(
        index_name=index._meta.name,
        backend=alias,
        defaults={"signature": sift_configuration.schema_signature(index)},
    )


def applied_signatures(
    index_names: Collection[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """What the documents of each (index, backend) were built with, for
    many indexes in one query."""
    return {
        (row.index_name, row.backend): row.signature
        for row in AppliedSchema.objects.filter(index_name__in=index_names)
    }


def pending_by_backend(
    index: type[Index],
    applied: Mapping[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, list[Change]]:
    """``pending_changes()`` for each of the index's backends, from
    ``applied_signatures()`` when given (a page about many indexes reads
    them all at once), else in one query."""
    name = index._meta.name
    if applied is None:
        applied = applied_signatures([name])
    now: dict[str, Any] | None = None
    found = {}
    for alias in index._meta.backends:
        before = applied.get((name, alias))
        if before is None:
            found[alias] = []
            continue
        if now is None:
            now = sift_configuration.schema_signature(index)
        found[alias] = _differences(before, now)
    return found


def not_stored(changes: Iterable[Change], *flags: str) -> frozenset[str]:
    """Of the changes a rebuild would apply, the fields that documents don't
    have as a search needs them: added, of another type, or with one of
    ``flags`` turned on or off."""
    needed = {"type", "many", *flags}
    return frozenset(
        change.field
        for change in changes
        if change.kind == "added" or needed & set(change.settings)
    )


def pending_changes(index: type[Index], alias: str) -> list[Change]:
    """How the configuration differs from what ``alias``'s documents were
    built with: what a rebuild would apply. Empty when they match, or when
    nothing was recorded yet."""
    name = index._meta.name
    before = applied_signatures([name]).get((name, alias))
    if before is None:
        return []
    return _differences(before, sift_configuration.schema_signature(index))


def _differences(before: dict[str, Any], now: dict[str, Any]) -> list[Change]:
    changes = [Change(name, "added") for name in now if name not in before]
    changes += [Change(name, "removed") for name in before if name not in now]
    for name in now:
        if name not in before:
            continue
        # Key by key: a key newer than the stored signature (missing there,
        # None now) is no change, so new signature keys need no rebuild.
        keys = {*before[name], *now[name]}
        changed = sorted(
            key for key in keys if before[name].get(key) != now[name].get(key)
        )
        if changed:
            changes.append(Change(name, "changed", tuple(changed)))
    return changes
