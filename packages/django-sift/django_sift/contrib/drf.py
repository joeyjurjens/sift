"""Django REST Framework integration (``pip install django-sift[drf]``).

``SearchAPIView`` is a search endpoint driven by the same ``SearchForm`` as
the HTML views; ``SearchFilter`` adds search to existing model viewsets::

    class ArticleSearchAPI(SearchAPIView):
        form_class = ArticleSearchForm
        document_fields = ["title", "category"]   # or serializer_class = ...

    class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
        queryset = Article.objects.all()
        serializer_class = ArticleSerializer
        filter_backends = [SearchFilter]
        search_index = ArticleIndex

Both use DRF's own extension points: ``SearchPagination`` is a
``PageNumberPagination`` (page size parameters, links, response format and
OpenAPI schema come from DRF), ``SearchAPIView`` is a ``GenericAPIView``
(``get_serializer()``, ``pagination_class``), and ``SearchSchema`` documents
the form's parameters for OpenAPI. DRF views are synchronous; use
``AsyncSearchJsonView`` for async JSON.
"""

from collections import OrderedDict
from collections.abc import Collection, Sequence
from typing import Any, Literal, cast

from django.core.exceptions import ImproperlyConfigured
from django.core.paginator import Page, Paginator
from django.db.models import Case, IntegerField, QuerySet, When
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string

from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.filters import BaseFilterBackend
from rest_framework.generics import GenericAPIView
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.schemas.openapi import AutoSchema
from rest_framework.utils.urls import replace_query_param
from rest_framework.views import APIView

from django_sift.forms import SearchForm
from django_sift.searching import (
    FallbackMixin,
    SearchRequest,
    page_number,
    suggestion_for,
)
from python_sift.exceptions import InvalidCursor
from python_sift.params import MAX_TEXT_LENGTH
from python_sift.query.search import Search
from python_sift.results import Results
from python_sift.schema.index import Index

ALL_FIELDS = "__all__"

EXTRA_SCHEMA: dict[str, Any] = {
    "fallback": {"type": "string", "description": "Strategy used after no matches."},
    "corrected_query": {"type": "string", "nullable": True},
    "facets": {
        "type": "object",
        "additionalProperties": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "value": {},
                    "label": {"type": "string"},
                    "count": {"type": "integer"},
                    "selected": {"type": "boolean"},
                },
            },
        },
    },
    "suggestion": {
        "type": "string",
        "nullable": True,
        "description": "A spelling suggestion when nothing was found.",
    },
}
"""The OpenAPI schema of what search responses add to DRF's pages."""


class SearchPagination(PageNumberPagination):
    """Page-number pagination for results the backend already paged.

    Configure it like DRF's: ``page_size``, ``page_size_query_param``,
    ``max_page_size``, ``page_query_param``. ``max_results`` caps paging depth.
    """

    page_size = 20
    max_results = 10_000
    extra: dict[str, Any]
    """What the response holds besides DRF's own keys: ``facets`` and
    ``suggestion``."""

    def get_search_page(self, request: Request) -> tuple[int, int]:
        """The requested (page number, page size); a 404 for invalid pages."""
        size = self.get_page_size(request) or 20
        raw = request.query_params.get(self.page_query_param) or "1"
        number = page_number(raw)
        if number is None:
            raise NotFound(
                self.invalid_page_message.format(page_number=raw, message="")
            )
        if (number - 1) * size >= self.max_results:
            raise NotFound(
                f"Page {number} is beyond the first {self.max_results} results."
            )
        return number, size

    def paginate_search(self, search: Search[Any], request: Request) -> Search[Any]:
        """Apply the requested page to ``search``."""
        number, size = self.get_search_page(request)
        return search.page(number, size=size)

    def check(self, results: Results[Any]) -> None:
        if results.page > results.num_pages:
            raise NotFound(
                self.invalid_page_message.format(page_number=results.page, message="")
            )

    def bind(
        self, request: Request, results: Results[Any], extra: dict[str, Any]
    ) -> None:
        """Expose the results as a Django page, which DRF's link helpers use."""
        self.request = request
        self.extra = extra
        paginator = Paginator(
            cast(Sequence[Any], range(min(results.total, self.max_results))),
            results.page_size,
        )
        self.page = Page(list(results.hits), results.page, paginator)

    def get_paginated_response(self, data: Any) -> Response:
        response = super().get_paginated_response(data)
        response.data.update(self.extra)
        return response

    def get_paginated_response_schema(self, schema: dict[str, Any]) -> dict[str, Any]:
        paginated = super().get_paginated_response_schema(schema)
        paginated["properties"].update(EXTRA_SCHEMA)
        return paginated


