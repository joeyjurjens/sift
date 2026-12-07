"""JSON the console's field editors fetch as they're edited: a preview of the
setting as it stands, and suggestions to start from."""

import json
from typing import Any, ClassVar

from django.http import HttpRequest, HttpResponse, JsonResponse

from django_sift import configuration
from django_sift.configuration import changes
from django_sift.console.base import IndexPage
from django_sift.console.previews import buckets, value_groups
from python_sift.exceptions import ConfigurationError, FieldError, SiftError
from python_sift.schema.fields import Field


class FieldEditorApi(IndexPage):
    """``?field=&<key>=[...]`` previews the setting for that field on a
    backend (``&backend=``, else the index's first); ``&suggest=1`` gives
    suggestions instead. Subclasses say which fields fit and how to
    preview and suggest."""

    key: ClassVar[str]
    """The setting's query parameter, and the suggestions' key."""
    unfit: ClassVar[str]
    """The error for a field the setting doesn't fit."""

    def fits(self, declared: Field[Any]) -> bool:
        raise NotImplementedError

    def refusal(self, declared: Field[Any]) -> JsonResponse | None:
        """Why the editor can't preview a field that fits, said to the editor."""
        return None

    def preview(self, declared: Field[Any], raw: Any, backend: str) -> dict[str, Any]:
        raise NotImplementedError

    def suggest(self, declared: Field[Any], backend: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def get(self, request: HttpRequest, name: str) -> HttpResponse:
        declared = self.index.get_fields().get(request.GET.get("field", ""))
        if declared is None or not self.fits(declared):
            return JsonResponse({"error": self.unfit}, status=400)
        aliases = list(self.index._meta.backends)
        backend = request.GET.get("backend") or aliases[0]
        if backend not in aliases:
            return JsonResponse({"error": f"{name} isn't on {backend}."}, status=400)
        refused = self.refusal(declared)
        if refused is not None:
            return refused
        try:
            if request.GET.get("suggest"):
                return JsonResponse({self.key: self.suggest(declared, backend)})
            raw = json.loads(request.GET.get(self.key) or "[]")
            return JsonResponse(self.preview(declared, raw, backend))
        except (
            ValueError,
            TypeError,
            ConfigurationError,
            FieldError,
        ) as exc:  # bad input, said in the editor
            return JsonResponse({"error": str(exc)}, status=400)
        except SiftError as exc:  # the engine: shown, the editor still works
            return JsonResponse({"error": f"{type(exc).__name__}: {exc}"}, status=502)


class BucketsApi(FieldEditorApi):
    key = "buckets"
    unfit = "Not a number or date field."

    def fits(self, declared: Field[Any]) -> bool:
        return configuration.can_have_buckets(declared)

    def refusal(self, declared: Field[Any]) -> JsonResponse | None:
        if declared.facetable:
            return None
        return JsonResponse(
            {
                "error": f"{declared.name} isn't a facet yet, and buckets count "
                "facet values: set Facet to Yes and save, then the counts "
                "show here.",
                "needs_facet": True,
            },
            status=409,
        )

    def preview(self, declared: Field[Any], raw: Any, backend: str) -> dict[str, Any]:
        checked = changes.checked_buckets(declared, raw)
        return buckets.preview(
            self.index, self.request, declared.name, checked, backend
        )

    def suggest(self, declared: Field[Any], backend: str) -> list[dict[str, Any]]:
        return buckets.suggest(self.index, self.request, declared.name, backend)


class GroupsApi(FieldEditorApi):
    key = "groups"
    unfit = "Not a keyword field."

    def fits(self, declared: Field[Any]) -> bool:
        return changes.can_have_groups(declared)

    def preview(self, declared: Field[Any], raw: Any, backend: str) -> dict[str, Any]:
        checked = changes.checked_groups(self.index, declared, raw)
        return value_groups.preview(
            self.index, self.request, declared.name, checked, backend
        )

    def suggest(self, declared: Field[Any], backend: str) -> list[dict[str, Any]]:
        return value_groups.suggest(self.index, self.request, declared.name, backend)
