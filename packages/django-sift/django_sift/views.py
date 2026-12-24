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

import asyncio
import hashlib
from collections.abc import Collection, Sequence
from typing import Any, Literal, cast

from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.paginator import Page, Paginator
from django.http import (
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    JsonResponse,
)
from django.middleware.csrf import CsrfViewMiddleware
from django.template.response import TemplateResponse
from django.utils.cache import patch_vary_headers
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import View
from django.views.generic.base import TemplateResponseMixin
from django.views.generic.edit import FormMixin

from asgiref.sync import sync_to_async

from django_sift.forms import CLEAR, FacetField, SearchForm
from django_sift.forms.managed import default_form, meta_of
from django_sift.searching import (
    FallbackMixin,
    SearchRequest,
    asuggestion_for,
    facet_values_json,
    page_number,
    suggestion_for,
)
from django_sift.signals import conversion_recorded, result_clicked, search_performed
from django_sift.suggestions import dropdown
from django_sift.suggestions import searches as searches_module
from django_sift.suggestions.definition import Suggestions, suggestions_for
from django_sift.suggestions.dropdown import Dropdown
from django_sift.throttling import ThrottleMixin
from python_sift.backends.base.steps import arun, run
from python_sift.exceptions import InvalidCursor
from python_sift.query.search import Search
from python_sift.query.spelling import Suggestion
from python_sift.results import Bucket, Hit, Results
from python_sift.schema.index import Index

ALL_FIELDS = "__all__"


SETTLED = "sift_settled"
"""A beacon's field: the search in the query string settled while typing."""
CLICK = "sift_click"
"""A click beacon's field: the clicked result's position, 1 for the first."""
HIT = "sift_hit"
"""A click beacon's field: the clicked result's id, remembered for conversions."""
CONVERT = "sift_convert"
"""A beacon's field: a conversion kind counted at once, from a button on a result."""
CLICK_SCOPE = "click"
MAX_POSITION = 1000
MAX_DOCUMENT_ID = 200


