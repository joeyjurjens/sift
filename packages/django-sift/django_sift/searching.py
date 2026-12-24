"""What every search endpoint does around running a form's search, whatever
it answers with: the page and JSON views (``django_sift.views``) and DRF's
``SearchAPIView`` (``django_sift.contrib.drf``) each hold a ``SearchRequest``,
so redirects, signals, "did you mean" and facet JSON stay alike."""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from django.http import Http404, HttpRequest, QueryDict

from django_sift.clients import client_digest
from django_sift.configuration import rewrites
from django_sift.coordination import coordination_cache
from django_sift.forms import FacetField, SearchForm
from django_sift.signals import search_performed
from python_sift.backends.base.steps import Call, Steps, arun, run
from python_sift.exceptions import InvalidCursor
from python_sift.fallback import MatchResult, afirst_match, first_match
from python_sift.query.nodes import Node
from python_sift.query.search import Search
from python_sift.query.spelling import Suggestion
from python_sift.results import Bucket, Results

logger = logging.getLogger(__name__)

TYPING = "sift_typing"
"""Set by sift.js on searches made while typing: those show results even
when the admin redirects the search, so typing doesn't jump away, and
don't send ``search_performed`` ("cop", "copp" and "coppe" aren't what
anyone searched for)."""
PREVIOUS = "sift_previous"
"""Sent by sift.js with a search: the visitor's search before it, passed
on as ``search_performed``'s ``previous``."""
TYPED_TIMEOUT = 300
"""Seconds a search made while typing keeps its total for the "settled"
beacon, which then needn't search again."""


def page_number(raw: str) -> int | None:
    if not raw.isdecimal():
        return None
    try:
        return int(raw) or None
    except ValueError:
        # Python bounds the number of digits it will convert.
        return None


def _page(
    search: Search[Any], maximum: int, results: Results[Any] | None = None
) -> Steps[Results[Any]]:
    if results is None:
        results = yield Call(search.execute, search.aexecute)
    if results.total_is_exact or results.spec.after or not results.spec.collapse:
        return results
    # A group's estimated cardinality can be smaller than the current page,
    # or suggest another page even when this one was already short.
    start = (results.page - 1) * results.page_size
    end = start + len(results)
    if len(results) < results.page_size:
        return replace(results, total=min(start, results.total) if not results else end)
    limit = search.get_backend().features.limits.max_total_hits
    if end < maximum and (limit is None or end + results.page_size <= limit):
        following = search.page(results.page + 1)
        more: Results[Any] = yield Call(following.execute, following.aexecute)
        end += len(more)
        if len(more) == results.page_size:
            end = max(end, results.total)
    return replace(results, total=end)


class FallbackMixin:
    fallback_spelling = False
    fallback: str | None = None
    corrected_query: str | None = None

    def get_fallbacks(self, form: SearchForm) -> Mapping[str, Node]:
        """Named queries to try, in order, after an exact zero."""
        return {}

    def _choose(
        self, form: SearchForm, search: Search[Any]
    ) -> Steps[tuple[Search[Any], Results[Any] | None]]:
        if not form.typed() or search.spec.snapshot:
            return search, None
        choices = self.get_fallbacks(form)
        if not choices and not self.fallback_spelling:
            return search, None
        # An empty later page must never trigger a switch to another query.
        first = search.after(None).page(1)
        chosen: MatchResult[Any] = yield Call(
            lambda: first_match(first, choices, spelling=self.fallback_spelling),
            lambda: afirst_match(first, choices, spelling=self.fallback_spelling),
        )
        if chosen.strategy != "original":
            self.fallback = chosen.strategy
            if chosen.suggestion:
                self.corrected_query = chosen.suggestion.text
        if search.spec.page == 1 and search.spec.after is None:
            return chosen.search, chosen.results
        spec = replace(
            chosen.search.spec,
            page=search.spec.page,
            after=search.spec.after,
            after_sort=search.spec.after_sort,
        )
        return replace(chosen.search, spec=spec), None

    def _results(
        self, form: SearchForm, search: Search[Any], maximum: int
    ) -> Steps[Results[Any]]:
        try:
            selected, found = yield from self._choose(form, search)
            return (yield from _page(selected, maximum, found))
        except InvalidCursor as exc:
            raise Http404(str(exc)) from exc

    def search_page(
        self, form: SearchForm, search: Search[Any], maximum: int
    ) -> Results[Any]:
        return run(self._results(form, search, maximum))

    async def asearch_page(
        self, form: SearchForm, search: Search[Any], maximum: int
    ) -> Results[Any]:
        return await arun(self._results(form, search, maximum))

    def fallback_info(self) -> dict[str, str | None]:
        if self.fallback is None:
            return {}
        return {"fallback": self.fallback, "corrected_query": self.corrected_query}


