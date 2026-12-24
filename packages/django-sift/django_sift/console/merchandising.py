"""Merchandising: hand-picked results for searches (``models.Curation``).

A list of the index's curations, with what each does and when, and a page
per curation: the search it's for, documents pinned to the top (in order)
or hidden, found by searching for them rather than typing ids, and a
schedule for campaigns. The page previews the results visitors get with
the curation as it stands, saved or not (``rewrites.trying_curation``).
Saving applies at once, without a rebuild.
"""

from dataclasses import dataclass
from typing import Any

from django import forms
from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from django_sift.configuration import rewrites
from django_sift.console import access
from django_sift.console.base import IndexPage, console_search, index_title
from django_sift.console.controls import SwitchField
from django_sift.console.search_preview import title_field
from django_sift.models import Curation, RankingRule
from python_sift.exceptions import SiftError
from python_sift.query import curation as core
from python_sift.query.nodes import DocumentIds
from python_sift.text.words import words

PREVIEW_SIZE = 12
FOUND_SIZE = 8


def _title_of(hit: Any, title: str | None) -> str:
    value = hit.doc._data.get(title) if title else None
    return str(value) if value else hit.id


def _ids(text: str) -> list[str]:
    """Ids one per line (or comma-separated), in order, without repeats."""
    found = [item.strip() for line in text.splitlines() for item in line.split(",")]
    return list(dict.fromkeys(item for item in found if item))


class IdLinesField(forms.Field):
    """A list of document ids, edited one per line (or comma-separated)."""

    widget = forms.Textarea(attrs={"rows": 4, "cols": 40})

    def prepare_value(self, value: Any) -> str:
        if isinstance(value, list | tuple):
            return "\n".join(str(item) for item in value)
        return value or ""

    def to_python(self, value: Any) -> list[str]:
        if isinstance(value, list | tuple):
            return [str(item) for item in value]
        items = (
            item.strip()
            for line in str(value or "").splitlines()
            for item in line.split(",")
        )
        return list(dict.fromkeys(item for item in items if item))


