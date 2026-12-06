"""Search preview: search as visitors do, on any search page, and see why
results come out as they do; pin or hide a result for a search on the spot.

The preview runs the chosen page's form, with the admin's adjustments, so
what it shows is what visitors get. Results show readably, each with its
score, where it matched, and what the admin's rules did to the search.
"""

import json
from dataclasses import dataclass, field
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
    QueryDict,
)
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from django_sift import managed_forms
from django_sift.configuration import rewrites
from django_sift.console import access
from django_sift.console.base import IndexPage, console_search, partition_choices
from django_sift.forms import FacetField, SortField
from django_sift.models import Curation
from django_sift.views import describe_facet_values
from sift.backends.base.handler import backends
from sift.exceptions import SiftError
from sift.query.synonyms import words
from sift.schema.fields import ListField, TextField
from sift.schema.index import Index

PAGE_SIZE = 20
OWN = ("sift_form", "sift_backend", "sift_partition", "sift_facet", "sift_facet_q")
"""The preview's own controls, kept apart from the form's fields."""


@dataclass
class ResultCard:
    id: str
    title: str
    score: float | None
    position: int
    title_html: str
    """The title with its matches marked, when it matched."""
    highlights: dict[str, list[str]]
    facts: list[tuple[str, str]]
    document: str
    pinned: bool = False
    why: list[str] = field(default_factory=list)


def _title_field(index: Any) -> str | None:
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


def with_highlights(index: type[Index], search: Any, text: str) -> Any:
    """The preview's search: with text, its matches highlighted in every
    searched text field (``sift check`` checks this one too)."""
    searched = [
        declared
        for declared in index.get_fields().values()
        if isinstance(
            declared.inner if isinstance(declared, ListField) else declared,
            TextField,
        )
        and declared.searchable
    ]
    return search.highlight(*searched) if text and searched else search


class Preview(IndexPage):
    tab = "search"
    template_name = "sift/console/preview.html"

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        if not access.has_perm(request, access.PREVIEW):
            # Results show every stored field: that's a permission of its own.
            context.update(title=f"Search preview · {name}", not_allowed=True)
            return self.respond(request, context)
        forms = managed_forms.forms_for(self.index)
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
        results, error, request_json, raw = None, "", "", ""
        try:
            search = (
                form.get_search(console_search(self.index, request))
                .using(backend)
                .cache(False)
            )
            search = with_highlights(self.index, search, text).page(1, size=PAGE_SIZE)
            results = search.execute()
            form.update_from(results)
            build = getattr(backends[backend], "request", None)
            if callable(build):
                request_json = json.dumps(
                    build(self.index, search.rewritten()), indent=2, default=str
                )
            raw = json.dumps(results.raw, indent=2, default=str)[:20000]
        except (SiftError, ValueError, TypeError) as exc:
            error = f"{type(exc).__name__}: {exc}"
        rules = (
            rewrites.explain(name, text)
            if text
            else {"curations": [], "synonyms": [], "stopwords": []}
        )
        pinned = {doc for rule in rules["curations"] for doc in rule.pinned}
        cards = self._cards(results, pinned) if results is not None else []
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
        context.update(
            sort_field=form[sort_name] if sort_name else None,
            title=f"Search preview · {name}",
            forms=forms,
            chosen=chosen,
            backends=aliases,
            backend=backend,
            **partition_choices(self.index, request),
            form=form,
            text=text,
            results=results,
            cards=cards,
            error=error,
            rules=rules,
            suggestion=suggestion,
            request_json=request_json,
            response_json=raw,
            can_curate=access.has_perm(request, *access.CURATE),
            curate_url=self.host.url("curate", name),
            here=here,
            curation=self._curation(text),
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
            form.get_search(console_search(self.index, request))
            .using(backend)
            .cache(False)
        )
        try:
            buckets = search.facet_values(field.index_field, text, size=10)
        except SiftError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return JsonResponse(describe_facet_values(form, name, field, buckets))

    def _cards(self, results: Any, pinned: set[str]) -> list[ResultCard]:
        title_field = _title_field(self.index)
        fields = self.index.get_fields()
        cards = []
        for position, hit in enumerate(results.hits, start=1):
            data = hit.doc._data
            title = _shown(data.get(title_field)) if title_field else ""
            facts = [
                (
                    str(fields[name].label or name.replace("_", " ").capitalize()),
                    _shown(value),
                )
                for name, value in data.items()
                if name in fields
                and name != title_field
                and not fields[name].grouped_from
                and not isinstance(fields[name], TextField)
                and value not in (None, "", [])
            ][:8]
            why = []
            if hit.id in pinned:
                why.append(_("Pinned for this search by a curation."))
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
                    title_html=" … ".join(hit.highlights.get(title_field, ()))
                    if title_field
                    else "",
                    score=hit.score,
                    position=position,
                    highlights={
                        name: list(parts)
                        for name, parts in hit.highlights.items()
                        if name != title_field
                    },
                    facts=facts,
                    document=json.dumps(data, indent=2, default=str),
                    pinned=hit.id in pinned,
                    why=why,
                )
            )
        return cards

    def _curation(self, text: str) -> Curation | None:
        """The exact-match curation for this search, the one pins and hides go to."""
        typed = words(text)
        if not typed:
            return None
        for row in Curation.objects.filter(
            index_name=self.index._meta.name,
            match_type=Curation.MatchType.EXACT,
            when_field="",
        ):
            if words(row.query) == typed:
                return row
        return None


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
        if (
            not words(text)
            or not document
            or action not in ("pin", "unpin", "hide", "unhide")
        ):
            raise PermissionDenied("Pin or hide needs a search and a result.")
        typed = words(text)
        curation = next(
            (
                row
                for row in Curation.objects.filter(
                    index_name=name, match_type=Curation.MatchType.EXACT, when_field=""
                )
                if words(row.query) == typed
            ),
            None,
        ) or Curation(
            index_name=name, query=" ".join(typed), match_type=Curation.MatchType.EXACT
        )
        pinned = [doc for doc in curation.pinned if doc != document]
        hidden = [doc for doc in curation.hidden if doc != document]
        if action == "pin":
            pinned.insert(0, document)
        elif action == "hide":
            hidden.append(document)
        curation.pinned, curation.hidden = pinned, hidden
        if not pinned and not hidden and not curation.redirect:
            if curation.pk:
                curation.delete()
        else:
            curation.save()
        said = {
            "pin": _("Pinned %(doc)s to the top for “%(q)s”."),
            "unpin": _("Unpinned %(doc)s for “%(q)s”."),
            "hide": _("Hid %(doc)s for “%(q)s”."),
            "unhide": _("%(doc)s shows again for “%(q)s”."),
        }[action]
        messages.success(request, said % {"doc": document, "q": text})
        return HttpResponseRedirect(back)
