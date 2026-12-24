"""Synonyms, curations and ranking rules managed in the admin, applied to
every search.

Rows are loaded once per process and kept until they change (see
``VersionedLoader``).

Engines with native synonyms (``Feature.TEXT_SYNONYMS``: Meilisearch, Typesense)
get the rules pushed to them when rules change and whenever an index is set
up or rebuilt; for them, queries aren't expanded. Every other backend gets
expanded queries.
"""

import logging
from collections import defaultdict
from collections.abc import Callable, Collection, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from django.db import transaction
from django.utils import timezone

from asgiref.sync import sync_to_async

from django_sift.configuration import ranking_rules
from django_sift.configuration.loading import VersionedLoader
from django_sift.configuration.schedules import Scheduled
from python_sift.backends.base.features import Feature, Support
from python_sift.exceptions import InvalidRule
from python_sift.query import curation, stopwords
from python_sift.query import ranking_rules as core_ranking
from python_sift.query.synonyms import Synonyms, parse
from python_sift.registry import registry
from python_sift.schema.popularity import ranking_fields
from python_sift.text.words import words

if TYPE_CHECKING:
    from django_sift.models import Curation
    from python_sift.backends.base.base import BaseBackend
    from python_sift.query.search import Search, SearchSpec
    from python_sift.schema.index import Index

logger = logging.getLogger(__name__)

VERSION_KEY = "sift:rewrites:version"
ALL_INDEXES = ""
ALL_LANGUAGES = ""

type Scope = tuple[str, str]
"""Whose rules: an index's name (``ALL_INDEXES``: every index's) and a
language (``ALL_LANGUAGES``: every language's)."""


@dataclass
class ScheduledCuration(Scheduled):
    rule: curation.Curation
    pk: int | None = None
    """The ``Curation`` row it came from."""
    redirect: str = ""
    """Where searches for it are sent instead of results, if anywhere."""


@dataclass
class Rules:
    synonyms: dict[Scope, Synonyms] = field(default_factory=dict)
    curations: dict[str, list[ScheduledCuration]] = field(default_factory=dict)
    stopwords: dict[Scope, frozenset[str]] = field(default_factory=dict)
    ranking: dict[str, list[ranking_rules.ScheduledRankingRule]] = field(
        default_factory=dict
    )
    unbuilt: dict[str, frozenset[str]] = field(default_factory=dict)
    """Per index with ranking rules, the fields that wait for a rebuild."""
    unranked: dict[tuple[str, str], frozenset[str]] = field(default_factory=dict)
    """Per index and backend, the popularity fields that do."""

    def __bool__(self) -> bool:
        return bool(self.synonyms or self.curations or self.stopwords or self.ranking)


def load() -> Rules:
    from django_sift.models import (
        Curation,
        RankingRule,
        StopwordList,
        SynonymRule,
    )

    rules_by_scope: dict[Scope, list[str]] = defaultdict(list)
    for index_name, language, rule in SynonymRule.objects.filter(
        enabled=True
    ).values_list("index_name", "language", "rule"):
        rules_by_scope[index_name, language].append(rule)
    synonyms = {}
    for scope, rules in rules_by_scope.items():
        valid = []
        for rule in rules:
            try:
                parse([rule])
            except InvalidRule:
                continue  # the admin rejects these; skip any written another way
            valid.append(rule)
        synonyms[scope] = parse(valid)

    curations: dict[str, list[ScheduledCuration]] = defaultdict(list)
    for row in Curation.objects.filter(enabled=True):
        curations[row.index_name].append(
            ScheduledCuration(
                curation.Curation(
                    row.query,
                    curation.MatchType(row.match_type),
                    tuple(row.pinned),
                    tuple(row.hidden),
                    (row.when_field, row.when_value) if row.when_field else None,
                ),
                row.pk,
                row.redirect,
                active_from=row.active_from,
                active_until=row.active_until,
            )
        )
    lists: dict[Scope, set[str]] = defaultdict(set)
    for index_name, language, listed in StopwordList.objects.filter(
        enabled=True
    ).values_list("index_name", "language", "words"):
        lists[index_name, language] |= stopwords.parse(listed)
    ranking: dict[str, list[ranking_rules.ScheduledRankingRule]] = defaultdict(list)
    for row in RankingRule.objects.filter(enabled=True):
        ranking[row.index_name].append(ranking_rules.ScheduledRankingRule.of(row))
    return Rules(
        synonyms,
        dict(curations),
        {scope: frozenset(words) for scope, words in lists.items()},
        dict(ranking),
        *_waiting(ranking),
    )