class SearchMixin(FallbackMixin, FormMixin):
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
    follow_redirects: bool = True
    """Send searches the admin redirects (a curation's "redirect to") to
    their page; JSON views answer ``{"redirect": url}`` instead."""
    form_context: dict[str, Any] = {}  # noqa: RUF012 - read, never changed
    """What every page of this view is about, e.g. ``{"topic": "travel"}``,
    for the admin's rules on the form."""
    index: type[Index] | None = None
    """Without a ``form_class``: search this index with its default form."""
    load_objects: bool = False
    send_search_signals: bool = True
    """Send ``search_performed``, and ``result_clicked`` and
    ``conversion_recorded`` for this view's beacons
    (``django_sift.signals``). False for searches that aren't a visitor's,
    such as an editors' tool or a page a monitor polls, so analytics never
    record them; the beacons are then answered and ignored."""
    filterset_class: type[Any] | None = None
    filterset: Any = None
    request: HttpRequest

    def get_form_class(self) -> type[SearchForm]:
        """``form_class``, or the index's default form, generated from its
        fields and adjustable in the admin (``default_form``)."""
        if self.form_class is None and self.index is not None:
            return default_form(self.index)
        return super().get_form_class()

    def get_form_kwargs(self) -> dict[str, Any]:
        """Bind to the query string: search forms are GET forms."""
        return {
            "initial": self.get_initial(),
            "prefix": self.get_prefix(),
            "data": self.request.GET,
            "context": self.get_form_context(),
        }

    def get_form_context(self) -> dict[str, Any]:
        """What the page is about, for the admin's rules on the form: the
        URL's values (``category`` in ``c/<slug:category>/``) and
        ``form_context``. Override to add what the URL doesn't hold."""
        return {**getattr(self, "kwargs", {}), **self.form_context}

    def get_form(self, form_class: type[Any] | None = None) -> SearchForm:
        form = super().get_form(form_class)
        if not isinstance(form, SearchForm):
            raise ImproperlyConfigured(
                f"{type(self).__name__}.form_class must be a SearchForm subclass."
            )
        return form

    def get_paginate_by(self, queryset: Any = None) -> int:
        """As ``ListView``'s; search views have no queryset, so it's None."""
        return self.paginate_by

    def get_index(self) -> type[Index]:
        """The index searched: ``index``, or the form class's ``Meta.index``."""
        if self.index is not None:
            return self.index
        return self.get_form_class().get_index()

    def search_request(self, form: SearchForm) -> SearchRequest:
        """What every search endpoint does with ``form`` and this request
        (``django_sift.searching``)."""
        return SearchRequest(form, self.request, send_signals=self.send_search_signals)

    def search_redirect(self, form: SearchForm) -> str:
        """Where the admin sends this search instead of showing results; ""
        to show results (``SearchRequest.admin_redirect``)."""
        if not self.follow_redirects:
            return ""
        return self.search_request(form).admin_redirect()

    def removal_redirect(self, form: SearchForm) -> HttpResponse | None:
        """After a ``sift_remove`` button: to the clean URL of what's left."""
        url = self.search_request(form).removal_url()
        return HttpResponseRedirect(url) if url is not None else None

    def redirect_to(self, url: str) -> HttpResponse:
        """The answer for a search the admin redirects; JSON views say where."""
        return HttpResponseRedirect(url)

    def redirect_response(self, form: SearchForm) -> HttpResponse | None:
        if redirect := self.removal_redirect(form):
            return redirect
        if url := self.search_redirect(form):
            return self.redirect_to(url)
        return None

    def early_response(self, form: SearchForm) -> HttpResponse | None:
        """An answer that isn't a page of results (a redirect), else None."""
        return self.redirect_response(form)

    async def aearly_response(self, form: SearchForm) -> HttpResponse | None:
        # The admin's redirects are read from the database.
        return await sync_to_async(self.redirect_response)(form)

    def finish(self, form: SearchForm, response: HttpResponse) -> HttpResponse:
        if self.noindex_filtered and form.selected():
            response["X-Robots-Tag"] = "noindex"
        return response

    def render_results(
        self,
        form: SearchForm,
        results: Results[Any],
        objects: list[Any] | None,
        suggestion: Suggestion | None,
    ) -> HttpResponse:
        raise NotImplementedError(
            f"{type(self).__name__} must define render_results(), as SearchView "
            "(a template) and SearchJsonView (JSON) do."
        )

    def respond(
        self,
        form: SearchForm,
        results: Results[Any],
        objects: list[Any] | None,
        suggestion: Suggestion | None,
    ) -> HttpResponse:
        """The page for a search that ran: what sync and async views share
        once the waiting is done."""
        self.check_page(results)
        form.update_from(results)
        return self.finish(
            form, self.render_results(form, results, objects, suggestion)
        )

    def get_base_search(self) -> Search[Any]:
        """The search before form fields apply: override to scope it for the
        request (published only, the user's own, a customer's catalog or
        price group). The same signature on every view (autocomplete and
        DRF too), so one mixin can scope a page and its JSON, autocomplete
        and API views."""
        return self.get_index().search()

    def get_page_number(self) -> int:
        raw = self.request.GET.get(self.page_kwarg) or "1"
        number = page_number(raw)
        if number is None:
            raise Http404(f"Invalid page {raw!r}.")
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
        search = form.apply_to(self.get_base_search())
        self.filterset = self.get_filterset(search)
        if self.filterset is not None:
            search = self.filterset.search
        return search.using(self.using) if self.using else search

    def get_search(self, form: SearchForm) -> Search[Any]:
        """The search the view runs: ``build_search(form)``, paged."""
        return self.build_search(form).page(
            self.get_page_number(), size=self.get_paginate_by()
        )

    def check_page(self, results: Results[Any]) -> None:
        if results.page > results.num_pages:
            raise Http404(f"Page {results.page} is past the last page.")

    def get_paginator(self, count: int, per_page: int) -> Paginator:
        """A paginator over the total; the backend already returned the page itself."""
        return self.paginator_class(cast(Sequence[Any], range(count)), per_page)

    def after_search(
        self, form: SearchForm, results: Results[Any]
    ) -> Suggestion | None:
        """Send ``search_performed`` (``django_sift.signals``) and, when it
        found nothing, look up a "did you mean" suggestion (an extra query)."""
        self.search_request(form).performed(results, fallback=self.fallback)
        return suggestion_for(results)

    async def aafter_search(
        self, form: SearchForm, results: Results[Any]
    ) -> Suggestion | None:
        # Receivers may use the database.
        await sync_to_async(self.search_request(form).performed)(
            results, fallback=self.fallback
        )
        return await asuggestion_for(results)

    def get_search_context(
        self,
        form: SearchForm,
        results: Results[Any],
        objects: list[Any] | None,
        suggestion: Suggestion | None = None,
    ) -> dict[str, Any]:
        paginator = self.get_paginator(
            min(results.total, self.max_results), results.page_size
        )
        page = Page(
            objects if objects is not None else results.hits, results.page, paginator
        )
        context = {
            **self.fallback_info(),
            "form": form,
            "filterset": self.filterset,
            "results": results,
            "hits": results.hits,
            "page_obj": page,
            "paginator": paginator,
            "is_paginated": paginator.num_pages > 1,
            # "Did you mean": only when nothing was found.
            "suggestion": suggestion,
        }
        if objects is not None:
            context["object_list"] = objects
        return self.get_context_data(**context)