class CurationForm(forms.ModelForm):
    enabled = SwitchField(initial=True)
    pinned = IdLinesField(
        required=False,
        label=gettext_lazy("Pinned items"),
        help_text=gettext_lazy(
            "The ids of the items shown first, in this order, one per line. They "
            "show only when they also match the visitor's filters."
        ),
    )
    hidden = IdLinesField(
        required=False,
        label=gettext_lazy("Hidden items"),
        help_text=gettext_lazy(
            "The ids of the items left out of the results, one per line."
        ),
    )

    class Meta:
        model = Curation
        fields = [
            "query",
            "match_type",
            "when_field",
            "when_value",
            "redirect",
            "pinned",
            "hidden",
            "enabled",
            "active_from",
            "active_until",
            "note",
        ]
        widgets = {
            "active_from": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "active_until": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
            "match_type": forms.RadioSelect,
        }

    def __init__(
        self, *args: Any, index_name: str, index: Any = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self.instance.index_name = index_name
        if index is not None:
            # Fields a page can be narrowed to one value of: filterable ones.
            self.fields["when_field"] = forms.ChoiceField(
                label=self.fields["when_field"].label,
                help_text=self.fields["when_field"].help_text,
                required=False,
                choices=[
                    ("", gettext_lazy("Wherever the search is")),
                    *(
                        (name, declared.display_label)
                        for name, declared in index.public_fields().items()
                        if declared.filterable and declared.type_name == "keyword"
                    ),
                ],
            )
        self.fields["when_value"].widget.attrs["placeholder"] = gettext_lazy(
            "Its value, e.g. travel"
        )
        for name in ("active_from", "active_until"):
            moment = self.fields[name]
            assert isinstance(moment, forms.DateTimeField)
            moment.input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S"]

    def clean(self) -> dict[str, Any]:
        """One curation per search, match and place: a second would fight
        the first."""
        cleaned = super().clean() or {}
        typed = words(cleaned.get("query") or "")
        match = cleaned.get("match_type") or Curation.MatchType.EXACT
        where = (cleaned.get("when_field") or "", cleaned.get("when_value") or "")
        others = Curation.objects.filter(
            index_name=self.instance.index_name,
            match_type=match,
            when_field=where[0],
            when_value=where[1],
        ).exclude(pk=self.instance.pk)
        if any(words(other.query) == typed for other in others):
            self.add_error(
                "query",
                _("There are pinned results for this already; change those instead."),
            )
        return cleaned

    def draft(self) -> core.Curation:
        """The curation as the form stands, for the preview."""
        data = self.cleaned_data if hasattr(self, "cleaned_data") else {}
        query = data.get("query") or self.data.get("query", "")
        match = data.get("match_type") or self.data.get("match_type") or "exact"
        field = str(self.data.get("when_field", "") or "")
        value = str(self.data.get("when_value", "") or "").strip()
        return core.Curation(
            str(query),
            core.MatchType(match),
            tuple(_ids(self.data.get("pinned", ""))),
            tuple(_ids(self.data.get("hidden", ""))),
            (field, value) if field and value else None,
        )

    def redirect(self) -> str:
        return str(self.data.get("redirect", "") or "").strip()


@dataclass
class CurationRow:
    curation: Curation
    status: str
    """``active``, ``scheduled``, ``ended`` or ``off``."""
    url: str


def status_of(row: Curation | RankingRule, now: Any) -> str:
    if not row.enabled:
        return "off"
    if row.active_until and row.active_until <= now:
        return "ended"
    if row.active_from and row.active_from > now:
        return "scheduled"
    return "active"


def titles(index: Any, request: HttpRequest, ids: list[str]) -> dict[str, str]:
    """The documents' titles by id, for showing pinned and hidden ones."""
    title = title_field(index)
    if not ids or title is None:
        return {}
    try:
        results = (
            console_search(index, request)
            .filter(DocumentIds(tuple(ids)))
            .without_rewrites()
            .page(1, size=len(ids))
            .cache(False)
            .execute()
        )
    except (SiftError, ValueError, TypeError):
        return {}
    return {hit.id: _title_of(hit, title) for hit in results.hits}


class Merchandising(IndexPage):
    tab = "merchandising"
    template_name = "sift/console/merchandising/list.html"
    permissions = access.VIEW_CURATIONS

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        now = timezone.now()
        rows = [
            CurationRow(
                row, status_of(row, now), self.host.url("curation", name, row.pk)
            )
            for row in Curation.objects.filter(index_name=name).order_by("query")
        ]
        context.update(
            title=_("Pinned results · %(index)s") % {"index": index_title(self.index)},
            rows=rows,
            can_edit=access.has_perm(request, *access.CURATE),
            new_url=self.host.url("curation_new", name),
        )
        return self.respond(request, context)


class CurationPage(IndexPage):
    tab = "merchandising"
    template_name = "sift/console/merchandising/page.html"
    permissions = access.VIEW_CURATIONS
    edit_permissions = access.CURATE

    def setup(self, request: HttpRequest, *args: Any, **kwargs: Any) -> None:
        super().setup(request, *args, **kwargs)
        self.pk = kwargs.get("pk")

    def curation(self) -> Curation:
        if self.pk is None:
            return Curation(
                index_name=self.index._meta.name, query=self.request.GET.get("q", "")
            )
        found = Curation.objects.filter(
            index_name=self.index._meta.name, pk=self.pk
        ).first()
        if found is None:
            raise Http404(f"No curation {self.pk} for {self.index._meta.name}.")
        return found

    def get(
        self, request: HttpRequest, name: str, pk: int | None = None
    ) -> HttpResponse:
        form = CurationForm(instance=self.curation(), index_name=name, index=self.index)
        return self._page(request, form)

    def post(
        self, request: HttpRequest, name: str, pk: int | None = None
    ) -> HttpResponse:
        found = self.curation()
        if request.POST.get("action") == "delete" and found.pk:
            found.delete()
            messages.success(
                request,
                _("Deleted the pinned results for %(q)s.") % {"q": found.described},
            )
            return HttpResponseRedirect(self.host.url("merchandising", name))
        form = CurationForm(
            request.POST, instance=found, index_name=name, index=self.index
        )
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                _("Saved the pinned results for %(q)s.") % {"q": saved.described},
            )
            return HttpResponseRedirect(self.host.url("curation", name, saved.pk))
        return self._page(request, form)

    def _page(self, request: HttpRequest, form: CurationForm) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        instance = form.instance
        pinned = _ids(form["pinned"].field.prepare_value(form["pinned"].value()) or "")
        hidden = _ids(form["hidden"].field.prepare_value(form["hidden"].value()) or "")
        known = titles(self.index, request, [*pinned, *hidden])
        context.update(
            title=_("Pinned results · %(index)s") % {"index": index_title(self.index)},
            form=form,
            curation=instance,
            status=status_of(instance, timezone.now()) if instance.pk else "",
            pinned=[{"id": doc, "title": known.get(doc, "")} for doc in pinned],
            hidden=[{"id": doc, "title": known.get(doc, "")} for doc in hidden],
            can_edit=access.has_perm(request, *access.CURATE),
            list_url=self.host.url("merchandising", name),
            preview_url=self.host.url("curation_preview", name),
            find_url=self.host.url("curation_find", name),
            preview=preview(
                self.index,
                request,
                instance.pk,
                form.draft() if form.is_bound else _saved(instance),
                form.redirect() if form.is_bound else instance.redirect,
            ),
        )
        return self.respond(request, context)