class SearchCursorPagination(SearchPagination):
    """Cursor ("keyset") pagination: constant cost at any depth, forward only.

    Responds with ``next`` (a link carrying ``cursor``), ``previous`` (always
    null), ``results`` and ``facets``; ``count`` is the total. Configure
    ``page_size``, ``page_size_query_param``, ``max_page_size`` and
    ``cursor_query_param`` (default ``"cursor"``).
    """

    cursor_query_param = "cursor"
    results: Results[Any]
    search_request: Request

    def paginate_search(self, search: Search[Any], request: Request) -> Search[Any]:
        size = self.get_page_size(request) or 20
        cursor = request.query_params.get(self.cursor_query_param)
        try:
            return search.page(1, size=size).after(cursor)
        except InvalidCursor as exc:
            raise NotFound(str(exc)) from exc

    def check(self, results: Results[Any]) -> None:
        pass

    def bind(
        self, request: Request, results: Results[Any], extra: dict[str, Any]
    ) -> None:
        self.request = request
        self.search_request = request
        self.extra = extra
        self.results = results

    def get_paginated_response(self, data: Any) -> Response:
        cursor = self.results.next_cursor
        url = self.search_request.build_absolute_uri()
        next_link = (
            replace_query_param(url, self.cursor_query_param, cursor)
            if cursor
            else None
        )
        return Response(
            OrderedDict(
                [
                    ("count", self.results.total),
                    ("next", next_link),
                    ("previous", None),
                    ("results", data),
                    *self.extra.items(),
                ]
            )
        )

    def get_schema_operation_parameters(self, view: Any) -> list[dict[str, Any]]:
        parameters = [
            {
                "name": self.cursor_query_param,
                "required": False,
                "in": "query",
                "description": "The cursor from the previous page's next link.",
                "schema": {"type": "string"},
            }
        ]
        if self.page_size_query_param:
            parameters.append(
                {
                    "name": self.page_size_query_param,
                    "required": False,
                    "in": "query",
                    "description": "Number of results to return per page.",
                    "schema": {"type": "integer"},
                }
            )
        return parameters


def form_parameters(form_class: type[SearchForm]) -> list[dict[str, Any]]:
    """OpenAPI query parameters for a search form's fields (from ``python_sift.params``)."""
    return form_class.params().openapi()


class SearchFormFilter(BaseFilterBackend):
    """Shows the view's search form (and filterset form) in DRF's browsable API.

    The search itself is built from the form in ``SearchAPIView.get()``; this
    backend only supplies the HTML for the browsable API's filter panel.
    """

    template = "django_sift/drf/search_form.html"

    def filter_queryset(self, request: Request, queryset: Any, view: APIView) -> Any:
        return queryset

    def to_html(self, request: Request, queryset: Any, view: APIView) -> str:
        search_view = cast("SearchAPIView", view)
        filterset_class = search_view.filterset_class
        filterset = (
            filterset_class(request.query_params, request=request)
            if filterset_class is not None
            else None
        )
        return render_to_string(
            self.template,
            {
                "form": search_view.get_form(),
                "filterset_form": filterset.form if filterset is not None else None,
            },
            request=request,
        )


class SearchSchema(AutoSchema):
    """Documents the search form's fields as OpenAPI query parameters."""

    def get_filter_parameters(self, path: str, method: str) -> list[dict[str, Any]]:
        view = cast("SearchAPIView", self.view)
        return form_parameters(view.form_class)

    def get_serializer(self, path: str, method: str) -> Any:
        # Without serializer_class the hits are plain JSON, not a serializer.
        if getattr(self.view, "serializer_class", None) is None:
            return None
        return super().get_serializer(path, method)