class FacetValuesMixin(ThrottleMixin, SearchMixin):
    """A search box over one facet's values, for facets too long to list:
    the search views answer ``?sift_facet=brand&sift_facet_q=ad`` (plus the
    page's own parameters) with ``{"facet": "brand", "values": [{"value",
    "key", "label", "count", "selected", "html"}]}`` instead of a page. The
    values have a word starting with ``sift_facet_q``, counted among the
    page's current matches; the facet's own ticks don't narrow them, other
    facets' do. ``key`` is the checkbox's value and ``html`` its markup
    from the widget's option template (without ids), which ``sift.js``
    adds to the list.

    ``sift_facet`` names a ``FacetField`` of the form; other fields can't
    be searched. Values match as indexed, not by their labels. These
    requests count against ``SEARCH_THROTTLE["autocomplete"]``.
    """

    facet_param: str = "sift_facet"
    facet_query_param: str = "sift_facet_q"
    facet_values_max_length: int = 100
    facet_values_limit: int = 10
    facet_values_throttle_scope: str | None = "autocomplete"

    def get_throttle_scope(self) -> str | None:
        if self.facet_param in self.request.GET:
            return self.facet_values_throttle_scope
        return super().get_throttle_scope()

    def early_response(self, form: SearchForm) -> HttpResponse | None:
        return self.facet_values(form) or super().early_response(form)

    async def aearly_response(self, form: SearchForm) -> HttpResponse | None:
        return await self.afacet_values(form) or await super().aearly_response(form)

    def facet_values_error(self, message: str) -> HttpResponse:
        return JsonResponse({"error": message}, status=400)

    def _facet_values_request(
        self, form: SearchForm
    ) -> tuple[str, FacetField, str] | HttpResponse | None:
        if self.facet_param not in self.request.GET:
            return None
        name = self.request.GET.get(self.facet_param, "")
        field = form.fields.get(name)
        if not isinstance(field, FacetField) or field.bucketed:
            return self.facet_values_error(
                f"{self.facet_param} must name a facet of this search."
            )
        text = self.request.GET.get(self.facet_query_param, "").strip()
        if len(text) > self.facet_values_max_length:
            return self.facet_values_error(
                f"{self.facet_query_param} is longer than "
                f"{self.facet_values_max_length} characters."
            )
        return name, field, text

    def get_facet_values_json(
        self, form: SearchForm, name: str, field: FacetField, buckets: Sequence[Bucket]
    ) -> dict[str, Any]:
        return facet_values_json(form, name, field, buckets)

    def facet_values(self, form: SearchForm) -> HttpResponse | None:
        """The answer when the request asks for a facet's values, else None."""
        asked = self._facet_values_request(form)
        if not isinstance(asked, tuple):
            return asked
        name, field, text = asked
        search, _ = run(self._choose(form, self.build_search(form)))
        buckets = search.facet_values(
            field.index_field, text, size=self.facet_values_limit
        )
        return JsonResponse(self.get_facet_values_json(form, name, field, buckets))

    async def afacet_values(self, form: SearchForm) -> HttpResponse | None:
        asked = self._facet_values_request(form)
        if not isinstance(asked, tuple):
            return asked
        name, field, text = asked
        search, _ = await arun(self._choose(form, self.build_search(form)))
        buckets = await search.afacet_values(
            field.index_field, text, size=self.facet_values_limit
        )
        return JsonResponse(self.get_facet_values_json(form, name, field, buckets))


