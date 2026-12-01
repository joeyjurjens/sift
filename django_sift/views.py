"""Class-based views for search pages and JSON endpoints, sync and async.

    class ArticleSearchView(SearchView):
        form_class = ArticleSearchForm
        template_name = "blog/search.html"
        paginate_by = 20

The template gets ``form``, ``results``, ``hits``, ``page_obj`` (a Django
``Page``), ``paginator`` and ``is_paginated``, plus ``object_list`` with the
model instances when ``load_objects = True``. The ``Async*`` variants have
async handlers and await the search, for ASGI deployments.
"""

from collections.abc import Sequence
from typing import Any, cast

from django.core.paginator import Page, Paginator
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.views.generic import View
from django.views.generic.base import ContextMixin, TemplateResponseMixin

from .core.results import Results
from .core.search import Search
from .forms import FacetField, SearchForm


class SearchMixin(ContextMixin):
    form_class: type[SearchForm]
    paginate_by: int = 20
    page_kwarg: str = "page"
    using: str | None = None
    load_objects: bool = False
    request: HttpRequest

    def get_form(self) -> SearchForm:
        return self.form_class(data=self.request.GET)

    def get_base_search(self, form: SearchForm) -> Search[Any]:
        """The search before form fields apply; override to scope it (user, site...)."""
        return form.index.search()

    def get_page_number(self) -> int:
        raw = self.request.GET.get(self.page_kwarg) or "1"
        try:
            number = int(raw)
        except ValueError:
            raise Http404(f"Invalid page {raw!r}.") from None
        if number < 1:
            raise Http404(f"Invalid page {raw!r}.")
        return number

    def get_search(self, form: SearchForm) -> Search[Any]:
        search = form.get_search(self.get_base_search(form)).page(
            self.get_page_number(), size=self.paginate_by
        )
        return search.using(self.using) if self.using else search

    def check_page(self, results: Results[Any]) -> None:
        if results.page > results.num_pages:
            raise Http404(f"Page {results.page} is past the last page.")

    def get_page(self, results: Results[Any], objects: list[Any] | None) -> Page:
        """A real Django ``Page``, so existing pagination templates work."""
        # The paginator only needs the count; the page holds the actual hits.
        paginator: Paginator[Any] = Paginator(
            cast(Sequence[Any], range(results.total)), results.page_size
        )
        return Page(
            objects if objects is not None else results.hits, results.page, paginator
        )

    def get_search_context(
        self, form: SearchForm, results: Results[Any], objects: list[Any] | None
    ) -> dict[str, Any]:
        page = self.get_page(results, objects)
        context = {
            "form": form,
            "results": results,
            "hits": results.hits,
            "page_obj": page,
            "paginator": page.paginator,
            "is_paginated": results.num_pages > 1,
        }
        if objects is not None:
            context["object_list"] = objects
        return self.get_context_data(**context)


class SearchView(SearchMixin, TemplateResponseMixin, View):
    """Render search results with a template."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        results = self.get_search(form).execute()
        self.check_page(results)
        form.update_from(results)
        objects = results.objects() if self.load_objects else None
        return self.render_to_response(self.get_search_context(form, results, objects))


class AsyncSearchView(SearchView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        results = await self.get_search(form).aexecute()
        self.check_page(results)
        form.update_from(results)
        objects = await results.aobjects() if self.load_objects else None
        return self.render_to_response(self.get_search_context(form, results, objects))


class SearchJsonView(SearchMixin, View):
    """Results as JSON: hits, totals, paging, facets (with labels) and form errors."""

    def get_json(self, form: SearchForm, results: Results[Any]) -> dict[str, Any]:
        data = results.to_json()
        for name, field in form.fields.items():
            if name in data["facets"] and isinstance(field, FacetField):
                buckets = results.facets[name].buckets
                for item, bucket in zip(data["facets"][name], buckets, strict=True):
                    item["label"] = field.label_for(bucket)
        data["errors"] = form.errors.get_json_data() if form.is_bound else {}
        return data

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        results = self.get_search(form).execute()
        self.check_page(results)
        form.update_from(results)
        return JsonResponse(self.get_json(form, results))


class AsyncSearchJsonView(SearchJsonView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        results = await self.get_search(form).aexecute()
        self.check_page(results)
        form.update_from(results)
        return JsonResponse(self.get_json(form, results))
