"""Synonyms and curations managed in the admin, applied to every search.

Rows are loaded once per process and kept until they change. Saving or
deleting one bumps a version key in Django's cache, so other processes reload
within ``CHECK_INTERVAL`` seconds; the process that saved reloads at once.

Engines with native synonyms (``Feature.TEXT_SYNONYMS``: Meilisearch, Typesense)
get the rules pushed to them when rules change and whenever an index is set
up or rebuilt; for them, queries aren't expanded. Every other backend gets
expanded queries.
"""

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from asgiref.sync import sync_to_async

from sift.backends.base.features import Feature, Support
from sift.exceptions import InvalidRule
from sift.query import curation, stopwords
from sift.query.synonyms import Synonyms, expand, parse
from sift.text.words import words

if TYPE_CHECKING:
    from django_sift.models import Curation
    from sift.backends.base.base import BaseBackend
    from sift.query.search import SearchSpec
    from sift.schema.index import Index

logger = logging.getLogger(__name__)

VERSION_KEY = "sift:rewrites:version"
CHECK_INTERVAL = 1.0
ALL_INDEXES = ""


@dataclass
class ScheduledCuration:
    rule: curation.Curation
    active_from: Any = None
    active_until: Any = None
    pk: int | None = None
    """The ``Curation`` row it came from."""
    redirect: str = ""
    """Where searches for it are sent instead of results, if anywhere."""

    def active(self, now: Any) -> bool:
        return (self.active_from is None or self.active_from <= now) and (
            self.active_until is None or now < self.active_until
        )


@dataclass
class Rules:
    synonyms: dict[str, Synonyms] = field(default_factory=dict)
    curations: dict[str, list[ScheduledCuration]] = field(default_factory=dict)
    stopwords: dict[str, frozenset[str]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.synonyms or self.curations or self.stopwords)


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
    from django_sift.models import Curation, StopwordList, SynonymRule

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
                    tuple(row.pinned),
                    tuple(row.hidden),
                    (row.when_field, row.when_value) if row.when_field else None,
                ),
                row.active_from,
                row.active_until,
                row.pk,
                row.redirect,
            )
        )
    lists: dict[str, set[str]] = defaultdict(set)
    for index_name, listed in StopwordList.objects.filter(enabled=True).values_list(
        "index_name", "words"
    ):
        lists[index_name] |= stopwords.parse(listed)
    return Rules(
        synonyms,
        dict(curations),
        {name: frozenset(words) for name, words in lists.items()},
    )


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


def stopwords_for(rules: Rules, index_name: str) -> frozenset[str]:
    return rules.stopwords.get(ALL_INDEXES, frozenset()) | rules.stopwords.get(
        index_name, frozenset()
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


def redirect_for(index_name: str, text: str) -> str:
    """Where a search for ``text`` is sent instead of results: the first
    active curation for it with a redirect; "" for none."""
    typed = words(text)
    if not typed:
        return ""
    now = timezone.now()
    for scheduled in loader.rules().curations.get(index_name, []):
        if (
            scheduled.redirect
            and scheduled.active(now)
            and scheduled.rule.when is None
            and scheduled.rule.matches(typed)
        ):
            return scheduled.redirect
    return ""


def apply(
    index: type["Index"], spec: "SearchSpec", backend: "BaseBackend"
) -> "SearchSpec":
    """The rewriter registered in ``apps.ready``: curations first, then synonyms.

    Curations match the words as typed, so a curation for "tv" doesn't also
    fire for "television"; synonyms then expand the (possibly pinned) query.
    """
    rules = loader.rules()
    name = index._meta.name
    active = _curations(name, rules)
    if active:
        spec = curation.apply(spec, active, index)
    if spec.query is None:
        return spec
    common = stopwords_for(rules, name)
    if common and not native_stopwords(backend):
        spec = replace(spec, query=stopwords.remove(spec.query, common))
    synonyms = synonyms_for(rules, name)
    if synonyms and not native_synonyms(backend):
        spec = replace(spec, query=expand(spec.query, synonyms))
    return spec


async def run_blocking(work: Callable[[], "SearchSpec"]) -> "SearchSpec":
    """Rewriting for an async search (``sift.query.rewrite.run_blocking``):
    the rules and queryset filters are read with the ORM, whose connections
    belong to a thread, so it runs as any ORM call from async code does."""
    return await sync_to_async(work)()


def index_synonyms(index: type["Index"]) -> Synonyms:
    """The current rules for ``index``: what native-synonym engines are given."""
    return synonyms_for(loader.rules(), index._meta.name)


def index_stopwords(index: type["Index"]) -> frozenset[str]:
    """The current stopwords for ``index``: what native-stopword engines are given."""
    return stopwords_for(loader.rules(), index._meta.name)


def push_stopwords() -> None:
    """Give every native-stopword backend its indexes' current stopwords."""
    _push(
        native_stopwords,
        lambda backend, index: backend.set_stopwords(index, index_stopwords(index)),
    )


def push_synonyms() -> None:
    """Give every native-synonym backend its indexes' current rules.

    Failures are logged, not raised: a saved rule shouldn't fail because an
    engine is down; the next setup or rebuild pushes the rules again.
    """
    _push(
        native_synonyms,
        lambda backend, index: backend.set_synonyms(index, index_synonyms(index)),
    )


def _push(native: Any, push: Any) -> None:
    from sift.backends.base.handler import backends
    from sift.registry import registry

    for index in registry:
        for alias in index._meta.backends:
            backend = backends[alias]
            if not native(backend):
                continue
            try:
                push(backend, index)
            except Exception:  # noqa: BLE001 - logged; retried on setup/rebuild
                logger.warning(
                    "Couldn't push rules for %s to %s.",
                    index._meta.name,
                    alias,
                    exc_info=True,
                )


def connect() -> None:
    from django.db.models.signals import post_delete, post_save

    from django_sift.models import Curation, StopwordList, SynonymRule

    for model in (SynonymRule, Curation, StopwordList):
        post_save.connect(
            _changed, sender=model, dispatch_uid=f"sift-rewrites-save-{model.__name__}"
        )
        post_delete.connect(
            _changed,
            sender=model,
            dispatch_uid=f"sift-rewrites-delete-{model.__name__}",
        )


def _changed(sender: Any, **kwargs: Any) -> None:
    # After commit, so no process can reload the old rows under the new version.
    transaction.on_commit(loader.invalidate)
    from django_sift.models import StopwordList, SynonymRule

    if sender is SynonymRule:
        transaction.on_commit(push_synonyms)
    if sender is StopwordList:
        transaction.on_commit(push_stopwords)


def explain(index_name: str, text: str) -> dict[str, Any]:
    """What the admin's rules do to a search for ``text``: the curations it
    triggers, the words synonyms add, and the stopwords left out. For people
    asking why a search finds what it finds."""
    typed = words(text)
    rules = loader.rules()
    now = timezone.now()
    found_curations = [
        scheduled.rule
        for scheduled in rules.curations.get(index_name, [])
        if scheduled.active(now) and scheduled.rule.matches(typed)
    ]
    synonyms = synonyms_for(rules, index_name)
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
    common = stopwords_for(rules, index_name)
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
        return f"The curation for “{row.query}” is turned off."
    scheduled = ScheduledCuration(
        curation.Curation(row.query), row.active_from, row.active_until
    )
    if not scheduled.active(timezone.now()):
        return f"The curation for “{row.query}” isn't active now, as scheduled."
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
                f"{reason} Turn it on or change its schedule under Merchandising first."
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