class ClickMixin(ThrottleMixin, SearchMixin):
    """Beacons from sift.js about a page's results, posted to the search view
    itself with the page's search as the query string, so there's no URL to
    add. Each sends a signal (``django_sift.signals``):

    - ``sift_click`` (the result's position) and ``sift_hit`` (its id): a
      click on a result, ``result_clicked``.
    - ``sift_convert`` as well: a button on the result (an "add to cart"),
      ``conversion_recorded``, for the kinds in ``conversion_kinds`` only.
    - ``sift_settled``: a search typed into a live search box that stayed
      put. Searches made while typing don't send ``search_performed``;
      this one does, with the total kept from when it was typed, or from
      searching again.

    Only these beacons are exempt from CSRF: a beacon carries no token.
    Any other POST, to a ``post()`` a subclass adds, is checked as usual.
    ``SEARCH_THROTTLE["click"]`` limits click beacons apart from searches;
    settled beacons count as searches.
    """

    beacon_fields: tuple[str, ...] = (CLICK, SETTLED)
    conversion_kinds: Collection[str] = ("add_to_cart",)
    """The conversion kinds a ``data-sift-convert`` button may report.
    Anyone can send a beacon, so report the conversions you need to trust
    from your own code instead."""

    def is_beacon(self, request: HttpRequest) -> bool:
        return request.method == "POST" and any(
            name in request.POST for name in self.beacon_fields
        )

    # Exempt at the middleware, so a beacon gets through; dispatch checks the rest.
    @method_decorator(csrf_exempt)
    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        if request.method != "POST" or self.is_beacon(request):
            return super().dispatch(request, *args, **kwargs)
        if self.view_is_async:
            return self._acsrf_dispatch(request, *args, **kwargs)
        if refused := _csrf_refusal(request):
            return refused
        return super().dispatch(request, *args, **kwargs)

    async def _acsrf_dispatch(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> Any:
        # The token may live in the session, read from the database.
        if refused := await sync_to_async(_csrf_refusal)(request):
            return refused
        return await super().dispatch(request, *args, **kwargs)

    def get_throttle_scope(self) -> str | None:
        if self.request.method == "POST" and SETTLED not in self.request.POST:
            return CLICK_SCOPE
        return super().get_throttle_scope()

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Beacons only: anything else isn't allowed, as on any GET view."""
        if not self.is_beacon(request):
            return HttpResponseNotAllowed(["GET"])
        if not self.send_search_signals:
            return HttpResponse(status=204)
        if SETTLED in request.POST:
            return self.settled()
        try:
            position = int(request.POST[CLICK])
        except ValueError:
            return HttpResponse(status=400)
        document_id = request.POST.get(HIT, "")
        if not 1 <= position <= MAX_POSITION or len(document_id) > MAX_DOCUMENT_ID:
            return HttpResponse(status=204)
        form = self.get_form()
        text = form.typed()
        if not text:
            return HttpResponse(status=204)
        if kind := request.POST.get(CONVERT, ""):
            if kind in self.conversion_kinds:
                conversion_recorded.send(
                    sender=form.index,
                    request=request,
                    query=text,
                    document_id=document_id,
                    kind=kind,
                    value=None,
                    reported=False,
                )
            return HttpResponse(status=204)
        result_clicked.send(
            sender=form.index,
            request=request,
            query=text,
            document_id=document_id,
            position=position,
        )
        return HttpResponse(status=204)

    def settled(self) -> HttpResponse:
        """A search typed into a live search box that stayed put (sift.js
        sends this after a pause): sent as performed once, as if submitted,
        where each keystroke's search wasn't."""
        if not search_performed.has_listeners():
            return HttpResponse(status=204)
        form = self.get_form()
        if not form.is_valid() or not form.typed():
            return HttpResponse(status=204)
        handled = self.search_request(form)
        total = handled.settled_total()
        if total is None:
            total = self.build_search(form).page(1, size=1).execute().total
        handled.send_performed(total)
        return HttpResponse(status=204)


def _csrf_refusal(request: HttpRequest) -> HttpResponse | None:
    """The CSRF middleware's answer for ``request``: a 403 if it fails, else None."""

    def unused(request: HttpRequest) -> HttpResponse:
        raise AssertionError("process_view() doesn't call the view")

    return CsrfViewMiddleware(unused).process_view(request, unused, (), {})


class SearchView(ClickMixin, FacetValuesMixin, TemplateResponseMixin, View):
    """Render search results with a template."""

    def render_results(
        self,
        form: SearchForm,
        results: Results[Any],
        objects: list[Any] | None,
        suggestion: Suggestion | None,
    ) -> HttpResponse:
        return self.render_to_response(
            self.get_search_context(form, results, objects, suggestion)
        )

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        if answer := self.early_response(form):
            return answer
        results = self.search_page(form, self.get_search(form), self.max_results)
        suggestion = self.after_search(form, results)
        objects = results.objects() if self.load_objects else None
        return self.respond(form, results, objects, suggestion)


class AsyncSearchView(SearchView):
    async def post(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        return await sync_to_async(super().post)(request, *args, **kwargs)

    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        if answer := await self.aearly_response(form):
            return answer
        results = await self.asearch_page(form, self.get_search(form), self.max_results)
        suggestion = await self.aafter_search(form, results)
        objects = await results.aobjects() if self.load_objects else None
        return self.respond(form, results, objects, suggestion)


class SearchJsonView(ClickMixin, FacetValuesMixin, View):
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

    def get_json(
        self,
        form: SearchForm,
        results: Results[Any],
        suggestion: Suggestion | None = None,
    ) -> dict[str, Any]:
        data = results.to_json(self.get_document_fields())
        data.update(self.fallback_info())
        data["suggestion"] = suggestion.text if suggestion else None
        data["facets"] = self.search_request(form).facets_json(results, data["facets"])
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

    def redirect_to(self, url: str) -> HttpResponse:
        return JsonResponse({"redirect": url})

    def render_results(
        self,
        form: SearchForm,
        results: Results[Any],
        objects: list[Any] | None,
        suggestion: Suggestion | None,
    ) -> HttpResponse:
        return JsonResponse(self.get_json(form, results, suggestion))

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        if answer := self.early_response(form):
            return answer
        results = self.search_page(form, self.get_search(form), self.max_results)
        return self.respond(form, results, None, self.after_search(form, results))


class AsyncSearchJsonView(SearchJsonView):
    async def post(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        return await sync_to_async(super().post)(request, *args, **kwargs)

    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        if answer := await self.aearly_response(form):
            return answer
        results = await self.asearch_page(form, self.get_search(form), self.max_results)
        return self.respond(
            form, results, None, await self.aafter_search(form, results)
        )


class FacetValuesView(FacetValuesMixin, View):
    """Only the search over one facet's values (``FacetValuesMixin``), at a
    URL of its own: ``GET ?sift_facet=brand&sift_facet_q=ad`` plus the
    page's search parameters. Search views answer these themselves."""

    search_throttle_scope: str | None = "autocomplete"
    throttle_json = True

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        form = self.get_form()
        return self.facet_values(form) or self.facet_values_error(
            f"{self.facet_param} must name a facet of this search."
        )


class AsyncFacetValuesView(FacetValuesView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        form = self.get_form()
        return await self.afacet_values(form) or self.facet_values_error(
            f"{self.facet_param} must name a facet of this search."
        )


class AutocompleteView(ThrottleMixin, View):
    """The dropdown under a search page's search box, as visitors type:
    ``GET ?q=sea vi``.

        class ProductSuggestions(AutocompleteView):
            form_class = ProductSearchForm

    It shows what the form's suggestions say (``Meta.suggestions``, changed
    in the search console; see ``django_sift.suggestions``): searches others
    made, then items whose words start like the typed ones
    (``sift.Autocomplete``), each in its lines. Without a ``form_class``,
    ``index``'s default form's.

    A request preferring HTML (sift.js's ``autocomplete()`` in ``"html"``
    mode) gets ``template_name`` rendered with ``dropdown``; others get the
    dropdown as JSON (``Dropdown.to_json()``). ``get_dropdown()`` is the
    place to change what's suggested, ``get_item_url()`` where choosing an
    item goes. Queries shorter than ``min_length`` get an empty dropdown;
    longer than ``max_length`` are a 400.
    """

    form_class: type[SearchForm] | None = None
    index: type[Index] | None = None
    template_name: str = dropdown.TEMPLATE
    search_throttle_scope: str | None = "autocomplete"
    throttle_json = True
    query_param: str = "q"
    min_length: int = 2
    max_length: int = 100
    searches_timeout: int = 60
    """Seconds the searches suggested for a start are kept in the cache."""
    using: str | None = None

    def get_form_class(self) -> type[SearchForm]:
        if self.form_class is not None:
            return self.form_class
        if self.index is not None:
            return default_form(self.index)
        raise ImproperlyConfigured(
            f"{type(self).__name__} needs a form_class, or an index for its "
            "default form."
        )

    def get_index(self) -> type[Index]:
        return meta_of(self.get_form_class()).index

    def get_suggestions(self) -> Suggestions:
        """What the dropdown shows: the form's, with the admin's changes."""
        return suggestions_for(self.get_form_class())

    def get_base_search(self) -> Search[Any]:
        """The search items come from: override to scope it for the request,
        as the search page does (the same signature, so one mixin serves
        both)."""
        return self.get_index().search()

    def get_search(self, text: str, suggestions: Suggestions) -> Search[Any]:
        search = dropdown.items_search(self.get_base_search(), suggestions, text)
        return search.using(self.using) if self.using else search

    def get_item_url(self, hit: Hit[Any]) -> str:
        """Where choosing ``hit`` goes; empty searches for its title instead."""
        return ""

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

    def get_dropdown(
        self,
        text: str,
        suggestions: Suggestions,
        searches: list[str],
        results: Results[Any] | None,
    ) -> Dropdown:
        """The dropdown for ``text``: override to add, drop or change what's
        suggested (``dataclasses.replace`` on what this returns)."""
        return dropdown.build(
            self.get_index(),
            suggestions,
            text,
            searches=searches,
            results=results,
            url_of=self.get_item_url,
            typed=searches_module.normalise(text),
        )

    def render_dropdown(self, request: HttpRequest, found: Dropdown) -> HttpResponse:
        if request.get_preferred_type(["application/json", "text/html"]) == "text/html":
            response: HttpResponse = TemplateResponse(
                request, self.template_name, {"dropdown": found}
            )
        else:
            response = JsonResponse(found.to_json())
        patch_vary_headers(response, ["Accept"])
        return response

    def _searches_key(self, typed: str, limit: int) -> str:
        digest = hashlib.blake2b(typed.encode(), digest_size=16).hexdigest()
        return f"sift:suggested:{self.get_index()._meta.name}:{limit}:{digest}"

    def suggested_searches(self, text: str, limit: int) -> list[str]:
        """``searches.suggested_searches`` for ``text``, kept in Django's
        cache for ``searches_timeout`` seconds: each keystroke asks again,
        and everyone typing the same start gets the same answer."""
        typed = searches_module.normalise(text)
        if not typed or limit <= 0:
            return []
        key = self._searches_key(typed, limit)
        found = cache.get(key)
        if found is None:
            found = searches_module.suggested_searches(
                self.get_index()._meta.name, typed, limit
            )
            cache.set(key, found, self.searches_timeout)
        return found

    async def asuggested_searches(self, text: str, limit: int) -> list[str]:
        typed = searches_module.normalise(text)
        if not typed or limit <= 0:
            return []
        key = self._searches_key(typed, limit)
        found = await cache.aget(key)
        if found is None:
            found = await sync_to_async(searches_module.suggested_searches)(
                self.get_index()._meta.name, typed, limit
            )
            await cache.aset(key, found, self.searches_timeout)
        return found

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        text = self.get_text(request)
        if isinstance(text, HttpResponse):
            return text
        suggestions = self.get_suggestions()
        if len(text) < self.min_length:
            return self.render_dropdown(request, Dropdown(text))
        searches = self.suggested_searches(text, suggestions.searches)
        results = (
            self.get_search(text, suggestions).execute() if suggestions.items else None
        )
        return self.render_dropdown(
            request, self.get_dropdown(text, suggestions, searches, results)
        )


class AsyncAutocompleteView(AutocompleteView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        text = self.get_text(request)
        if isinstance(text, HttpResponse):
            return text
        suggestions = self.get_suggestions()
        if len(text) < self.min_length:
            return self.render_dropdown(request, Dropdown(text))

        async def items() -> Results[Any] | None:
            if not suggestions.items:
                return None
            return await self.get_search(text, suggestions).aexecute()

        searches, results = await asyncio.gather(
            self.asuggested_searches(text, suggestions.searches), items()
        )
        found = await sync_to_async(self.get_dropdown)(
            text, suggestions, searches, results
        )
        return self.render_dropdown(request, found)
