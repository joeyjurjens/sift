"""Search pages: the forms visitors search with, and a builder per page.

A search page is a managed form (``django_sift.forms.managed``): its code decides the
entries, and the builder adjusts them on top (order, labels, what shows,
facet sizes, buckets, value groups, widgets and their options) and adds
filters on other fields. The builder previews the page's filters as they
stand, saved or not, with real values and counts from the engine, so the
effect of a change is visible before saving it. Changes apply at once on
saving, without a rebuild.

Saving goes through ``django_sift.configuration.changes``, as the assistant's tools do.
"""

from typing import Any

from django.contrib import messages
from django.db import transaction
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    QueryDict,
)
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _

from django_sift.configuration import changes
from django_sift.console import access
from django_sift.console.base import IndexPage, console_search, index_title
from django_sift.console.editors.form_entries import FormEditor
from django_sift.console.editors.form_picking import PickingEditor
from django_sift.console.editors.form_rules import RuleEditor
from django_sift.forms import FacetField, QueryField, SortField
from django_sift.forms.managed import ManagedForm, forms_for, managed_form, trying
from django_sift.models import FormSetting
from python_sift.exceptions import SiftError


def _code_path(managed: ManagedForm) -> str:
    return f"{managed.form_class.__module__}.{managed.form_class.__qualname__}"


class SearchPages(IndexPage):
    tab = "forms"
    template_name = "sift/console/forms/list.html"

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        context = self.context(request)
        pages = []
        for managed in forms_for(self.index):
            form = managed.form_class()
            adjusted = FormSetting.objects.filter(form=managed.key)
            pages.append(
                {
                    "title": managed.title,
                    "key": managed.key,
                    "default": managed.default,
                    "code": _code_path(managed),
                    "entries": [str(bound.label) for bound in form],
                    # Filters added here, and the code's entries adjusted here.
                    "added": adjusted.exclude(field="").count(),
                    "changed": adjusted.filter(field="").count(),
                    "url": self.host.url("form", name, managed.key),
                }
            )
        context.update(
            title=_("Search pages · %(index)s") % {"index": index_title(self.index)},
            pages=pages,
        )
        return self.respond(request, context)


class SearchPageBuilder(IndexPage):
    tab = "forms"
    template_name = "sift/console/forms/page.html"
    edit_permissions = access.EDIT_FORMS

    def setup(self, request: HttpRequest, *args: Any, **kwargs: Any) -> None:
        super().setup(request, *args, **kwargs)
        self.key = kwargs["key"]

    def managed(self) -> ManagedForm:
        found = managed_form(self.index, self.key)
        if found is None:
            raise Http404(f"No search page {self.key!r} for {self.index._meta.name}.")
        return found

    def get(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        return self._page(
            request,
            managed,
            FormEditor(managed),
            RuleEditor(managed),
            PickingEditor(managed),
        )

    def post(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        editor = FormEditor(managed, request.POST)
        rules = RuleEditor(managed, request.POST)
        picking = PickingEditor(managed, request.POST)
        # Each validates, so each marks its own mistakes.
        valid = editor.is_valid()
        valid = rules.is_valid() and valid
        valid = picking.is_valid() and valid
        if valid:
            try:
                with transaction.atomic():
                    added = editor.save()
                    rules.save()
                    picking.save()
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                message = _("Saved %(page)s.") % {"page": managed.title}
                if added:
                    message += " " + _("Added: %(names)s.") % {
                        "names": ", ".join(added)
                    }
                messages.success(request, message)
                return HttpResponseRedirect(self.host.url("form", name, key))
        else:
            messages.error(request, _("Some entries need a look; nothing was saved."))
        return self._page(request, managed, editor, rules, picking)

    def _page(
        self,
        request: HttpRequest,
        managed: ManagedForm,
        editor: FormEditor,
        rules: RuleEditor,
        picking: PickingEditor,
    ) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        context.update(
            title=f"{managed.title} · {index_title(self.index)}",
            chosen=managed,
            editor=editor,
            rules=rules,
            picking=picking,
            can_edit=access.has_perm(request, *access.EDIT_FORMS),
            code_path=_code_path(managed),
            pages_url=self.host.url("forms", name),
            page_url=self.host.url("form", name, managed.key),
            suggestions_url=self.host.url("form_suggestions", name, managed.key),
            buckets_url=self.host.url("buckets", name),
            preview_url=self.host.url("form_preview", name, managed.key),
            try_url=f"{self.host.url('search', name)}?sift_form={managed.key}",
            preview=page_preview(managed, request),
        )
        return self.respond(request, context)


class SearchPagePreview(SearchPageBuilder):
    """The builder's preview of the page's filters, from the builder's
    fields as they stand (POST) or as saved (GET): an HTML fragment."""

    template_name = "sift/console/forms/preview.html"
    edit_permissions = ()

    def get(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        return TemplateResponse(
            request,
            self.template_name,
            {"preview": page_preview(self.managed(), request)},
        )

    def post(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        editor = FormEditor(managed, request.POST)
        rules = RuleEditor(managed, request.POST)
        picking = PickingEditor(managed, request.POST)
        tried = QueryDict(request.POST.get("sift_preview", ""))
        about = QueryDict(request.POST.get("sift_about", ""))
        if not editor.is_valid() or not rules.is_valid() or not picking.is_valid():
            preview = {"error": _("Fix the marked entries to preview them.")}
        else:
            with trying(managed.key, editor.tried(), rules.tried(), picking.tried()):
                preview = page_preview(managed, request, tried, about.dict())
        return TemplateResponse(request, self.template_name, {"preview": preview})


def page_preview(
    managed: ManagedForm,
    request: HttpRequest,
    data: QueryDict | None = None,
    about: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The page's filters as visitors see them, each with its values and
    counts from the engine; ``data`` is what's ticked and typed in the
    preview, as a page's query string, and ``about`` what the page is
    about (the form's context), for trying rules."""
    query = data if data is not None else QueryDict()
    form = managed.form_class(data=query, context=about or {})
    for field in form.fields.values():
        if isinstance(field, FacetField):
            # The builder shows every facet, empty ones too, to place them.
            field.hide_empty = False
    try:
        results = (
            form.apply_to(console_search(managed.index, request)).cache(False).execute()
        )
    except (SiftError, ValueError, TypeError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}", "form": form}
    form.update_from(results)
    entries = []
    for bound in form:
        field = bound.field
        if isinstance(field, QueryField):
            kind = "search"
            # Its label is hidden in the narrow preview: say what the box is.
            field.widget.attrs.setdefault(
                "placeholder", str(bound.label or _("Search"))
            )
        elif isinstance(field, FacetField):
            kind = "facet"
        elif isinstance(field, SortField):
            kind = "sort"
        else:
            kind = "other"
        entries.append({"kind": kind, "field": bound})
    return {
        "form": form,
        "entries": entries,
        "total": results.total,
        # Anything ticked or typed in the preview; sorting isn't filtering.
        "filtered": any(
            value
            for name, values in query.lists()
            if not isinstance(form.fields.get(name), SortField)
            for value in values
        ),
    }
