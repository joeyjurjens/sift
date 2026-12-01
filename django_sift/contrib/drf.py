"""Django REST Framework integration (``pip install django-sift[drf]``).

``SearchAPIView`` is a search endpoint driven by the same ``SearchForm`` as
the HTML views; ``SearchFilter`` adds search to existing model viewsets::

    class ArticleSearchAPI(SearchAPIView):
        form_class = ArticleSearchForm
        serializer_class = ArticleSerializer   # optional: serialize model objects

    class ArticleViewSet(viewsets.ReadOnlyModelViewSet):
        queryset = Article.objects.all()
        serializer_class = ArticleSerializer
        filter_backends = [SearchFilter]
        search_index = ArticleIndex

DRF views are synchronous; use ``AsyncSearchJsonView`` for async JSON.
"""

from typing import Any

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Case, IntegerField, QuerySet, When

from rest_framework import serializers
from rest_framework.filters import BaseFilterBackend
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.utils.urls import remove_query_param, replace_query_param
from rest_framework.views import APIView

from ..core.results import Results
from ..core.search import Search
from ..forms import FacetField, SearchForm


class SearchAPIView(APIView):
    """GET a page of search results.

    Responds like DRF's page-number pagination, plus facets::

        {"count": 42, "next": "...?page=3", "previous": "...?page=1",
         "results": [...], "facets": {"category": [{"value", "label", "count",
         "selected"}]}}

    ``results`` holds each hit's JSON (id, score, highlights, document), or
    the model objects serialized with ``serializer_class`` when it's set.
    Invalid parameters are a 400 with the form's errors.
    """

    form_class: type[SearchForm]
    serializer_class: type[serializers.BaseSerializer] | None = None
    paginate_by: int = 20
    page_query_param: str = "page"
    page_size_query_param: str | None = None
    max_page_size: int = 100
    using: str | None = None

    def get_form(self, request: Request) -> SearchForm:
        return self.form_class(data=request.query_params)

    def get_base_search(self, form: SearchForm) -> Search[Any]:
        """The search before form fields apply; override to scope it."""
        return form.index.search()

    def get_page_size(self, request: Request) -> int:
        if self.page_size_query_param:
            raw = request.query_params.get(self.page_size_query_param)
            if raw and raw.isdigit() and int(raw) > 0:
                return min(int(raw), self.max_page_size)
        return self.paginate_by

    def get_page_number(self, request: Request) -> int:
        raw = request.query_params.get(self.page_query_param) or "1"
        if not raw.isdigit() or int(raw) < 1:
            raise serializers.ValidationError({self.page_query_param: "Invalid page."})
        return int(raw)

    def get(self, request: Request, *args: Any, **kwargs: Any) -> Response:
        form = self.get_form(request)
        if form.is_bound and not form.is_valid():
            raise serializers.ValidationError(form.errors.get_json_data())
        search = form.get_search(self.get_base_search(form)).page(
            self.get_page_number(request), size=self.get_page_size(request)
        )
        if self.using:
            search = search.using(self.using)
        results = search.execute()
        form.update_from(results)
        return Response(
            {
                "count": results.total,
                "next": self.page_link(request, results, results.page + 1),
                "previous": self.page_link(request, results, results.page - 1),
                "results": self.serialize_hits(results),
                "facets": self.serialize_facets(form, results),
            }
        )

    def page_link(
        self, request: Request, results: Results[Any], number: int
    ) -> str | None:
        if number < 1 or number > results.num_pages:
            return None
        url = request.build_absolute_uri()
        if number == 1:
            return remove_query_param(url, self.page_query_param)
        return replace_query_param(url, self.page_query_param, number)

    def serialize_hits(self, results: Results[Any]) -> list[Any]:
        if self.serializer_class is None:
            return [hit.to_json() for hit in results]
        serializer = self.serializer_class(
            results.objects(),
            many=True,
            context={"request": self.request, "view": self},
        )
        return serializer.data

    def serialize_facets(
        self, form: SearchForm, results: Results[Any]
    ) -> dict[str, Any]:
        facets = results.to_json()["facets"]
        for name, items in facets.items():
            field = form.fields.get(name)
            if isinstance(field, FacetField):
                for item, bucket in zip(
                    items, results.facets[name].buckets, strict=True
                ):
                    item["label"] = field.label_for(bucket)
        return facets


class SearchFilter(BaseFilterBackend):
    """Narrow a viewset's queryset to search hits for ``?q=``, in relevance order.

    The view sets ``search_index`` (a ``ModelIndex``); optional attributes are
    ``search_param`` (default ``"q"``) and ``search_max_results`` (default
    1000, the most hits considered).
    """

    def filter_queryset(
        self, request: Request, queryset: QuerySet[Any], view: APIView
    ) -> QuerySet[Any]:
        text = request.query_params.get(getattr(view, "search_param", "q"), "").strip()
        if not text:
            return queryset
        index = getattr(view, "search_index", None)
        if index is None:
            raise ImproperlyConfigured(
                f"{type(view).__name__} uses SearchFilter but sets no search_index."
            )
        limit = getattr(view, "search_max_results", 1000)
        ids = [hit.id for hit in index.search(text).page(1, size=limit).execute()]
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
                "schema": {"type": "string"},
            }
        ]