def _waiting(
    ranking: Collection[str],
) -> tuple[dict[str, frozenset[str]], dict[tuple[str, str], frozenset[str]]]:
    """``Rules.unbuilt`` for the indexes with ``ranking`` rules, and
    ``Rules.unranked``, in one query."""
    from django_sift.configuration import drift

    unbuilt: dict[str, frozenset[str]] = {}
    unranked: dict[tuple[str, str], frozenset[str]] = {}
    ruled, popular = [], {}
    for index in registry:
        name = index._meta.name
        if name in ranking:
            ruled.append(name)
        try:
            names = {declared.name for declared in ranking_fields(index)}
        except Exception:  # noqa: BLE001 - its own searches say what's wrong with it
            continue
        if names:
            popular[name] = names
    if not ruled and not popular:
        return unbuilt, unranked
    applied = drift.applied_signatures({*ruled, *popular})
    for name in ruled:
        try:
            unbuilt[name] = ranking_rules.unbuilt_fields(registry.get(name), applied)
        except Exception:  # noqa: BLE001 - as above; other indexes keep their rules
            logger.warning("Couldn't tell what %s stores.", name, exc_info=True)
    for name, names in popular.items():
        pending = drift.pending_by_backend(registry.get(name), applied)
        for alias, changes in pending.items():
            waiting = drift.not_stored(changes, "filterable", "sortable") & names
            if waiting:
                unranked[name, alias] = waiting
    return unbuilt, unranked


def not_stored(index: type["Index"], alias: str) -> Collection[str]:
    """The popularity fields searches of ``index`` on the backend ``alias``
    can't rank by yet (``python_sift.query.popularity.not_stored``)."""
    return loader.get().unranked.get((rules_name(index), alias), ())


loader = VersionedLoader(VERSION_KEY, load, Rules)


def _applies(scope: Scope, index_name: str, language: str | None) -> bool:
    """Whether rules for ``scope`` apply to ``index_name``'s searches in
    ``language``; with ``None``, in any of its languages."""
    name, own_language = scope
    return name in (ALL_INDEXES, index_name) and (
        language is None or own_language in (ALL_LANGUAGES, language)
    )


def synonyms_for(
    rules: Rules, index_name: str, language: str | None = None
) -> Synonyms:
    """The synonyms for ``index_name``'s searches in ``language``: every
    index's and its own, every language's and that language's; with
    ``language`` ``None``, those of all its languages together."""
    merged: dict[tuple[str, ...], tuple[tuple[str, ...], ...]] = {}
    for scope, found in sorted(rules.synonyms.items()):
        if not _applies(scope, index_name, language):
            continue
        for term, targets in found.mapping.items():
            merged[term] = tuple(dict.fromkeys((*merged.get(term, ()), *targets)))
    return Synonyms(merged)


def stopwords_for(
    rules: Rules, index_name: str, language: str | None = None
) -> frozenset[str]:
    """The stopwords for ``index_name``'s searches in ``language``, as
    ``synonyms_for`` picks them."""
    return frozenset().union(
        *(
            found
            for scope, found in rules.stopwords.items()
            if _applies(scope, index_name, language)
        )
    )


def native_stopwords(backend: "BaseBackend") -> bool:
    return backend.features.support(Feature.TEXT_STOPWORDS) is Support.NATIVE


def native_synonyms(backend: "BaseBackend") -> bool:
    return backend.features.support(Feature.TEXT_SYNONYMS) is Support.NATIVE


_trying: ContextVar[tuple[str, int | None, curation.Curation] | None] = ContextVar(
    "sift_trying_curation", default=None
)


@contextmanager
def trying_curation(
    index_name: str, pk: int | None, rule: curation.Curation
) -> Generator[None]:
    """Searches of ``index_name`` inside the block apply ``rule`` in place
    of the saved curation ``pk`` (or besides the saved ones, when new), as
    if active now: the merchandising page's preview of an unsaved draft."""
    token = _trying.set((index_name, pk, rule))
    try:
        yield
    finally:
        _trying.reset(token)


def _curations(name: str, rules: Rules) -> list[curation.Curation]:
    now = timezone.now()
    tried = _trying.get()
    # Redirects aren't rewrites: a row that only redirects mustn't shadow one
    # that pins (the first matching curation applies).
    saved = [
        c.rule
        for c in rules.curations.get(name, [])
        if c.active(now)
        and (c.rule.pinned or c.rule.hidden)
        and (tried is None or tried[0] != name or tried[1] is None or c.pk != tried[1])
    ]
    if tried is None or tried[0] != name:
        return saved
    return [tried[2], *saved]


_trying_rule: ContextVar[
    tuple[str, int | None, ranking_rules.SavedRule | None] | None
] = ContextVar("sift_trying_ranking_rule", default=None)


