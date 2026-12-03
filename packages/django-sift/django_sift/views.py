"""Class-based views for search pages and JSON endpoints, sync and async.

    class ArticleSearchView(SearchView):
        form_class = ArticleSearchForm
        template_name = "blog/search.html"
        paginate_by = 20

They build on Django's own mixins, so the usual hooks work: ``FormMixin``'s
``get_form_class()``, ``get_form_kwargs()``, ``get_initial()`` and
``get_prefix()``, and ``ListView``-style ``paginate_by``, ``get_paginate_by()``,
``paginator_class`` and ``page_kwarg``. The template gets ``form``,
``results``, ``hits``, ``page_obj`` (a Django ``Page``), ``paginator`` and
``is_paginated``, plus ``object_list`` with model instances when
``load_objects = True``. The ``Async*`` variants await the search.
"""

import html
from collections.abc import Collection, Sequence
from typing import Any, Literal, cast

from django.core.exceptions import ImproperlyConfigured
from django.core.paginator import Page, Paginator
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
)
from django.views.generic import View
from django.views.generic.base import TemplateResponseMixin
from django.views.generic.edit import FormMixin

from asgiref.sync import sync_to_async

from django_sift import analytics, managed_forms
from django_sift.forms import CLEAR, FacetField, SearchForm
from django_sift.throttling import ThrottleMixin
from sift.fields import Field
from sift.index import Index
from sift.query.cursor import InvalidCursor
from sift.query.facets import Bucket
from sift.query.nodes import Autocomplete
from sift.query.search import Search
from sift.query.spelling import Suggestion
from sift.results import Results

ALL_FIELDS = "__all__"


class SearchMixin(FormMixin):
    """Search handling shared by the HTML and JSON views.

    ``max_results`` caps how deep paging can go (page x page size), so a
    crafted ``?page=`` can't make the backend scan millions of rows.
    """

    paginate_by: int = 20
    paginator_class: type[Paginator] = Paginator
    page_kwarg: str = "page"
    max_results: int = 10_000
    noindex_filtered: bool = True
    """Ask search engines not to index filtered pages (``X-Robots-Tag:
    noindex``): there are endlessly many, and crawlers shouldn't spend a
    site's search capacity on them."""
    using: str | None = None
    index: type[Index] | None = None
    """Without a ``form_class``: search this index with its default form."""
    load_objects: bool = False
    filterset_class: type[Any] | None = None
    filterset: Any = None
    request: HttpRequest

    def get_form_class(self) -> type[SearchForm]:
        """``form_class``, or the index's default form, generated from its
        fields and adjustable in the admin (``managed_forms.default_form``)."""
        if self.form_class is None and self.index is not None:
            return managed_forms.default_form(self.index)
        return super().get_form_class()

    def get_form_kwargs(self) -> dict[str, Any]:
        """Bind to the query string: search forms are GET forms."""
        return {
            "initial": self.get_initial(),
            "prefix": self.get_prefix(),
            "data": self.request.GET,
        }

    def get_form(self, form_class: type[Any] | None = None) -> SearchForm:
        form = super().get_form(form_class)
        if not isinstance(form, SearchForm):
            raise ImproperlyConfigured(
                f"{type(self).__name__}.form_class must be a SearchForm subclass."
            )
        return form

    def get_paginate_by(self) -> int:
        return self.paginate_by

    def removal_redirect(self, form: SearchForm) -> HttpResponse | None:
        """After a ``sift_remove`` button: the clean URL of what's left, so
        the address can be shared and never carries the button."""
        if not form.removed:
            return None
        query = form.query().urlencode()
        return HttpResponseRedirect(self.request.path + (f"?{query}" if query else ""))

    def finish(self, form: SearchForm, response: HttpResponse) -> HttpResponse:
        if self.noindex_filtered and form.selected():
            response["X-Robots-Tag"] = "noindex"
        return response

    def get_base_search(self, form: SearchForm) -> Search[Any]:
        """The search before form fields apply: ``index.restrict()``ed to the request."""
        return form.index.search_for(self.request)

    def get_page_number(self) -> int:
        raw = self.request.GET.get(self.page_kwarg) or "1"
        if not raw.isdigit() or int(raw) < 1:
            raise Http404(f"Invalid page {raw!r}.")
        number = int(raw)
        if (number - 1) * self.get_paginate_by() >= self.max_results:
            raise Http404(
                f"Page {number} is beyond the first {self.max_results} results."
            )
        return number

    def get_filterset(self, search: Search[Any]) -> Any:
        """A ``filterset_class`` (django-filter, see ``contrib.filters``) over ``search``."""
        if self.filterset_class is None:
            return None
        return self.filterset_class(
            self.request.GET, search=search, request=self.request
        )

    def build_search(self, form: SearchForm) -> Search[Any]:
        """The base search with the form's fields and the filterset applied, unpaged."""
        search = form.get_search(self.get_base_search(form))
        self.filterset = self.get_filterset(search)
        if self.filterset is not None:
            search = self.filterset.search
        return search.using(self.using) if self.using else search

    def get_search(self, form: SearchForm) -> Search[Any]:
        return self.build_search(form).page(
            self.get_page_number(), size=self.get_paginate_by()
        )

    def check_page(self, results: Results[Any]) -> None:
        if results.page > results.num_pages:
            raise Http404(f"Page {results.page} is past the last page.")

    def get_paginator(self, count: int, per_page: int) -> Paginator:
        """A paginator over the total; the backend already returned the page itself."""
        return self.paginator_class(cast(Sequence[Any], range(count)), per_page)

    suggestion: Suggestion | None = None

    def after_search(self, results: Results[Any]) -> None:
        """Record the search (``SEARCH_ANALYTICS``) and, when it found nothing,
        look up a "did you mean" suggestion; both before rendering."""
        analytics.record(results)
        self.suggestion = results.suggest() if not results.total else None

    async def aafter_search(self, results: Results[Any]) -> None:
        await sync_to_async(analytics.record)(results)
        self.suggestion = await results.asuggest() if not results.total else None

    def get_search_context(
        self, form: SearchForm, results: Results[Any], objects: list[Any] | None
    ) -> dict[str, Any]:
        paginator = self.get_paginator(
            min(results.total, self.max_results), results.page_size
        )
        page = Page(
            objects if objects is not None else results.hits, results.page, paginator
        )
        context = {
            "form": form,
            "filterset": self.filterset,
            "results": results,
            "hits": results.hits,
            "page_obj": page,
            "paginator": paginator,
            "is_paginated": paginator.num_pages > 1,
            # "Did you mean": only when nothing was found (it's an extra query).
            "suggestion": self.suggestion,
        }
        if objects is not None:
            context["object_list"] = objects
        return self.get_context_data(**context)


