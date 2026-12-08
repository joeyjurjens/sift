"""A search page's suggestions: what the dropdown under its search box
shows as visitors type, set up with a live preview of the dropdown.

The preview runs the same code as ``AutocompleteView`` and draws the same
template, with the changes not saved yet, so what the admin sees is what
visitors get (in the console's colours rather than the site's). Saving
goes through ``django_sift.configuration.changes``.
"""

from typing import Any

from django.contrib import messages
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.utils.translation import gettext as _

from django_sift.configuration import changes
from django_sift.console import access
from django_sift.console.base import console_search
from django_sift.console.editors.suggestions import SuggestionsEditor, numbers
from django_sift.console.relevance import sample_text
from django_sift.console.search_pages import SearchPageBuilder
from django_sift.forms.managed import ManagedForm
from django_sift.suggestions import dropdown, searches
from django_sift.suggestions.definition import SHOW_LABELS, Suggestions, suggestions_for
from python_sift.exceptions import SiftError

TYPED = 100
"""The most text the preview takes, as the view does."""


def preview_dropdown(
    managed: ManagedForm, request: HttpRequest, text: str, suggestions: Suggestions
) -> dict[str, Any]:
    """The dropdown visitors get for ``text`` with ``suggestions``: as
    ``AutocompleteView`` puts it together, on the console's partition."""
    index = managed.index
    text = text.strip()[:TYPED]
    if not text:
        return {"dropdown": dropdown.Dropdown(text), "text": text}
    found = searches.suggested_searches(
        index._meta.name, searches.normalise(text), suggestions.searches
    )
    try:
        results = (
            dropdown.items_search(console_search(index, request), suggestions, text)
            .cache(False)
            .execute()
            if suggestions.items
            else None
        )
    except (SiftError, ValueError, TypeError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}", "text": text}
    return {
        "dropdown": dropdown.build(
            index,
            suggestions,
            text,
            searches=found,
            results=results,
            typed=searches.normalise(text),
        ),
        "text": text,
    }


class SuggestionsPage(SearchPageBuilder):
    tab = "forms"
    template_name = "sift/console/forms/suggestions.html"
    edit_permissions = access.EDIT_SUGGESTIONS

    def get(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        return self._suggestions_page(request, managed, SuggestionsEditor(managed))

    def post(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        if "reset" in request.POST:
            changes.reset_suggestions(managed)
            messages.success(
                request,
                _("The suggestions of %(page)s are as your developer set them up.")
                % {"page": managed.title},
            )
            return HttpResponseRedirect(self.host.url("form_suggestions", name, key))
        editor = SuggestionsEditor(managed, request.POST)
        if editor.is_valid():
            try:
                editor.save()
            except changes.ChangeError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(
                    request,
                    _("Saved the suggestions of %(page)s.") % {"page": managed.title},
                )
                return HttpResponseRedirect(
                    self.host.url("form_suggestions", name, key)
                )
        else:
            messages.error(request, _("Some settings need a look; nothing was saved."))
        return self._suggestions_page(request, managed, editor)

    def _suggestions_page(
        self, request: HttpRequest, managed: ManagedForm, editor: SuggestionsEditor
    ) -> HttpResponse:
        context = self.context(request)
        name = self.index._meta.name
        sample = sample_text(self.index, request)
        typed = sample[:4] if len(sample) > 5 else sample
        context.update(
            title=_("Search suggestions · %(page)s") % {"page": managed.title},
            chosen=managed,
            editor=editor,
            shows=[(show.value, label) for show, label in SHOW_LABELS.items()],
            numbers=numbers(self.index),
            can_edit=access.has_perm(request, *access.EDIT_SUGGESTIONS),
            pages_url=self.host.url("forms", name),
            page_url=self.host.url("form", name, managed.key),
            suggestions_url=self.host.url("form_suggestions", name, managed.key),
            preview_url=self.host.url("form_suggestions_preview", name, managed.key),
            try_url=f"{self.host.url('search', name)}?sift_form={managed.key}",
            typed=typed,
            preview=preview_dropdown(
                managed, request, typed, suggestions_for(managed.form_class)
            ),
        )
        return self.respond(request, context)


class SuggestionsPreview(SearchPageBuilder):
    """The dropdown for some text: GET with the saved suggestions (the
    search preview's search box), POST with the editor's as they stand.
    An HTML fragment."""

    template_name = "sift/console/forms/suggestions_preview.html"
    edit_permissions = ()

    def get(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        preview = preview_dropdown(
            managed,
            request,
            request.GET.get("q", ""),
            suggestions_for(managed.form_class),
        )
        return TemplateResponse(request, self.template_name, {"preview": preview})

    def post(self, request: HttpRequest, name: str, key: str) -> HttpResponse:
        managed = self.managed()
        editor = SuggestionsEditor(managed, request.POST)
        text = request.POST.get("sift_typed", "")
        if editor.is_valid():
            preview = preview_dropdown(managed, request, text, editor.tried())
        else:
            preview = {
                "error": _("Fix the marked settings to preview them."),
                "text": text,
            }
        return TemplateResponse(request, self.template_name, {"preview": preview})