@contextmanager
def trying_ranking_rule(
    index_name: str, pk: int | None, rule: ranking_rules.SavedRule | None
) -> Generator[None]:
    """Searches of ``index_name`` inside the block apply ``rule`` in place
    of the saved rule ``pk``, as if active now, or no rule there with None:
    the two sides of the rule page's preview."""
    token = _trying_rule.set((index_name, pk, rule))
    try:
        yield
    finally:
        _trying_rule.reset(token)


def index_ranking_rules(
    index: type["Index"], language: str | None = None
) -> list[ranking_rules.SavedRule]:
    """The ranking rules active now for ``index`` (in any language), a
    draft being tried included."""
    name = rules_name(index)
    rules = loader.get()
    now = timezone.now()
    tried = _trying_rule.get()
    if tried is not None and tried[0] != name:
        tried = None
    active = [
        rule
        for rule in rules.ranking.get(name, [])
        if rule.active(now)
        and (tried is None or tried[1] is None or rule.pk != tried[1])
    ]
    found = ranking_rules.usable(index, active, rules.unbuilt.get(name, frozenset()))
    if tried is not None and tried[2] is not None:
        # In its own place: an engine with a limit takes the first rules.
        pk = tried[1]
        earlier = [rule for rule in found if pk is None or (rule.pk or 0) < pk]
        found.insert(len(earlier), tried[2])
    return found


def applying_ranking_rules(search: "Search[Any]") -> list[ranking_rules.SavedRule]:
    """The ranking rules that move the results of ``search``."""
    index = search.stored_index()
    applied = core_ranking.apply(
        index,
        core_ranking.as_run(index, search.spec),
        search.get_backend(),
        index_ranking_rules(index),
    )
    return [rule for rule, _ in applied.kept]


def redirect_for(index_name: str, text: str) -> str:
    """Where a search for ``text`` is sent instead of results: the first
    active curation for it with a redirect; "" for none."""
    typed = words(text)
    if not typed:
        return ""
    now = timezone.now()
    for scheduled in loader.get().curations.get(index_name, []):
        if (
            scheduled.redirect
            and scheduled.active(now)
            and scheduled.rule.when is None
            and scheduled.rule.matches(typed)
        ):
            return scheduled.redirect
    return ""


async def run_blocking(work: Callable[[], "SearchSpec"]) -> "SearchSpec":
    """Rewriting for an async search (``python_sift.query.rewrite.run_blocking``):
    the rules and queryset filters are read with the ORM, whose connections
    belong to a thread, so it runs as any ORM call from async code does."""
    return await sync_to_async(work)()


def index_curations(
    index: type["Index"], language: str | None = None
) -> list[curation.Curation]:
    """The curations active now for ``index`` (in any language), a draft
    being tried included."""
    return _curations(rules_name(index), loader.get())


def rules_name(index: type["Index"]) -> str:
    """The name the admin's rules for ``index`` go by: a partition's are
    its index's, as the console shows one index."""
    return (index._partition_of or index)._meta.name


def index_synonyms(index: type["Index"], language: str | None = None) -> Synonyms:
    """The current rules for ``index``'s searches in ``language``
    (``python_sift.query.rewrite.RuleSource``)."""
    return synonyms_for(loader.get(), rules_name(index), language)


def index_stopwords(
    index: type["Index"], language: str | None = None
) -> frozenset[str]:
    """The current stopwords for ``index``'s searches in ``language``."""
    return stopwords_for(loader.get(), rules_name(index), language)


def push_stopwords() -> None:
    """Give every native-stopword backend its indexes' current stopwords."""
    from python_sift.query import stopwords as rules

    _push(
        native_stopwords,
        lambda backend, index: backend.set_stopwords(
            index, rules.rules.for_index(index)
        ),
    )


def push_synonyms() -> None:
    """Give every native-synonym backend its indexes' current rules.

    Failures are logged, not raised: a saved rule shouldn't fail because an
    engine is down; the next setup or rebuild pushes the rules again.
    """
    from python_sift.query import synonyms as rules

    _push(
        native_synonyms,
        lambda backend, index: backend.set_synonyms(
            index, rules.rules.for_index(index)
        ),
    )


def _push(native: Any, push: Any) -> None:
    from python_sift.backends.base.handler import backends

    for index in registry:
        for alias in index._meta.backends:
            backend = backends[alias]
            if not native(backend):
                continue
            try:
                for stored in index.partitions():
                    push(backend, stored)
            except Exception:  # noqa: BLE001 - logged; retried on setup/rebuild
                logger.warning(
                    "Couldn't push rules for %s to %s.",
                    index._meta.name,
                    alias,
                    exc_info=True,
                )