class SearchAPIView(FallbackMixin, GenericAPIView):
    """GET a page of search results.

    Responds in DRF's page-number pagination format, plus facets::

        {"count": 42, "next": "...?page=3", "previous": "...?page=1",
         "results": [...], "facets": {"category": [{"value", "label", "count",
         "selected"}]}}

    ``results`` holds each hit's JSON limited to ``document_fields`` (a list,
    or ``"__all__"``), or the model objects serialized with
    ``serializer_class`` when set. One of the two is required, so internal
    fields are never published by accident. Invalid parameters are a 400.

    Rate limits are DRF's own, as for any API view: with
    ``ScopedRateThrottle`` among the throttle classes, set ``throttle_scope``
    and its rate in ``REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]``.
    """

    form_class: type[SearchForm]
    pagination_class = SearchPagination
    filter_backends = [SearchFormFilter]
    schema = SearchSchema()
    document_fields: Collection[str] | Literal["__all__"] | None = None
    filterset_class: type[Any] | None = None
    using: str | None = None
    follow_redirects: bool = True
    """Answer searches the admin redirects (a curation's "redirect to")
    with ``{"redirect": url}`` instead of results, as the JSON views do."""
    send_search_signals: bool = True
    """Send ``search_performed`` (``django_sift.signals``) for this
    endpoint's searches. False for searches that aren't a visitor's, such
    as a partner's feed or a script, so analytics never record them."""

    def get_form(self) -> SearchForm:
        return self.form_class(
            data=self.request.query_params, context=self.get_form_context()
        )

    def get_form_context(self) -> dict[str, Any]:
        """What the endpoint is about, for the admin's rules on the form:
        the URL's values. Override to add more."""
        return dict(self.kwargs)

    def get_queryset(self) -> Any:
        """Empty: search views don't filter a queryset; DRF's tooling asks for one."""
        get_model = getattr(self.get_index(), "get_model", None)
        return get_model()._default_manager.none() if callable(get_model) else []

    def get_index(self) -> type[Index]:
        """The form class's ``Meta.index``."""
        return self.form_class.get_index()

    def search_request(self, form: SearchForm) -> SearchRequest:
        """What every search endpoint does with ``form`` and this request
        (``django_sift.searching``)."""
        return SearchRequest(
            form, self.request._request, send_signals=self.send_search_signals
        )

    def get_base_search(self) -> Search[Any]:
        """The search before form fields apply: override to scope it for the
        request, as ``get_queryset()`` would. The same signature as the
        Django views', so one mixin scopes both."""
        return self.get_index().search()

    def build_search(self, form: SearchForm) -> Search[Any]:
        """The base search with the form's fields and the filterset applied,
        unpaged (``sift check`` builds this one too)."""
        search = form.apply_to(self.get_base_search())
        if self.filterset_class is not None:
            filterset = self.filterset_class(
                self.request.query_params, search=search, request=self.request
            )
            if filterset.is_bound and not filterset.is_valid():
                raise serializers.ValidationError(filterset.errors.get_json_data())
            search = filterset.search
        return search.using(self.using) if self.using else search

    def get(
        self, request: Request, *args: Any, **kwargs: Any
    ) -> Response | HttpResponseRedirect:
        form = self.get_form()
        handled = self.search_request(form)
        if (url := handled.removal_url()) is not None:
            return HttpResponseRedirect(url)
        if form.is_bound and not form.is_valid():
            raise serializers.ValidationError(form.errors.get_json_data())
        if self.follow_redirects and (url := handled.admin_redirect()):
            return Response({"redirect": url})
        pagination = cast(SearchPagination, self.paginator)
        search = pagination.paginate_search(self.build_search(form), request)
        results = self.search_page(form, search, pagination.max_results)
        handled.performed(results, fallback=self.fallback)
        suggestion = suggestion_for(results)
        pagination.check(results)
        form.update_from(results)
        extra = {
            **self.fallback_info(),
            "facets": handled.facets_json(results, results.to_json()["facets"]),
            "suggestion": suggestion.text if suggestion else None,
        }
        pagination.bind(request, results, extra)
        return pagination.get_paginated_response(self.serialize_hits(results))

    def serialize_hits(self, results: Results[Any]) -> Any:
        if self.serializer_class is not None:
            return self.get_serializer(results.objects(), many=True).data
        if self.document_fields is None:
            raise ImproperlyConfigured(
                f"{type(self).__name__} must set serializer_class, or document_fields "
                'to a list of field names or "__all__".'
            )
        fields = None if self.document_fields == ALL_FIELDS else self.document_fields
        return [hit.to_json(fields) for hit in results]


class SearchFilter(BaseFilterBackend):
    """Narrow a viewset's queryset to search hits for ``?q=``, in relevance order.

    The view sets ``search_index`` (a ``ModelIndex``); optional attributes are
    ``search_param`` (default ``"q"``) and ``search_max_results`` (default
    1000, the most hits considered; fewer where the engine's pages are
    smaller, 250 on Typesense). Queries longer than 200 characters are a
    400.
    """

    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: APIView
    ) -> QuerySet[Any]:
        param = getattr(view, "search_param", "q")
        text = request.query_params.get(param, "").strip()
        if not text:
            return queryset
        if len(text) > MAX_TEXT_LENGTH:
            raise serializers.ValidationError(
                {param: f"Ensure this value has at most {MAX_TEXT_LENGTH} characters."}
            )
        index = getattr(view, "search_index", None)
        if index is None:
            raise ImproperlyConfigured(
                f"{type(view).__name__} uses SearchFilter but sets no search_index."
            )
        limit = getattr(view, "search_max_results", 1000)
        # The view's queryset scopes the results (DRF's get_queryset()): hits
        # outside it are dropped below.
        search = index.search().query(text)
        search = search.page(
            1, size=search.get_backend().features.limits.page_size(limit)
        )
        ids = [hit.id for hit in search.execute()]
        if not ids:
            return queryset.none()
        order = Case(
            *(When(pk=pk, then=position) for position, pk in enumerate(ids)),
            output_field=IntegerField(),
        )
        return queryset.filter(pk__in=ids).order_by(order)

    def get_schema_operation_parameters(self, view: APIView) -> list[dict[str, Any]]:
        return [
            {
                "name": getattr(view, "search_param", "q"),
                "required": False,
                "in": "query",
                "description": "Full-text search",
                "schema": {"type": "string", "maxLength": MAX_TEXT_LENGTH},
            }
        ]


__all__ = [
    "SearchAPIView",
    "SearchFormFilter",
    "SearchCursorPagination",
    "SearchFilter",
    "SearchPagination",
    "SearchSchema",
    "form_parameters",
]
