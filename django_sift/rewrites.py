"""Synonyms and curations managed in the admin, applied to every search.

Rows are loaded once per process and kept until they change. Saving or
deleting one bumps a version key in Django's cache, so other processes reload
within ``CHECK_INTERVAL`` seconds; the process that saved reloads at once.
"""

import threading
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from django_sift.core.query import curation
from django_sift.core.query.synonyms import InvalidRule, Synonyms, expand, parse

if TYPE_CHECKING:
    from django_sift.core.index import Index
    from django_sift.core.query.search import SearchSpec

VERSION_KEY = "sift:rewrites:version"
CHECK_INTERVAL = 1.0
ALL_INDEXES = ""


@dataclass
class ScheduledCuration:
    rule: curation.Curation
    active_from: Any = None
    active_until: Any = None

    def active(self, now: Any) -> bool:
        return (self.active_from is None or self.active_from <= now) and (
            self.active_until is None or now < self.active_until
        )


@dataclass
class Rules:
    synonyms: dict[str, Synonyms] = field(default_factory=dict)
    curations: dict[str, list[ScheduledCuration]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.synonyms or self.curations)


class Loader:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rules: Rules | None = None
        self._version: Any = None
        self._checked_at = 0.0

    def invalidate(self) -> None:
        cache.set(VERSION_KEY, time.time_ns(), None)
        self._rules = None

    def rules(self) -> Rules:
        now = time.monotonic()
        if self._rules is not None and now - self._checked_at < CHECK_INTERVAL:
            return self._rules
        version = cache.get(VERSION_KEY)
        with self._lock:
            if self._rules is None or version != self._version:
                self._rules = load()
                self._version = version
            self._checked_at = now
            return self._rules


def load() -> Rules:
    from django_sift.models import Curation, SynonymRule

    rules_by_index: dict[str, list[str]] = defaultdict(list)
    for index_name, rule in SynonymRule.objects.filter(enabled=True).values_list(
        "index_name", "rule"
    ):
        rules_by_index[index_name].append(rule)
    synonyms = {}
    for index_name, rules in rules_by_index.items():
        valid = []
        for rule in rules:
            try:
                parse([rule])
            except InvalidRule:
                continue  # the admin rejects these; skip any written another way
            valid.append(rule)
        synonyms[index_name] = parse(valid)

    curations: dict[str, list[ScheduledCuration]] = defaultdict(list)
    for row in Curation.objects.filter(enabled=True):
        curations[row.index_name].append(
            ScheduledCuration(
                curation.Curation(
                    row.query,
                    curation.MatchType(row.match_type),
                    row.pinned,
                    row.hidden,
                ),
                row.active_from,
                row.active_until,
            )
        )
    return Rules(synonyms, dict(curations))


loader = Loader()


def synonyms_for(rules: Rules, index_name: str) -> Synonyms:
    shared = rules.synonyms.get(ALL_INDEXES)
    own = rules.synonyms.get(index_name)
    if shared and own:
        merged = {**shared.mapping}
        for term, targets in own.mapping.items():
            merged[term] = tuple(dict.fromkeys((*merged.get(term, ()), *targets)))
        return Synonyms(merged)
    return own or shared or Synonyms()


def apply(index: type["Index"], spec: "SearchSpec") -> "SearchSpec":
    """The rewriter registered in ``apps.ready``: curations first, then synonyms.

    Curations match the words as typed, so a curation for "tv" doesn't also
    fire for "television"; synonyms then expand the (possibly pinned) query.
    """
    rules = loader.rules()
    if not rules or spec.query is None:
        return spec
    name = index._meta.name
    scheduled = rules.curations.get(name)
    if scheduled:
        now = timezone.now()
        spec = curation.apply(spec, [c.rule for c in scheduled if c.active(now)])
    synonyms = synonyms_for(rules, name)
    if synonyms:
        spec = replace(spec, query=expand(spec.query, synonyms))
    return spec


def connect() -> None:
    from django.db.models.signals import post_delete, post_save

    from django_sift.models import Curation, SynonymRule

    for model in (SynonymRule, Curation):
        post_save.connect(
            _changed, sender=model, dispatch_uid=f"sift-rewrites-save-{model.__name__}"
        )
        post_delete.connect(
            _changed,
            sender=model,
            dispatch_uid=f"sift-rewrites-delete-{model.__name__}",
        )


def _changed(**kwargs: Any) -> None:
    # After commit, so no process can reload the old rows under the new version.
    transaction.on_commit(loader.invalidate)