class SearchView(ThrottleMixin, SearchMixin, TemplateResponseMixin, View):
    """Render search results with a template."""

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        if redirect := self.removal_redirect(form):
            return redirect
        results = self.get_search(form).execute()
        self.check_page(results)
        self.after_search(results)
        form.update_from(results)
        objects = results.objects() if self.load_objects else None
        return self.finish(
            form,
            self.render_to_response(self.get_search_context(form, results, objects)),
        )


class AsyncSearchView(SearchView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        if redirect := self.removal_redirect(form):
            return redirect
        results = await self.get_search(form).aexecute()
        self.check_page(results)
        await self.aafter_search(results)
        form.update_from(results)
        objects = await results.aobjects() if self.load_objects else None
        return self.finish(
            form,
            self.render_to_response(self.get_search_context(form, results, objects)),
        )


class SearchJsonView(ThrottleMixin, SearchMixin, View):
    """Results as JSON: hits, totals, paging, facets (with labels) and form errors.

    ``document_fields`` must name the document fields to return, or be
    ``"__all__"``, so internal fields are never published by accident.
    """

    document_fields: Collection[str] | Literal["__all__"] | None = None
    throttle_json = True

    def get_document_fields(self) -> Collection[str] | None:
        if self.document_fields is None:
            raise ImproperlyConfigured(
                f"{type(self).__name__} must set document_fields to a list of "
                'field names or "__all__".'
            )
        return None if self.document_fields == ALL_FIELDS else self.document_fields

    cursor_kwarg: str = "cursor"

    def build_search(self, form: SearchForm) -> Search[Any]:
        """The search, fetching only the published ``document_fields``."""
        search = super().build_search(form)
        fields = self.get_document_fields()
        return search.only(*fields) if fields else search

    def get_search(self, form: SearchForm) -> Search[Any]:
        """Page numbers as usual, or ``?cursor=`` for keyset pagination."""
        cursor = self.request.GET.get(self.cursor_kwarg)
        if not cursor:
            return super().get_search(form)
        search = self.build_search(form).page(1, size=self.get_paginate_by())
        try:
            search = search.after(cursor)
        except InvalidCursor as exc:
            raise Http404(str(exc)) from exc
        return search

    def get_json(self, form: SearchForm, results: Results[Any]) -> dict[str, Any]:
        data = results.to_json(self.get_document_fields())
        data["next_cursor"] = results.next_cursor
        data["suggestion"] = self.suggestion.text if self.suggestion else None
        for name, field in form.fields.items():
            source = getattr(getattr(field, "param", None), "field", None)
            if (
                isinstance(field, FacetField)
                and source is not None
                and source.name != name
                and source.name in data["facets"]
            ):
                # A grouped facet: keyed by the form's (and the URL's) name.
                data["facets"][name] = data["facets"].pop(source.name)
            if name in data["facets"] and isinstance(field, FacetField):
                buckets = results.facets[field.param.field.name].buckets
                element = getattr(field.index_field, "inner", field.index_field)
                # The widget's labels: a toggle's yes says what yes means.
                choices: Any = field.choices
                chosen = {str(key): str(label) for key, label in choices}
                for item, bucket in zip(data["facets"][name], buckets, strict=True):
                    item["value"] = field.param.json_value(element, bucket.value)
                    item["label"] = chosen.get(
                        field.param.key(bucket.value), field.label_for(bucket)
                    )
                    for kind in sorted(field.param.kinds() - {"label"}):
                        found = field.param.look(kind, bucket.value)
                        if found is not None:
                            item[kind] = found
        data["errors"] = form.errors.get_json_data() if form.is_bound else {}
        data["form"] = form.describe()
        # Each with ``remove``, the value of a ``sift_remove`` button that
        # drops it, and ``params``, the query without it.
        reset = (self.page_kwarg, self.cursor_kwarg)
        data["selected"] = [
            {
                "name": chip.name,
                "field": chip.field,
                "label": chip.label,
                "remove": chip.remove,
                "params": chip.params,
            }
            for chip in form.selected(reset=reset)
        ]
        data["clear"] = {"remove": CLEAR, "params": form.clear_filters(reset=reset)}
        if self.filterset is not None and self.filterset.is_bound:
            data["errors"] |= self.filterset.errors.get_json_data()
        return data

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        if redirect := self.removal_redirect(form):
            return redirect
        results = self.get_search(form).execute()
        self.check_page(results)
        self.after_search(results)
        form.update_from(results)
        return self.finish(form, JsonResponse(self.get_json(form, results)))


class AsyncSearchJsonView(SearchJsonView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        if redirect := self.removal_redirect(form):
            return redirect
        results = await self.get_search(form).aexecute()
        self.check_page(results)
        await self.aafter_search(results)
        form.update_from(results)
        return self.finish(form, JsonResponse(self.get_json(form, results)))


class FacetValuesView(ThrottleMixin, SearchMixin, View):
    """A search box over one facet's values, for facets too long to list.

    ``GET ?facet=brand&facet_q=ad`` plus the page's own search parameters
    returns ``{"facet": "brand", "values": [{"value", "label", "count"}]}``:
    the facet's values with a word starting with ``facet_q``, counted among
    the page's current matches. ``facet`` names a ``FacetField`` of
    ``form_class``; other fields can't be searched. Values are matched as
    indexed, not by their ``labels``.
    """

    facet_param: str = "facet"
    query_param: str = "facet_q"
    max_length: int = 100
    limit: int = 10
    search_throttle_scope: str | None = "autocomplete"
    throttle_json = True

    def get_facet(self, form: SearchForm) -> tuple[str, FacetField] | HttpResponse:
        name = self.request.GET.get(self.facet_param, "")
        field = form.fields.get(name)
        if not isinstance(field, FacetField):
            return JsonResponse(
                {"error": f"{self.facet_param} must name a facet of this search."},
                status=400,
            )
        return name, field

    def get_text(self) -> str | HttpResponse:
        text = self.request.GET.get(self.query_param, "").strip()
        if len(text) > self.max_length:
            return JsonResponse(
                {
                    "error": f"{self.query_param} is longer than {self.max_length} characters."
                },
                status=400,
            )
        return text

    def get_json(
        self, name: str, field: FacetField, buckets: Sequence[Bucket]
    ) -> dict[str, Any]:
        return {"facet": name, "values": field.param.describe_buckets(buckets)}

    def prepare(self) -> tuple[str, FacetField, str, Search[Any]] | HttpResponse:
        form = self.get_form()
        facet = self.get_facet(form)
        if isinstance(facet, HttpResponse):
            return facet
        text = self.get_text()
        if isinstance(text, HttpResponse):
            return text
        name, field = facet
        return name, field, text, self.build_search(form)

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        prepared = self.prepare()
        if isinstance(prepared, HttpResponse):
            return prepared
        name, field, text, search = prepared
        buckets = search.facet_values(field.index_field, text, size=self.limit)
        return JsonResponse(self.get_json(name, field, buckets))


class AsyncFacetValuesView(FacetValuesView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        prepared = self.prepare()
        if isinstance(prepared, HttpResponse):
            return prepared
        name, field, text, search = prepared
        buckets = await search.afacet_values(field.index_field, text, size=self.limit)
        return JsonResponse(self.get_json(name, field, buckets))


class AutocompleteView(ThrottleMixin, View):
    """Suggestions as you type: ``GET ?q=sea vi`` -> ``{"results": [{"id", "label"}]}``.

        class ArticleAutocomplete(AutocompleteView):
            index = ArticleIndex
            label_field = ArticleIndex.title

    Each suggestion has ``label`` (plain text) and ``highlighted`` (safe HTML
    with the typed words in ``<mark>``). Every word must match and the last
    one as a prefix (``sift.Autocomplete``),
    on the index's ``autocomplete=True`` fields. ``document_fields`` adds
    those fields of each document; nothing else is published. Queries shorter
    than ``min_length`` return no results; longer than ``max_length`` are a 400.
    """

    index: type[Index]
    label_field: Field[Any] | str
    document_fields: Collection[str] = ()
    search_throttle_scope: str | None = "autocomplete"
    throttle_json = True
    query_param: str = "q"
    min_length: int = 2
    max_length: int = 100
    limit: int = 10
    using: str | None = None

    def get_base_search(self) -> Search[Any]:
        """The search suggestions come from: ``index.restrict()``ed to the request."""
        return self.index.search_for(self.request)

    def label_name(self) -> str:
        return (
            self.label_field
            if isinstance(self.label_field, str)
            else self.label_field.name
        )

    def get_search(self, text: str) -> Search[Any]:
        search = (
            self.get_base_search()
            .query(Autocomplete(text))
            .highlight(self.index.get_field(self.label_name()))
            .only(self.label_name(), *self.document_fields)
            .page(1, size=self.limit)
        )
        return search.using(self.using) if self.using else search

    def get_text(self, request: HttpRequest) -> str | HttpResponse:
        text = request.GET.get(self.query_param, "").strip()
        if len(text) > self.max_length:
            return JsonResponse(
                {
                    "error": f"{self.query_param} is longer than {self.max_length} characters."
                },
                status=400,
            )
        return text

    def get_json(self, results: Results[Any] | None) -> dict[str, Any]:
        label = self.label_name()
        suggestions = []
        for hit in results or ():
            document = hit.to_json([label, *self.document_fields])["document"]
            text = document.pop(label)
            fragments = hit.highlights.get(label)
            suggestion = {
                "id": hit.id,
                "label": text,
                # Safe HTML: the label escaped, with the matched part in <mark>.
                "highlighted": fragments[0] if fragments else html.escape(str(text)),
            }
            if self.document_fields:
                suggestion["document"] = document
            suggestions.append(suggestion)
        return {"results": suggestions}

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        text = self.get_text(request)
        if isinstance(text, HttpResponse):
            return text
        if len(text) < self.min_length:
            return JsonResponse(self.get_json(None))
        return JsonResponse(self.get_json(self.get_search(text).execute()))


class AsyncAutocompleteView(AutocompleteView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        text = self.get_text(request)
        if isinstance(text, HttpResponse):
            return text
        if len(text) < self.min_length:
            return JsonResponse(self.get_json(None))
        return JsonResponse(self.get_json(await self.get_search(text).aexecute()))
