"""Search preview: search as visitors do, on any search page, and see why
results come out as they do; pin or hide a result for a search on the spot.

The preview runs the chosen page's form, with the admin's adjustments, so
what it shows is what visitors get. Results show readably, each with its
score, where it matched, and what the admin's rules did to the search.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from django.contrib import messages
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    JsonResponse,
    QueryDict,
)
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from django_sift.configuration import ranking_rules, rewrites
from django_sift.console import access
from django_sift.console.base import (
    IndexPage,
    chosen_language,
    console_search,
    index_title,
    partition_choices,
)
from django_sift.console.capabilities import stored_in
from django_sift.console.previews.plan import run_plan
from django_sift.forms import FacetField, SortField
from django_sift.forms.managed import forms_for
from django_sift.searching import facet_values_json
from python_sift.backends.base.handler import backends
from python_sift.exceptions import SiftError
from python_sift.query.popularity import lifts
from python_sift.schema.fields import TextField
from python_sift.schema.index import Index
from python_sift.schema.popularity import PopularityField, fields_of
from python_sift.text.words import words

PAGE_SIZE = 20
OWN = (
    "sift_form",
    "sift_backend",
    "sift_partition",
    "sift_language",
    "sift_facet",
    "sift_facet_q",
    "sift_page",
)
"""The preview's own controls, kept apart from the form's fields."""


@dataclass
class ResultCard:
    id: str
    title: str
    score: float | None
    """None for a pinned result: pinning puts it first, whatever it scored."""
    position: int
    """Its place among all results, counting earlier pages."""
    title_html: str
    """The title with its matches marked, when it matched."""
    highlights: dict[str, list[str]]
    facts: list[tuple[str, str]]
    document: str
    pinned: bool = False
    why: list[str] = field(default_factory=list)


def title_field(index: Any) -> str | None:
    fields = index.get_fields()
    for name in ("title", "name", "label", "headline"):
        if name in fields:
            return name
    texts = [
        name for name, declared in fields.items() if isinstance(declared, TextField)
    ]
    return texts[0] if texts else None


def _shown(value: Any) -> str:
    if isinstance(value, bool):
        return _("Yes") if value else _("No")
    if isinstance(value, list | tuple):
        return ", ".join(str(item) for item in value[:6])
    if isinstance(value, dict):
        return ", ".join(f"{k}: {v}" for k, v in list(value.items())[:3])
    return "" if value is None else str(value)


def page_number(request: HttpRequest) -> int:
    try:
        return max(1, int(request.GET.get("sift_page", "1")))
    except ValueError:
        return 1


def pager(request: HttpRequest, number: int, total: int) -> dict[str, Any]:
    """Page ``number`` of the preview's results, and the addresses of the
    pages before and after it (empty at either end). Page 1's address
    leaves the page out."""

    def address(wanted: int) -> str:
        query = request.GET.copy()
        query.pop("sift_page", None)
        if wanted > 1:
            query["sift_page"] = str(wanted)
        return f"{request.path}?{query.urlencode()}"

    pages = max(1, -(-total // PAGE_SIZE))
    return {
        "number": number,
        "pages": pages,
        "previous": address(min(number, pages + 1) - 1) if number > 1 else "",
        "next": address(number + 1) if number < pages else "",
    }


def with_highlights(index: type[Index], search: Any, text: str) -> Any:
    """The preview's search: with text, its matches highlighted in every
    searched text field (``sift check`` checks this one too)."""
    searched = [
        declared
        for declared in index.get_fields().values()
        if isinstance(
            declared.element,
            TextField,
        )
        and declared.searchable
    ]
    return search.highlight(*searched) if text and searched else search


@dataclass
class MovingRule:
    """A ranking rule that applies to the search shown."""

    items: str
    effect: str
    up: bool
    moves: Callable[[Any], bool]


def moving_rules(index: type[Index], search: Any) -> list[MovingRule]:
    return [
        MovingRule(
            ranking_rules.in_words(index, rule.conditions),
            ranking_rules.effect_label(rule.factor),
            rule.factor > 1,
            ranking_rules.moves(search, rule),
        )
        for rule in rewrites.applying_ranking_rules(search)
    ]


def popularity_in_words(score: float, lifted: bool) -> str:
    """What an item's popularity (0 to 1) is, and whether it moved it up."""
    if score < 0.05:
        return _(
            "Few visitors click or buy it after a search, so it isn't popular yet."
        )
    said = (
        _("One of the most popular items: visitors often click or buy it.")
        if score >= 0.7
        else _("Popular: visitors regularly click or buy it.")
        if score >= 0.3
        else _("A little popular: visitors sometimes click or buy it.")
    )
    return f"{said} {_('That moves it up a little.')}" if lifted else said