@dataclass(frozen=True)
class SearchRequest:
    """One request's search form, with the request it was bound from (its
    query string is the form's data)."""

    form: SearchForm
    request: HttpRequest
    send_signals: bool = True
    """False for an endpoint whose searches aren't reported: ``performed()``
    and ``send_performed()`` then send nothing."""

    @property
    def params(self) -> QueryDict:
        return self.request.GET

    @property
    def path(self) -> str:
        return self.request.path

    @property
    def typing(self) -> bool:
        return TYPING in self.params

    def removal_url(self) -> str | None:
        """After a ``sift_remove`` button: the clean URL of what's left, so
        the address can be shared and never carries the button."""
        if not self.form.removed:
            return None
        query = self.form.query().urlencode()
        return self.path + (f"?{query}" if query else "")

    def admin_redirect(self) -> str:
        """Where the admin sends this search instead of showing results (a
        curation's "redirect to", e.g. “returns” to the returns page); ""
        to show results. Only a search with nothing ticked, not typed live:
        someone filtering wants results. Reads the admin's rules, so from
        async code call it through ``sync_to_async``."""
        if self.typing:
            return ""
        text = self.form.typed()
        if not text or self.form.selected():
            return ""
        return rewrites.redirect_for(self.form.index._meta.name, text)

    def performed(self, results: Results[Any], *, fallback: str | None = None) -> None:
        """Send ``search_performed`` for a first page of results with text.
        A search made while typing isn't sent: its total is kept for the
        "settled" beacon that reports it once the visitor stops typing."""
        if (
            not self.send_signals
            or results.page != 1
            or results.spec.after
            or not search_performed.has_listeners()
            or not self.form.typed()
        ):
            return
        # A rescued typo mustn't become a popular successful query that
        # autocomplete recommends to another visitor.
        total = 0 if fallback else results.total
        if self.typing:
            try:
                coordination_cache().set(self._typed_key(), total, TYPED_TIMEOUT)
            except Exception:  # noqa: BLE001 - the beacon can repeat the search
                logger.warning("Couldn't cache the typed search total.", exc_info=True)
        else:
            self.send_performed(total)

    def settled_total(self) -> int | None:
        """The total of this search when it was made while typing, if kept."""
        try:
            return coordination_cache().get(self._typed_key())
        except Exception:  # noqa: BLE001 - the beacon can repeat the search
            logger.warning("Couldn't read the typed search total.", exc_info=True)
            return None

    def send_performed(self, total: int) -> None:
        if not self.send_signals:
            return
        search_performed.send(
            sender=self.form.index,
            request=self.request,
            query=self.form.typed(),
            total=total,
            previous=self.params.get(PREVIOUS, ""),
        )

    def _typed_key(self) -> str:
        params = sorted(
            (name, value)
            for name, values in self.params.lists()
            if name not in (TYPING, PREVIOUS)
            for value in values
        )
        return f"sift:typed:{client_digest(self.request, self.path, repr(params))}"

    def facets_json(
        self, results: Results[Any], facets: Mapping[str, list[dict[str, Any]]]
    ) -> dict[str, list[dict[str, Any]]]:
        """``facets`` (as ``Results.to_json()`` gives them) the way the form
        shows them: keyed by the form's names (a grouped facet by its
        entry, not the grouped field), with the widget's labels and the
        values' looks (colours, images, symbols)."""
        named = {
            field.param.field.name: (name, field)
            for name, field in reversed(self.form.fields.items())
            if isinstance(field, FacetField)
        }
        shown = {
            named[source][0] if source in named else source: items
            for source, items in facets.items()
        }
        for source, (name, field) in named.items():
            if source not in facets:
                continue
            items = shown[name]
            buckets = results.facets[source].buckets
            element = field.index_field.element
            # The widget's labels: a toggle's yes says what yes means.
            choices: Any = field.choices
            chosen = {str(key): str(label) for key, label in choices}
            for item, bucket in zip(items, buckets, strict=True):
                item["value"] = field.param.json_value(element, bucket.value)
                item["label"] = chosen.get(
                    field.param.key(bucket.value), field.label_for(bucket)
                )
                for kind in sorted(field.param.kinds() - {"label"}):
                    found = field.param.look(kind, bucket.value)
                    if found is not None:
                        item[kind] = found
        return shown


def suggestion_for(results: Results[Any]) -> Suggestion | None:
    """A "did you mean" for a search that found nothing (an extra query)."""
    return results.suggest() if not results.total else None


async def asuggestion_for(results: Results[Any]) -> Suggestion | None:
    return await results.asuggest() if not results.total else None


def facet_values_json(
    form: SearchForm, name: str, field: FacetField, buckets: Sequence[Bucket]
) -> dict[str, Any]:
    """The values a facet's search box found, as JSON, each with ``key``
    (its checkbox's value) and ``html`` (its markup from the widget's
    option template)."""
    field.show(tuple(buckets))
    markup = field.option_html(form[name])
    values = field.param.describe_buckets(buckets)
    for item, bucket in zip(values, buckets, strict=True):
        item["key"] = field.param.key(bucket.value)
        if item["key"] in markup:
            item["html"] = markup[item["key"]]
    return {"facet": name, "values": values}
