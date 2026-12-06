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
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    JsonResponse,
)
from django.middleware.csrf import CsrfViewMiddleware
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from django.views.generic import View
from django.views.generic.base import TemplateResponseMixin
from django.views.generic.edit import FormMixin

from asgiref.sync import sync_to_async

from django_sift import analytics, managed_forms
from django_sift.analytics import conversions
from django_sift.configuration import rewrites
from django_sift.forms import CLEAR, FacetField, QueryField, SearchForm
from django_sift.throttling import ThrottleMixin
from sift.query.cursor import InvalidCursor
from sift.query.facets import Bucket
from sift.query.nodes import Autocomplete
from sift.query.search import Search
from sift.query.spelling import Suggestion
from sift.results import Results
from sift.schema.fields import Field
from sift.schema.index import Index

ALL_FIELDS = "__all__"


SETTLED = "sift_settled"
"""A beacon's field: the search in the query string settled while typing."""
PREVIOUS = "sift_previous"
"""Sent by sift.js with a search: the visitor's search before it, for
counting reformulations (``analytics.record_reformulation``)."""
CLICK = "sift_click"
"""A click beacon's field: the clicked result's position, 1 for the first."""
HIT = "sift_hit"
"""A click beacon's field: the clicked result's id, remembered for conversions."""
CONVERT = "sift_convert"
"""A beacon's field: a conversion kind counted at once, from a button on a result."""
CLICK_SCOPE = "click"
TYPING = "sift_typing"
"""Set by sift.js on searches made while typing: those show results even
when the admin redirects the search, so typing doesn't jump away."""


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
    follow_redirects: bool = True
    """Send searches the admin redirects (a curation's "redirect to") to
    their page; JSON views answer ``{"redirect": url}`` instead."""
    form_context: dict[str, Any] = {}  # noqa: RUF012 - read, never changed
    """What every page of this view is about, e.g. ``{"category": "shoes"}``,
    for the admin's rules on the form."""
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
        index = getattr(getattr(self.get_form_class(), "Meta", None), "index", None)
        if index is None:
            raise ImproperlyConfigured(
                f"{type(self).__name__} needs an index, or a form_class with Meta.index."
            )
        return index

    def typed(self, form: SearchForm) -> str:
        """The text the visitor searched for, from the form's search boxes."""
        if not form.is_valid():
            return ""
        return " ".join(
            str(form.cleaned_data.get(name) or "")
            for name, field in form.fields.items()
            if isinstance(field, QueryField)
        ).strip()

    def search_redirect(self, form: SearchForm) -> str:
        """Where the admin sends this search instead of showing results (a
        curation's "redirect to", e.g. “returns” to the returns page);
        "" to show results. Only a search with nothing ticked: someone
        filtering wants results."""
        if not self.follow_redirects or TYPING in self.request.GET:
            return ""
        text = self.typed(form)
        if not text or form.selected():
            return ""
        return rewrites.redirect_for(form.index._meta.name, text)

    def removal_redirect(self, form: SearchForm) -> HttpResponse | None:
        """After a ``sift_remove`` button: the clean URL of what's left, so
        the address can be shared and never carries the button."""
        if not form.removed:
            return None
        query = form.query().urlencode()
        return HttpResponseRedirect(self.request.path + (f"?{query}" if query else ""))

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
        search = form.get_search(self.get_base_search())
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

    def after_search(self, results: Results[Any]) -> Suggestion | None:
        """Record the search (``SEARCH_ANALYTICS``) and, when it found nothing,
        look up a "did you mean" suggestion (it's an extra query)."""
        self.record(results)
        return results.suggest() if not results.total else None

    async def aafter_search(self, results: Results[Any]) -> Suggestion | None:
        await sync_to_async(self.record)(results)
        return await results.asuggest() if not results.total else None

    def record(self, results: Results[Any]) -> None:
        """For analytics: the search, and what it rephrased (``sift_previous``,
        sent by sift.js). Not searches made while typing: "cop", "copp" and
        "coppe" aren't what anyone searched for."""
        if TYPING in self.request.GET:
            return
        analytics.record(results)
        previous = self.request.GET.get(PREVIOUS, "")
        if previous and results.query_text and results.page == 1:
            analytics.record_reformulation(
                results.index._meta.name, previous, results.query_text
            )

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


def describe_facet_values(
    form: SearchForm, name: str, field: FacetField, buckets: Sequence[Bucket]
) -> dict[str, Any]:
    """A facet's found values as JSON, each with ``key`` (its checkbox's
    value) and ``html`` (its markup from the widget's option template)."""
    field.show(tuple(buckets))
    markup = field.option_html(form[name])
    values = field.param.describe_buckets(buckets)
    for item, bucket in zip(values, buckets, strict=True):
        item["key"] = field.param.key(bucket.value)
        if item["key"] in markup:
            item["html"] = markup[item["key"]]
    return {"facet": name, "values": values}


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
        return describe_facet_values(form, name, field, buckets)

    def facet_values(self, form: SearchForm) -> HttpResponse | None:
        """The answer when the request asks for a facet's values, else None."""
        asked = self._facet_values_request(form)
        if not isinstance(asked, tuple):
            return asked
        name, field, text = asked
        search = self.build_search(form)
        buckets = search.facet_values(
            field.index_field, text, size=self.facet_values_limit
        )
        return JsonResponse(self.get_facet_values_json(form, name, field, buckets))

    async def afacet_values(self, form: SearchForm) -> HttpResponse | None:
        asked = self._facet_values_request(form)
        if not isinstance(asked, tuple):
            return asked
        name, field, text = asked
        search = self.build_search(form)
        buckets = await search.afacet_values(
            field.index_field, text, size=self.facet_values_limit
        )
        return JsonResponse(self.get_facet_values_json(form, name, field, buckets))