class Preview(IndexPage):
    tab = "search"
    template_name = "sift/console/preview.html"

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        if not access.has_perm(request, access.PREVIEW):
            # Results show every stored field: that's a permission of its own.
            context.update(
                title=_("Try a search · %(index)s")
                % {"index": index_title(self.index)},
                not_allowed=True,
            )
            return self.respond(request, context)
        forms = forms_for(self.index)
        chosen = next(
            (form for form in forms if form.key == request.GET.get("sift_form")),
            forms[0],
        )
        aliases = list(self.index._meta.backends)
        backend = request.GET.get("sift_backend") or aliases[0]
        if backend not in aliases:
            backend = aliases[0]
        data = QueryDict(mutable=True)
        for key in request.GET:
            if key not in OWN:
                data.setlist(key, request.GET.getlist(key))
        form = chosen.form_class(data=data)
        if "sift_facet" in request.GET:
            return self._facet_values(request, form, backend)
        if form.removed:
            # A filter's remove button: the clean address of what's left.
            clean = form.query()
            for key in OWN:
                if key in request.GET:
                    clean.setlist(key, request.GET.getlist(key))
            return HttpResponseRedirect(f"{request.path}?{clean.urlencode()}")
        text = str(data.get("q", "")).strip()
        number = page_number(request)
        search: Any = None
        results, plan, error, request_json, raw = None, None, "", "", ""
        try:
            search = (
                form.apply_to(console_search(self.index, request))
                .using(backend)
                .cache(False)
            )
            search = with_highlights(self.index, search, text).page(
                number, size=PAGE_SIZE
            )
            results = search.execute()
            form.update_from(results)
            plan = run_plan(search, results)
            build = getattr(backends[backend], "request", None)
            if callable(build):
                request_json = json.dumps(
                    build(results.index, results.spec), indent=2, default=str
                )
            raw = json.dumps(results.raw, indent=2, default=str)[:20000]
        except (SiftError, ValueError, TypeError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        rules = (
            rewrites.explain(name, text, chosen_language(self.index, request) or None)
            if text
            else {"curations": [], "synonyms": [], "stopwords": []}
        )
        pinned = {doc for rule in rules["curations"] for doc in rule.pinned}
        first = (number - 1) * PAGE_SIZE + 1
        ranking = moving_rules(self.index, search) if results is not None else []
        cards = (
            self._cards(results, pinned, first, ranking) if results is not None else []
        )
        suggestion = None
        if results is not None and not results.total and text:
            try:
                found = results.suggest()
                suggestion = found.text if found else None
            except SiftError:
                suggestion = None
        here = request.get_full_path()
        sort_name = next(
            (key for key, value in form.fields.items() if isinstance(value, SortField)),
            None,
        )
        curation = rewrites.find_exact_curation(name, text)
        context.update(
            sort_field=form[sort_name] if sort_name else None,
            title=_("Try a search · %(index)s") % {"index": index_title(self.index)},
            forms=[
                {
                    "key": item.key,
                    "title": item.title,
                    "suggestions_url": self.host.url(
                        "form_suggestions_preview", name, item.key
                    ),
                }
                for item in forms
            ],
            suggestions_url=self.host.url("form_suggestions_preview", name, chosen.key),
            chosen=chosen,
            backends=[(alias, stored_in(alias)) for alias in aliases],
            backend=backend,
            **partition_choices(self.index, request),
            form=form,
            text=text,
            results=results,
            cards=cards,
            pager=pager(request, number, results.total if results else 0),
            error=error,
            rules=rules,
            ranking=ranking,
            ranking_url=self.host.url("ranking_rules", name)
            if access.has_perm(request, *access.VIEW_RANKING_RULES)
            else "",
            suggestion=suggestion,
            plan=plan,
            request_json=request_json,
            response_json=raw,
            can_curate=access.has_perm(request, *access.CURATE),
            curate_url=self.host.url("curate", name),
            here=here,
            curation=curation,
            curation_inactive=rewrites.inactive_reason(curation) if curation else "",
        )
        return self.respond(request, context)

    def _facet_values(
        self, request: HttpRequest, form: Any, backend: str
    ) -> HttpResponse:
        """A facet's search box, as search pages answer it (``FacetValuesMixin``)."""
        name = request.GET.get("sift_facet", "")
        field = form.fields.get(name)
        if not isinstance(field, FacetField) or field.bucketed:
            return JsonResponse({"error": "sift_facet must name a facet."}, status=400)
        text = request.GET.get("sift_facet_q", "").strip()[:100]
        search = (
            form.apply_to(console_search(self.index, request))
            .using(backend)
            .cache(False)
        )
        try:
            buckets = search.facet_values(field.index_field, text, size=10)
        except SiftError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return JsonResponse(facet_values_json(form, name, field, buckets))

    def _cards(
        self,
        results: Any,
        pinned: set[str],
        first: int,
        ranking: list["MovingRule"],
    ) -> list[ResultCard]:
        title_name = title_field(self.index)
        fields = self.index.get_fields()
        public = self.index.public_fields()
        popularity = fields_of(self.index)
        lifted = {
            field.name
            for field in popularity
            if lifts(results.index, results.spec, backends[results.alias], field.name)
        }
        cards = []
        for position, hit in enumerate(results.hits, start=first):
            data = hit.doc._data
            title = _shown(data.get(title_name)) if title_name else ""
            # The fields visitors could see: not the index's internals (ids,
            # an integration's bookkeeping), which the full document shows.
            facts = [
                (
                    str(fields[name].label or name.replace("_", " ").capitalize()),
                    _shown(value),
                )
                for name, value in data.items()
                if name in fields
                and (name in public or fields[name].translated_from is not None)
                and name != title_name
                and not fields[name].grouped_from
                and not isinstance(fields[name], TextField | PopularityField)
                and value not in (None, "", [])
            ][:8]
            why = []
            if hit.id in pinned:
                why.append(
                    _("Pinned to the top for this search, under Pinned results.")
                )
            else:
                why += [
                    (
                        _("Moved up: %(items)s.")
                        if rule.up
                        else _("Moved down: %(items)s.")
                    )
                    % {"items": rule.items}
                    for rule in ranking
                    if rule.moves(data)
                ]
            why += [
                popularity_in_words(
                    data.get(field.name) or 0.0,
                    field.name in lifted and hit.id not in pinned,
                )
                for field in popularity
            ]
            matched = [
                fields[name].label or name for name in hit.highlights if name in fields
            ]
            if matched:
                why.append(
                    _("Matches in: %(fields)s.")
                    % {"fields": ", ".join(str(m) for m in matched)}
                )
            cards.append(
                ResultCard(
                    id=hit.id,
                    title=title or hit.id,
                    title_html=" … ".join(hit.highlights.get(title_name, ()))
                    if title_name
                    else "",
                    score=None if hit.id in pinned else hit.score,
                    position=position,
                    highlights={
                        name: list(parts)
                        for name, parts in hit.highlights.items()
                        if name != title_name
                    },
                    facts=facts,
                    document=json.dumps(data, indent=2, default=str),
                    pinned=hit.id in pinned,
                    why=why,
                )
            )
        return cards


class Curate(IndexPage):
    """Pin, unpin, hide or unhide one result for one search, from the preview."""

    tab = "search"
    permissions = (access.VIEW, *access.CURATE)

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        text = request.POST.get("q", "").strip()
        # One shared form for every result: the button says what and which.
        action, _sep, document = request.POST.get("target", "").partition(":")
        document = document.strip()
        back = request.POST.get("next", "")
        if not url_has_allowed_host_and_scheme(
            back, allowed_hosts={request.get_host()}
        ):
            back = self.host.url("search", name)
        doing = {
            "pin": lambda: rewrites.pin(name, text, document),
            "unpin": lambda: rewrites.pin(name, text, document, pinned=False),
            "hide": lambda: rewrites.hide(name, text, document),
            "unhide": lambda: rewrites.hide(name, text, document, hidden=False),
        }.get(action)
        if doing is None or not words(text) or not document:
            return HttpResponseBadRequest(
                "Pinning or hiding needs a search (q) and a target such as pin:<id>."
            )
        try:
            doing()
        except rewrites.CurationError as exc:
            messages.error(request, str(exc))
            return HttpResponseRedirect(back)
        said = {
            "pin": _("Pinned %(doc)s to the top for “%(q)s”."),
            "unpin": _("Unpinned %(doc)s for “%(q)s”."),
            "hide": _("Hid %(doc)s for “%(q)s”."),
            "unhide": _("%(doc)s shows again for “%(q)s”."),
        }[action]
        messages.success(request, said % {"doc": document, "q": text})
        return HttpResponseRedirect(back)