def _saved(row: Curation) -> core.Curation:
    return core.Curation(
        row.query,
        core.MatchType(row.match_type),
        tuple(row.pinned),
        tuple(row.hidden),
        (row.when_field, row.when_value) if row.when_field else None,
    )


def preview(
    index: Any,
    request: HttpRequest,
    pk: int | None,
    draft: core.Curation,
    redirect: str = "",
) -> dict[str, Any]:
    """The first results where the curation applies (its search, on its
    value's pages), with the curation as ``draft`` says, saved or not, as
    if it were active now."""
    if redirect:
        return {"redirect": redirect, "query": draft.query}
    title = title_field(index)
    text = draft.query
    search = console_search(index, request)
    if text.strip():
        search = search.query(text)
    if draft.when is not None:
        field, value = draft.when
        declared = index.public_fields().get(field)
        if declared is None or not declared.filterable:
            return {
                "error": _("Visitors can't narrow results by %(field)s.")
                % {"field": field}
            }
        search = search.filter(declared == value)
    try:
        with rewrites.trying_curation(index._meta.name, pk, draft):
            results = search.page(1, size=PREVIEW_SIZE).cache(False).execute()
    except (SiftError, ValueError, TypeError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    pinned = set(draft.pinned)
    return {
        "query": text,
        "when": draft.when,
        "total": results.total,
        "hidden": len(draft.hidden),
        "hits": [
            {
                "id": hit.id,
                "title": _title_of(hit, title),
                "pinned": hit.id in pinned,
            }
            for hit in results.hits
        ],
    }


class CurationPreview(IndexPage):
    """The curation page's preview from its fields as they stand: an HTML fragment."""

    tab = "merchandising"
    template_name = "sift/console/merchandising/preview.html"
    permissions = access.VIEW_CURATIONS

    def post(self, request: HttpRequest, name: str) -> HttpResponse:
        pk = request.POST.get("pk") or None
        form = CurationForm(request.POST, index_name=name, index=self.index)
        form.is_valid()
        result = preview(
            self.index,
            request,
            int(pk) if pk and pk.isdigit() else None,
            form.draft(),
            form.redirect(),
        )
        return TemplateResponse(request, self.template_name, {"preview": result})


class CurationFind(IndexPage):
    """Documents to pin or hide, found by searching: an HTML fragment."""

    tab = "merchandising"
    template_name = "sift/console/merchandising/found.html"
    permissions = access.VIEW_CURATIONS

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        text = request.GET.get("q", "").strip()[:100]
        title = title_field(self.index)
        found: list[dict[str, str]] = []
        error = ""
        if text:
            try:
                # Without curations: a hidden document must stay findable.
                results = (
                    console_search(self.index, request)
                    .query(text)
                    .without_rewrites()
                    .page(1, size=FOUND_SIZE)
                    .cache(False)
                    .execute()
                )
                found = [
                    {"id": hit.id, "title": _title_of(hit, title)}
                    for hit in results.hits
                ]
            except (SiftError, ValueError, TypeError) as exc:
                error = str(exc)
        return TemplateResponse(
            request, self.template_name, {"found": found, "text": text, "error": error}
        )