def connect() -> None:
    from django.db.models.signals import post_delete, post_save

    from django_sift.models import (
        AppliedSchema,
        Curation,
        FieldConfig,
        RankingRule,
        StopwordList,
        SynonymRule,
    )

    # The last two say which fields ranking rules can use yet.
    for model in (
        SynonymRule,
        Curation,
        StopwordList,
        RankingRule,
        FieldConfig,
        AppliedSchema,
    ):
        post_save.connect(
            _changed, sender=model, dispatch_uid=f"sift-rewrites-save-{model.__name__}"
        )
        post_delete.connect(
            _changed,
            sender=model,
            dispatch_uid=f"sift-rewrites-delete-{model.__name__}",
        )


def _changed(sender: Any, **kwargs: Any) -> None:
    loader.changed()
    from django_sift.models import StopwordList, SynonymRule

    if sender is SynonymRule:
        transaction.on_commit(push_synonyms)
    if sender is StopwordList:
        transaction.on_commit(push_stopwords)


def explain(index_name: str, text: str, language: str | None = None) -> dict[str, Any]:
    """What the admin's rules do to a search for ``text`` in ``language``:
    the curations it triggers, the words synonyms add, and the stopwords
    left out. For people asking why a search finds what it finds."""
    typed = words(text)
    rules = loader.get()
    now = timezone.now()
    found_curations = [
        scheduled.rule
        for scheduled in rules.curations.get(index_name, [])
        if scheduled.active(now) and scheduled.rule.matches(typed)
    ]
    synonyms = synonyms_for(rules, index_name, language)
    expanded = []
    for phrase, alternatives in synonyms.mapping.items():
        size = len(phrase)
        if any(typed[i : i + size] == phrase for i in range(len(typed) - size + 1)):
            expanded.append(
                {
                    "phrase": " ".join(phrase),
                    "also": [" ".join(alternative) for alternative in alternatives],
                }
            )
    common = stopwords_for(rules, index_name, language)
    return {
        "curations": found_curations,
        "synonyms": expanded,
        "stopwords": [word for word in typed if word in common],
    }


class CurationError(ValueError):
    """A pin or hide that can't be made, said so it can be fixed."""


def find_exact_curation(index_name: str, text: str) -> "Curation | None":
    """The curation for exactly the search ``text``, wherever it's
    searched: the one pins and hides from the preview go to."""
    from django_sift.models import Curation

    typed = words(text)
    if not typed:
        return None
    return next(
        (
            row
            for row in Curation.objects.filter(
                index_name=index_name,
                match_type=Curation.MatchType.EXACT,
                when_field="",
            )
            if words(row.query) == typed
        ),
        None,
    )


def inactive_reason(row: "Curation") -> str:
    """Why a curation does nothing now, or "" when it applies."""
    if not row.enabled:
        return f"The pinned results for “{row.query}” are turned off."
    scheduled = ScheduledCuration(
        curation.Curation(row.query),
        active_from=row.active_from,
        active_until=row.active_until,
    )
    if not scheduled.active(timezone.now()):
        return f"The pinned results for “{row.query}” don't apply now, as scheduled."
    return ""


def pin(index_name: str, text: str, document: str, *, pinned: bool = True) -> None:
    """Pin ``document`` to the top of the search ``text``, or unpin it."""
    _curate(index_name, text, document, pinned=pinned)


def hide(index_name: str, text: str, document: str, *, hidden: bool = True) -> None:
    """Leave ``document`` out of the search ``text``, or show it again."""
    _curate(index_name, text, document, hidden=hidden)


@transaction.atomic
def _curate(
    index_name: str,
    text: str,
    document: str,
    *,
    pinned: bool = False,
    hidden: bool = False,
) -> None:
    from django_sift.models import Curation

    typed = words(text)
    if not typed or not document:
        raise CurationError("Pinning or hiding needs a search and a result.")
    row = find_exact_curation(index_name, text)
    if row is None:
        row = Curation(
            index_name=index_name,
            query=" ".join(typed),
            match_type=Curation.MatchType.EXACT,
        )
    elif pinned or hidden:
        # Adding to a curation that does nothing now would look saved and
        # change nothing; taking out of one is harmless.
        reason = inactive_reason(row)
        if reason:
            raise CurationError(
                f"{reason} Turn them on, or change when they apply, under Pinned "
                "results first."
            )
    row.pinned = [doc for doc in row.pinned if doc != document]
    row.hidden = [doc for doc in row.hidden if doc != document]
    if pinned:
        row.pinned.insert(0, document)
    if hidden:
        row.hidden.append(document)
    kept = (
        row.pinned
        or row.hidden
        or row.redirect
        or row.note
        or row.active_from
        or row.active_until
        or not row.enabled
    )
    if kept:
        row.save()
    elif row.pk is not None:
        # Made by pinning from the preview and emptied again: nothing to keep.
        row.delete()