class ClickMixin(ThrottleMixin, SearchMixin):
    """Counts clicks on results (``analytics.record_click``): sift.js posts
    ``sift_click`` (the result's position) and ``sift_hit`` (its id) to the
    search view itself, with the page's search as the query string, so
    there's no URL to add. The click is remembered in the visitor's session,
    for a later conversion (``django_sift.analytics.conversions``); ``sift_convert``
    instead counts one at once, from a button on the result (an "add to
    cart" in the result card).

    Only these beacons are exempt from CSRF: a beacon carries no token, and
    all it can do is add a click to a query already searched for. Any other
    POST, to a ``post()`` a subclass adds, is checked as usual.
    ``SEARCH_THROTTLE["click"]`` limits beacons apart from searches.
    """

    beacon_fields: tuple[str, ...] = (CLICK, SETTLED)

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
        if self.request.method == "POST":
            return CLICK_SCOPE
        return super().get_throttle_scope()

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        """Beacons only: anything else isn't allowed, as on any GET view."""
        if not self.is_beacon(request):
            return HttpResponseNotAllowed(["GET"])
        if SETTLED in request.POST:
            return self.settled()
        try:
            position = int(request.POST[CLICK])
        except ValueError:
            return HttpResponse(status=400)
        form = self.get_form()
        text = self.typed(form)
        index_name = form.index._meta.name
        kind = request.POST.get(CONVERT, "")
        if kind:
            if kind in conversions.beacon_kinds():
                conversions.count(index_name, analytics.normalise(text), kind)
            return HttpResponse(status=204)
        if analytics.record_click(index_name, text, position):
            conversions.remember(request, index_name, text, request.POST.get(HIT, ""))
        return HttpResponse(status=204)

    def settled(self) -> HttpResponse:
        """A search typed into a live search box that stayed put (sift.js
        sends this after a pause): recorded once, as if submitted, where
        each keystroke's search wasn't."""
        form = self.get_form()
        if analytics.enabled() and form.is_valid():
            search = self.build_search(form).page(1, size=1)
            self.record(search.execute())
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
        results = self.get_search(form).execute()
        suggestion = self.after_search(results)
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
        results = await self.get_search(form).aexecute()
        suggestion = await self.aafter_search(results)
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
        data["next_cursor"] = results.next_cursor
        data["suggestion"] = suggestion.text if suggestion else None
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
        results = self.get_search(form).execute()
        return self.respond(form, results, None, self.after_search(results))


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
        results = await self.get_search(form).aexecute()
        return self.respond(form, results, None, await self.aafter_search(results))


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
    searches: int = 5
    """How many searches people made to suggest as well (``searches`` in the
    JSON; see ``analytics.popular_searches``); 0 for none."""
    using: str | None = None

    def get_index(self) -> type[Index]:
        return self.index

    def get_base_search(self) -> Search[Any]:
        """The search suggestions come from: override to scope it for the
        request, as the search page does (the same signature, so one mixin
        serves both)."""
        return self.get_index().search()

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

    def get_json(
        self, results: Results[Any] | None, searches: list[dict[str, str]]
    ) -> dict[str, Any]:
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
        return {"results": suggestions, "searches": searches}

    def searches_for(self, text: str) -> list[dict[str, str]]:
        """Searches people made that start like ``text``, each with
        ``highlighted``: safe HTML, the typed start in ``<mark>``."""
        if not text or not self.searches:
            return []
        typed = analytics.normalise(text)
        found = []
        for query in analytics.popular_searches(
            self.index._meta.name, text, self.searches
        ):
            start = 0 if query.startswith(typed) else query.find(f" {typed}") + 1
            end = start + len(typed)
            found.append(
                {
                    "query": query,
                    "highlighted": html.escape(query[:start])
                    + f"<mark>{html.escape(query[start:end])}</mark>"
                    + html.escape(query[end:]),
                }
            )
        return found

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        text = self.get_text(request)
        if isinstance(text, HttpResponse):
            return text
        if len(text) < self.min_length:
            return JsonResponse(self.get_json(None, []))
        searches = self.searches_for(text)
        return JsonResponse(self.get_json(self.get_search(text).execute(), searches))


class AsyncAutocompleteView(AutocompleteView):
    async def get(
        self, request: HttpRequest, *args: Any, **kwargs: Any
    ) -> HttpResponse:  # ty: ignore[incompatible-method-override]
        text = self.get_text(request)
        if isinstance(text, HttpResponse):
            return text
        if len(text) < self.min_length:
            return JsonResponse(self.get_json(None, []))
        searches = await sync_to_async(self.searches_for)(text)
        return JsonResponse(
            self.get_json(await self.get_search(text).aexecute(), searches)
        )
